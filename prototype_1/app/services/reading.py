"""Read a receipt with the AI and store the result."""

import datetime as dt
import hashlib
import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.jobs import JobRunner, handler
from app.models import AiCall, Category, Job, Line, Receipt
from app.models.receipt import AI, CONFIRMED, DRAFT, ONLINE, PAPER, PROCESSING, READING, READY, REVIEW, SPREAD
from app.pipeline import extract, photo
from app.services import known, receipts, review

log = logging.getLogger("app.reading")

READ = receipts.READ


def pages_key(r: Receipt) -> str:
    """Changes when a page is added, removed, moved, turned or straightened differently."""
    return hashlib.sha256("|".join(f"{p.id}:{p.rev}" for p in r.documents).encode()).hexdigest()


def cost(db: Session, r: Receipt) -> float:
    """USD, all readings of this receipt so far."""
    return db.scalar(select(func.sum(AiCall.cost)).where(AiCall.receipt_id == r.id)) or 0.0


def _may_read(settings, r: Receipt) -> None:
    receipts.not_reading(r)
    if r.status == CONFIRMED:
        raise receipts.ReceiptError("This receipt is confirmed. Press Edit before reading it again.")
    if not settings.ai_api_key:
        raise receipts.ReceiptError("No AI key yet: set APP_AI_API_KEY in .env and restart the app.")


def switch(db: Session, settings, jobs: JobRunner, r: Receipt, read_as: str) -> None:
    """Added with the wrong button: prepare the pages again, as paper or as screenshots, and read them."""
    _may_read(settings, r)
    if read_as not in (PAPER, ONLINE) or not r.pages:
        raise receipts.ReceiptError("There is no photo of a receipt to read.")
    r.read_as, r.status, r.read_error = read_as, DRAFT, None
    pages = [p for p in r.pages if p.status == READY]
    for p in pages:
        p.status = PROCESSING
    db.commit()
    for p in pages:  # the last one starts the reading
        jobs.enqueue(db, receipts.PREPARE, p.id)


def start(db: Session, settings, jobs: JobRunner, r: Receipt) -> None:
    _may_read(settings, r)
    if not r.documents:
        raise receipts.ReceiptError("Add a photo first.")
    if any(p.status == PROCESSING for p in r.documents):
        raise receipts.ReceiptError("The photos are still being prepared. Please try again in a moment.")
    if any(p.status != READY for p in r.documents):
        raise receipts.ReceiptError("Remove the page that failed first.")
    r.status, r.read_error = READING, None
    db.commit()
    jobs.enqueue(db, READ, r.id)


@handler(READ)
def run(db: Session, job: Job, ctx) -> None:
    r = db.get(Receipt, job.target)
    if r is None:
        return
    try:
        cats = list(db.scalars(select(Category).where(Category.active).order_by(Category.position)))
        key, n = pages_key(r), len(r.documents)
        images = [receipts.image_path(ctx.settings, p, "page").read_bytes() for p in r.documents]
        cat_ids = [c.id for c in cats]
        slip = r.slip_only
        online = r.read_as == ONLINE and not slip
        maybe = not slip and r.read_as is None and any(photo.is_screenshot(photo.load(receipts.original_path(ctx.settings, p))) for p in r.pages)
        prompt = extract.build_prompt([(c.name, c.hint) for c in cats], known.examples(db, cat_ids), known.own_tax_ids(db),
                                      extract.SLIP_PROMPT if slip else extract.PROMPT,
                                      extract.ORDER_SURE if online else extract.ORDER_MAYBE if maybe else None)

        version = extract.SLIP_VERSION if slip else extract.ORDER_VERSION if online or maybe else extract.PROMPT_VERSION

        def clean(parsed: dict) -> extract.Reading:
            return extract.clean_slip(parsed, cat_ids) if slip else extract.clean(parsed, cat_ids, n, online)
        db.commit()  # nothing stays open in the database during the call
        s = ctx.settings
        res = ctx.runner.ai.ask(prompt, images)
        got = None if res.error else clean(res.parsed)
        tries = [res]
        if got and not extract.adds_up(got) and s.ai_effort_retry != s.ai_effort:
            res = ctx.runner.ai.ask(prompt, images, s.ai_effort_retry)
            tries.append(res)
            again = None if res.error else clean(res.parsed)
            if again and (extract.adds_up(again) or len(again.items) > len(got.items)):
                got = again
        db.expire_all()
        r = db.scalar(select(Receipt).where(Receipt.id == job.target))
        if r is None:
            return  # deleted in the meantime
        for t in tries:
            db.add(AiCall(receipt_id=r.id, model=s.ai_model, prompt_version=version,
                          response_raw=t.raw, error=t.error, attempts=t.attempts, seconds=t.seconds,
                          tokens_in=t.usage.get("prompt_tokens"), tokens_out=t.usage.get("completion_tokens"),
                          cost=t.usage.get("cost")))
        if got is None:
            _failed(r, res.error)
        else:
            store(db, r, got, key)
        db.commit()
    except Exception:
        log.exception("reading %s", job.target)
        db.rollback()
        if r := db.scalar(select(Receipt).where(Receipt.id == job.target)):
            _failed(r, "Something went wrong while reading. Please try again.")
            db.commit()


def _failed(r: Receipt, message: str) -> None:
    """Back to where it was; an earlier reading stays."""
    r.status, r.read_error = (REVIEW if r.read_pages else DRAFT), message


def store(db: Session, r: Receipt, x: extract.Reading, key: str) -> None:
    """Replace the receipt's fields and lines by what was read, then by what is already known."""
    for name in ("vendor", "tax_id", "doc_no", "doc_type", "date", "date_printed", "discount", "vat", "vat_mode",
                 "total", "confidence", "note"):
        setattr(r, name, getattr(x, name))
    r.lines.clear()
    for i, it in enumerate(x.items):
        r.last_line += 1
        r.lines.append(Line(number=r.last_line, position=i, description_read=it.description, source=AI, **vars(it)))
    if x.online:
        r.read_as = ONLINE
    r.vendor_read, r.vendor_id = r.vendor, None
    r.discount_mode, r.vat_apply = (SPREAD if len(x.items) == 1 or x.online else None), SPREAD
    r.discount_category_id = r.vat_category_id = None
    if r.tax_id in known.own_tax_ids(db):
        r.tax_id = None
    known.recognise(db, r)
    r.status, r.read_error, r.read_pages = REVIEW, None, key


def enter(db: Session) -> Receipt:
    """An expense without any document: an empty form with today's date and one item."""
    r = Receipt(number=receipts.next_number(db))
    db.add(r)
    db.flush()
    store(db, r, extract.Reading(date=dt.date.today()), pages_key(r))
    db.commit()
    review.add_line(db, r)
    return r


def by_hand(db: Session, r: Receipt) -> None:
    """Start with an empty form instead of the AI."""
    receipts.not_reading(r)
    if r.status == DRAFT:
        store(db, r, extract.Reading(), pages_key(r))
        db.commit()

