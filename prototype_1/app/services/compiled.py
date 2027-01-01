"""The PDF of a confirmed receipt: its pages, then the proof of payment. Without either, a page that lists the expense.

Made when it is asked for and kept as <receipt folder>/pdf/<key>.pdf. The key changes with
everything that is in the PDF, so an outdated file is never handed out.
"""

import hashlib
import json
import re
import threading
from pathlib import Path

from app.models import Receipt
from app.models.receipt import CONFIRMED, FAILED, PROCESSING
from app.pipeline import pdf
from app.pipeline.photo import PhotoError
from app.services import receipts, review
from app.services.receipts import ReceiptError


def _clean(text: str, limit: int) -> str:
    """Usable in a file or folder name, on Windows as well."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", text)
    return " ".join(text.split())[:limit].strip(" .-")


def file_name(r: Receipt) -> str:
    """2026-10-16_Makro_409901063249_R-000123.pdf"""
    parts = [r.date.isoformat() if r.date else "", _clean(r.vendor or "", 60), _clean(r.doc_no or "", 40), r.ref]
    return "_".join(p for p in parts if p) + ".pdf"


def folder_names(r: Receipt) -> list[str]:
    """In Google Drive: the vendor, then the month of the receipt's date."""
    return [_clean(r.vendor or "", 60) or "No vendor", r.date.strftime("%Y-%m") if r.date else "No date"]


def _sheet(r: Receipt) -> dict:
    """What the page of an expense without any document says."""
    tx = review.transactions(r)
    facts = [("เลขที่ / Number", r.ref), ("วันที่ / Date", r.date.strftime("%d/%m/%Y") if r.date else ""), ("จ่ายให้ / Paid to", r.vendor or "")]
    if r.doc_no:
        facts.append(("เลขที่เอกสาร / Document no.", r.doc_no))
    return {"title": "บันทึกค่าใช้จ่าย / Expense record", "subtitle": "ไม่มีใบเสร็จ บันทึกด้วยมือ / No receipt, entered by hand",
            "facts": facts, "head": ["รายการ / Item", "หมวด / Category", "จำนวน / Qty", "บาท / Baht"],
            "rows": [[t.description, t.category.name if t.category else "", "" if t.qty is None else f"{t.qty:g}", review.baht(t.amount)]
                     for t in tx] + [["รวม / Total", "", "", review.baht(sum(t.amount for t in tx))]],
            "end": ["หมายเหตุ / Note:", *r.note.splitlines()] if r.note else []}


def key(r: Receipt) -> str:
    parts = [pdf.LAYOUT, file_name(r), *(f"{p.id}:{p.rev}" for p in [*r.pages, *r.proofs])]
    if r.evidence == "none" and r.status == CONFIRMED:
        parts.append(json.dumps(_sheet(r), ensure_ascii=False))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def blocked(r: Receipt) -> str | None:
    """Why there can be no PDF right now."""
    if r.status != CONFIRMED:
        return "Confirm the receipt first."
    both = [*r.pages, *r.proofs]
    if any(p.status == PROCESSING for p in both):
        return "The photos are still being prepared."
    if any(p.status == FAILED for p in both):
        return "Remove the file that failed first."
    return None


def make(settings, r: Receipt) -> Path:
    if why := blocked(r):
        raise ReceiptError(why)
    dest = receipts.folder(settings, r.id) / "pdf" / f"{key(r)}.pdf"
    if dest.exists():
        return dest
    sheet = dest.with_name(f"sheet-{threading.get_ident()}.tmp")
    parts = [("pdf", receipts.original_path(settings, p)) if p.pdf_pages else ("image", receipts.image_path(settings, p, "page"))
             for p in [*r.pages, *r.proofs]]
    try:
        if not parts:
            pdf.write_sheet(sheet, **_sheet(r))
            parts = [("pdf", sheet)]
        pdf.compile_pdf(parts, dest, file_name(r).removesuffix(".pdf"))
    except (PhotoError, OSError, RuntimeError) as e:
        receipts.log.exception("PDF of %s", r.ref)
        raise ReceiptError("The PDF could not be made. Check that all pages below are shown, and try again.") from e
    finally:
        sheet.unlink(missing_ok=True)
    for old in dest.parent.glob("*.pdf"):
        if old != dest:
            try:
                old.unlink()
            except OSError:  # Windows: still being sent to a browser; goes next time
                pass
    return dest
