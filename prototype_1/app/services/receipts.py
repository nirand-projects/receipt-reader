"""Receipts and their pages: uploads, the page images, and fixes made by hand.

Files, in <data dir>/receipts/<receipt id>/:
  original/<page id>   the uploaded photo, never changed
  photo/<page id>.jpg  the photo upright and smaller, shown in the corner editor
  page/<page id>.jpg   the straightened page (rebuilt whenever corners or turn change)
  pdf/<key>.pdf        the receipt's PDF, see compiled.py

A receipt may have no pages at all: an expense entered by hand.

A proof of payment is a page of another kind. It is not cropped unless the user asks, may be a
PDF, and can be added and changed after the receipt is confirmed.
"""

import hashlib
import logging
import shutil
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.jobs import JobRunner, handler
from app.models import DeletedReceipt, Job, Page, Receipt, Setting
from app.models.base import new_id
from app.models.receipt import CONFIRMED, DRAFT, FAILED, ONLINE, PROCESSING, PROOF, READING, READY, RECEIPT
from app.pipeline import pdf, photo

log = logging.getLogger("app.receipts")

PREPARE = "prepare_page"
READ = "read_receipt"  # the job is in reading.py
COUNTER = "receipt_counter"
MAX_FILE = 40 * 1024 * 1024
MAX_PAGES = 20
PHOTO_SIDE = 1600


class ReceiptError(ValueError):
    """Shown to the user."""


def folder(settings, receipt_id: str) -> Path:
    return settings.data_dir / "receipts" / receipt_id


def original_path(settings, page: Page) -> Path:
    return folder(settings, page.receipt_id) / "original" / page.id


def image_path(settings, page: Page, kind: str) -> Path:
    """kind: page | photo"""
    return folder(settings, page.receipt_id) / kind / f"{page.id}.jpg"


# ── adding ─────────────────────────────────────────────────────────────

def _store(up: UploadFile, dest: Path, page: Page) -> None:
    """Copy one upload to disk, check it, and note what it is."""
    name = up.filename or "photo"
    dest.parent.mkdir(parents=True, exist_ok=True)
    sha, size = hashlib.sha256(), 0
    with dest.open("wb") as f:
        while chunk := up.file.read(1 << 20):
            size += len(chunk)
            if size > MAX_FILE:
                raise ReceiptError(f"{name}: larger than {MAX_FILE >> 20} MB.")
            sha.update(chunk)
            f.write(chunk)
    try:
        if page.kind == PROOF and pdf.is_pdf(dest):
            page.pdf_pages = pdf.check_file(dest)
        else:
            photo.check_file(dest)
    except photo.PhotoError as e:
        raise ReceiptError(f"{name}: {e}.") from e
    page.sha256 = sha.hexdigest()


def next_number(db: Session) -> int:
    """Numbers are never reused, also not after a delete: they become the IDs in the Google Sheet."""
    row = db.get(Setting, COUNTER) or Setting(key=COUNTER, value={"last": 0})
    n = row.value["last"] + 1
    row.value = {"last": n}
    db.add(row)
    return n


def add_pages(db: Session, settings, jobs: JobRunner | None, files: list[UploadFile], receipt: Receipt | None = None,
              kind: str = RECEIPT, read_as: str | None = None) -> Receipt:
    """Add photos to a receipt (None = a new one). All files are taken, or none.
    jobs None: the caller starts the jobs."""
    files = [f for f in files if f.filename]
    if not files:
        raise ReceiptError("No photo was received.")
    old = _siblings(receipt, kind) if receipt else []
    if len(files) + len(old) > MAX_PAGES:
        raise ReceiptError(f"A receipt can have at most {MAX_PAGES} {'pages' if kind == RECEIPT else 'proofs of payment'}.")
    is_new = receipt is None
    if receipt and kind == RECEIPT:
        _pages_open(receipt)
    rid = new_id() if is_new else receipt.id
    pages: list[Page] = []
    try:
        for up in files:
            page = Page(id=new_id(), receipt_id=rid, kind=kind, original_name=(up.filename or "photo")[-255:], status=PROCESSING)
            pages.append(page)
            _store(up, original_path(settings, page), page)
        if is_new:
            receipt = Receipt(id=rid, number=next_number(db), read_as=read_as)
            db.add(receipt)
        start = max((p.position for p in old), default=-1) + 1
        for i, page in enumerate(pages):
            page.position = start + i
            receipt.all_pages.append(page)
        db.commit()
    except Exception:
        db.rollback()
        for page in pages:
            original_path(settings, page).unlink(missing_ok=True)
        if is_new:
            shutil.rmtree(folder(settings, rid), ignore_errors=True)
        raise
    for page in pages if jobs else []:
        jobs.enqueue(db, PREPARE, page.id)
    return receipt


def add_slips(db: Session, settings, jobs: JobRunner, files: list[UploadFile]) -> list[Receipt]:
    """Expenses without a receipt: every payment slip is one of its own. All files are taken, or none."""
    files = [f for f in files if f.filename]
    if not files:
        raise ReceiptError("No photo was received.")
    if len(files) > MAX_PAGES:
        raise ReceiptError(f"At most {MAX_PAGES} payment slips at a time.")
    made: list[Receipt] = []
    try:
        for f in files:
            made.append(add_pages(db, settings, None, [f], kind=PROOF))
    except Exception:
        for r in made:
            remove(db, settings, r)
        raise
    for r in made:
        jobs.enqueue(db, PREPARE, r.proofs[0].id)
    return made


def _read_now(page: Page, settings) -> bool:
    """A new payment slip or online order is read at once: there is no outline to check first."""
    r = page.receipt
    if (r.status != DRAFT or not (r.slip_only or r.read_as) or not settings.ai_api_key
            or any(p.status != READY for p in r.documents)):
        return False
    r.status, r.read_error = READING, None
    return True


def refs_of_deleted(db: Session, sha256: str) -> str | None:
    d = next((d for d in db.scalars(select(DeletedReceipt)) if sha256 in d.hashes), None)
    if d is None:
        return None
    return f"{d.ref}, which was confirmed and then deleted{' (its rows are still in the Google Sheet)' if d.sent else ''}"


def twins(db: Session, receipt: Receipt) -> dict[str, str]:
    """page id -> where the very same photo was added before."""
    out = {}
    hashes = [p.sha256 for p in receipt.all_pages]
    others = list(db.scalars(select(Page).where(Page.sha256.in_(hashes)).options(selectinload(Page.receipt))))
    for p in receipt.all_pages:
        for o in others:
            if o.sha256 != p.sha256 or o.id == p.id:
                continue
            if o.receipt_id != p.receipt_id:
                out[p.id] = o.receipt.ref
            elif (o.kind, o.position) < (p.kind, p.position):
                out.setdefault(p.id, "this receipt")
        if p.id not in out and (gone := refs_of_deleted(db, p.sha256)):
            out[p.id] = gone
    return out


# ── page images ────────────────────────────────────────────────────────

def _build(settings, page: Page, img=None) -> None:
    img = photo.load(original_path(settings, page)) if img is None else img
    photo.write_jpeg(image_path(settings, page, "page"),
                     photo.straighten(img, page.corners or page.auto_corners or photo.FULL, page.turn))
    page.rev += 1


def _prepared(db: Session, page: Page, ctx) -> None:
    page.status, page.error = READY, None
    if _read_now(page, ctx.settings):
        ctx.runner.enqueue(db, READ, page.receipt_id)
    db.commit()


@handler(PREPARE)
def prepare(db: Session, job: Job, ctx) -> None:
    page = db.get(Page, job.target)
    if page is None:
        return  # removed in the meantime
    try:
        original = original_path(ctx.settings, page)
        if page.pdf_pages:
            photo.write_jpeg(image_path(ctx.settings, page, "page"), pdf.preview(original))
            page.rev += 1
            _prepared(db, page, ctx)
            return
        img = photo.load(original)
        online = page.kind == RECEIPT and page.receipt.read_as == ONLINE
        found = photo.Outline(photo.FULL) if online else photo.find_paper(img)
        page.auto_corners, page.problems = found.corners, found.problems
        if page.kind == PROOF:
            page.corners = photo.FULL  # the detected outline is one tap away in the corner editor
        photo.write_jpeg(image_path(ctx.settings, page, "photo"), photo.shrink(img, PHOTO_SIDE), 80)
        _build(ctx.settings, page, img)
        _prepared(db, page, ctx)
    except Exception as e:
        db.rollback()
        page = db.scalar(select(Page).where(Page.id == job.target))
        if page is None:
            return
        log.exception("page %s", job.target)
        page.status = FAILED
        page.error = str(e) if isinstance(e, photo.PhotoError) else "The photo could not be processed."
        db.commit()


def not_reading(receipt: Receipt) -> None:
    if receipt.status == READING:
        raise ReceiptError("The receipt is being read. Please wait until that is done.")


def _pages_open(receipt: Receipt) -> None:
    not_reading(receipt)
    if receipt.status == CONFIRMED:
        raise ReceiptError("This receipt is confirmed. Press Edit before changing its pages.")


def _siblings(receipt: Receipt, kind: str) -> list[Page]:
    return receipt.pages if kind == RECEIPT else receipt.proofs


def _open(page: Page) -> None:
    if page.kind == RECEIPT:
        _pages_open(page.receipt)


def _ready(page: Page) -> None:
    _open(page)
    if page.pdf_pages:
        raise ReceiptError("A PDF is kept as it is.")
    if page.status != READY:
        raise ReceiptError("This page is not ready yet.")


def turn(db: Session, settings, page: Page) -> None:
    """A quarter turn clockwise."""
    _ready(page)
    page.turn = (page.turn + 90) % 360
    _build(settings, page)
    db.commit()


def set_corners(db: Session, settings, page: Page, corners: list | None) -> None:
    """Corners set by hand; None = back to the detected ones."""
    _ready(page)
    if corners is not None and (why := photo.corner_problem(corners)):
        raise ReceiptError(why)
    page.corners = corners
    _build(settings, page)
    db.commit()


def move(db: Session, page: Page, step: int) -> None:
    _open(page)
    pages = _siblings(page.receipt, page.kind)
    i = pages.index(page)
    if 0 <= i + step < len(pages):
        pages.insert(i + step, pages.pop(i))
    for n, p in enumerate(pages):
        p.position = n
    db.commit()


# ── removing (from this PC only; Google is never touched) ──────────────

def remove_page(db: Session, settings, page: Page) -> None:
    _open(page)
    files = [original_path(settings, page), image_path(settings, page, "photo"), image_path(settings, page, "page")]
    db.delete(page)
    db.commit()
    for f in files:
        try:
            f.unlink(missing_ok=True)
        except OSError:  # Windows: still being sent to a browser
            log.warning("could not remove %s", f)


def remove(db: Session, settings, receipt: Receipt) -> None:
    path = folder(settings, receipt.id)
    if receipt.status == CONFIRMED or any(e.remote_id for e in receipt.exports):
        db.add(DeletedReceipt(number=receipt.number, vendor=receipt.vendor, tax_id=receipt.tax_id, doc_no=receipt.doc_no,
                              hashes=[p.sha256 for p in receipt.documents],
                              sent=any(e.remote_id for e in receipt.exports if e.target == "sheet")))
    db.delete(receipt)
    db.commit()
    shutil.rmtree(path, ignore_errors=True)
