"""Send a confirmed receipt to Google: its transactions to the sheet, its PDF to Drive. Two separate
buttons, each with its own Export row, which also tells whether Google has the current version."""

import hashlib
import json
import logging
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.jobs import JobRunner, handler
from app.models import Export, Job, Receipt
from app.models.base import utcnow
from app.models.receipt import CONFIRMED
from app.services import compiled, drive, review, sheets
from app.services import settings as app_settings
from app.services.google import Google, GoogleError
from app.services.receipts import ReceiptError

log = logging.getLogger("app.sending")

SHEET, DRIVE = "sheet", "drive"  # export.target
JOBS = {SHEET: "send_sheet", DRIVE: "send_drive"}
SENDING, DONE, FAILED = "sending", "done", "failed"  # export.status
FOLDERS = "drive_folders"  # setting: path -> folder ID


def export(r: Receipt, target: str) -> Export | None:
    return next((e for e in r.exports if e.target == target), None)


def pdf_link(r: Receipt) -> str | None:
    e = export(r, DRIVE)
    return drive.link(e.remote_id) if e and e.remote_id and e.sent_at else None


def rows(r: Receipt) -> list[dict]:
    """The receipt's transactions as sheet rows, without the PDF link and the time of sending."""
    return [{"Line ID": t.ref, "Receipt ID": r.ref, "Date": r.date, "Vendor": r.vendor, "Document no.": r.doc_no,
             "Description": t.description, "Qty": t.qty, "Net amount": Decimal(t.amount) / 100,
             "Category": t.category.name if t.category else None, "Type": t.kind, "Evidence": r.evidence} for t in review.transactions(r)]


def key(values: list[dict]) -> str:
    # "receipt" is left out: what was sent before there was this column must not count as changed
    values = [{k: v for k, v in x.items() if (k, v) != ("Evidence", "receipt")} for x in values]
    return hashlib.sha256(json.dumps(values, default=str, ensure_ascii=False).encode()).hexdigest()


def state(r: Receipt, target: str, spreadsheet: dict | None = None) -> str:
    """new | sending | failed | sent | changed | elsewhere (= sent to a spreadsheet that is no longer the chosen one)"""
    e = export(r, target)
    if e is None:
        return "new"
    if e.status in (SENDING, FAILED):
        return e.status
    if target == DRIVE:
        return "sent" if e.key == compiled.key(r) else "changed"
    if not spreadsheet or e.remote_id != spreadsheet["id"]:
        return "elsewhere"
    try:
        return "sent" if e.key == key(rows(r)) else "changed"
    except ReceiptError:  # being edited, and a choice is missing
        return "changed"


def start(db: Session, google: Google, jobs: JobRunner, r: Receipt, target: str) -> None:
    if r.status != CONFIRMED:
        raise ReceiptError("Confirm the receipt before sending it.")
    if not google.connected:
        raise ReceiptError("Google is not connected yet. Open Settings on the PC and connect it.")
    if target == SHEET and not app_settings.get(db, app_settings.SPREADSHEET):
        raise ReceiptError("No spreadsheet is chosen. Open Settings on the PC.")
    if target == DRIVE and (why := compiled.blocked(r)):
        raise ReceiptError(why)
    _queue(db, jobs, r, target)


def _queue(db: Session, jobs: JobRunner, r: Receipt, target: str) -> None:
    e = export(r, target)
    if e is None:
        e = Export(target=target)
        r.exports.append(e)
    e.status, e.message = SENDING, None
    db.commit()
    jobs.enqueue(db, JOBS[target], r.id)


def _find(db: Session, receipt_id: str, target: str) -> tuple[Receipt, Export] | None:
    r = db.scalar(select(Receipt).where(Receipt.id == receipt_id))
    return (r, e) if r and (e := export(r, target)) else None


def _run(db: Session, job: Job, ctx, target: str, send) -> None:
    """send(db, ctx, receipt, export) -> (remote ID, key of what was sent, message)"""
    if (got := _find(db, job.target, target)) is None:
        return
    try:
        if got[0].status != CONFIRMED:
            raise GoogleError("The receipt was opened for editing before it was sent. Confirm it and send again.")
        remote_id, sent_key, message = send(db, ctx, *got)
        db.expire_all()
        if (got := _find(db, job.target, target)) is None:
            return  # deleted in the meantime; what was sent stays at Google
        e = got[1]
        e.status, e.remote_id, e.key, e.sent_at, e.message = DONE, remote_id, sent_key, utcnow(), message
        db.commit()
    except Exception as x:
        mine = isinstance(x, (GoogleError, ReceiptError))
        if not mine:
            log.exception("%s %s", job.kind, job.target)
        db.rollback()
        db.expire_all()
        if got := _find(db, job.target, target):
            got[1].status = FAILED
            got[1].message = str(x)[:1000] if mine else "Something went wrong. Please try again."
            db.commit()


@handler(JOBS[SHEET])
def run_sheet(db: Session, job: Job, ctx) -> None:
    _run(db, job, ctx, SHEET, _to_sheet)


def _to_sheet(db: Session, ctx, r: Receipt, e: Export) -> tuple[str, str, str]:
    if not (chosen := app_settings.get(db, app_settings.SPREADSHEET)):
        raise GoogleError("No spreadsheet is chosen. Open Settings on the PC.")
    values = rows(r)
    url = pdf_link(r)
    more = {"PDF link": sheets.Link(url) if url else None, "Sent at": datetime.now().replace(microsecond=0)}

    def writing() -> None:
        # From here on, the rows in the sheet may be ours, even if Google's answer gets lost.
        e.remote_id, e.key = chosen["id"], None
        db.commit()

    ref, first = r.ref, e.remote_id is None
    db.commit()  # nothing stays open in the database during the calls
    done = sheets.sync_receipt(ctx.runner.google, chosen["id"], ref, [x | more for x in values], first=first,
                               before_write=writing)
    words = {"added": "added", "updated": "updated", "zeroed": "set to 0"}
    message = ", ".join(f"{n} row{'' if n == 1 else 's'} {words[k]}" for k, n in done.items() if n)
    return chosen["id"], key(values), message


@handler(JOBS[DRIVE])
def run_drive(db: Session, job: Job, ctx) -> None:
    r = db.get(Receipt, job.target)
    before = pdf_link(r) if r else None
    _run(db, job, ctx, DRIVE, _to_drive)
    # The sheet has a column for the link: fill it in when the rows are already there and nothing else changed.
    # Otherwise the link goes along when the user sends the rows.
    db.expire_all()
    r = db.scalar(select(Receipt).where(Receipt.id == job.target))
    if r and r.status == CONFIRMED and pdf_link(r) not in (None, before) \
            and state(r, SHEET, app_settings.get(db, app_settings.SPREADSHEET)) == "sent":
        _queue(db, ctx.runner, r, SHEET)


def _to_drive(db: Session, ctx, r: Receipt, e: Export) -> tuple[str, str, str]:
    g = ctx.runner.google
    path, sent_key, name, names = compiled.make(ctx.settings, r), compiled.key(r), compiled.file_name(r), compiled.folder_names(r)
    file_id = e.remote_id
    cache = dict(app_settings.get(db, FOLDERS) or {})
    db.commit()  # nothing stays open in the database during the calls
    ids = [file_id]

    def reserve(new: str) -> None:
        ids[0] = new
        e.remote_id, e.key, e.sent_at = new, None, None
        db.commit()

    try:
        folder = drive.folders(g, names, cache)
    finally:
        app_settings.put(db, FOLDERS, cache)
    done = drive.put(g, file_id, folder, name, path, reserve)
    where = " / ".join([drive.ROOT, *names])
    return ids[0], sent_key, f"{'Added to' if done == 'added' else 'Updated in'} {where}"
