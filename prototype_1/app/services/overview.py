"""The first page: which receipts are shown, what was spent, and the exports (CSV and one PDF).

The period and the vendor decide the total and the exports. Search and status only narrow the list.
Only confirmed receipts are counted, with the same amounts that go into the Google Sheet.
"""

import csv
import io
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Receipt
from app.models.base import new_id
from app.models.receipt import CONFIRMED, DRAFT, READING
from app.pipeline import pdf
from app.pipeline.photo import PhotoError
from app.services import compiled, review, sending, sheets
from app.services.receipts import ReceiptError, log

PERIODS = [("1", "This month"), ("2", "Last 2 months"), ("4", "Last 4 months"), ("custom", "Custom range"), ("all", "All time")]
STATUSES = [("", "All"), ("open", "Not confirmed"), ("draft", "Not read"), ("review", "To review"), ("confirmed", "Confirmed"),
            ("unsent", "Not completely sent"), ("noproof", "No proof of payment")]
SORTS = [("", "Newest first"), ("vendor", "By vendor")]


# ── months, written as 2026-10 ─────────────────────────────────────────

def month_text(m: str) -> str:
    return datetime.strptime(m, "%Y-%m").strftime("%b %Y")


def _back(m: str, n: int) -> str:
    """The month n months before."""
    i = int(m[:4]) * 12 + int(m[5:]) - 1 - n
    return f"{i // 12:04}-{i % 12 + 1:02}"


def month_of(r: Receipt) -> str:
    """A receipt that has no date yet belongs to the month it was added in (in the PC's time zone)."""
    return (r.date or r.created_at.replace(tzinfo=UTC).astimezone()).strftime("%Y-%m")


@dataclass
class Period:
    choice: str
    start: str = ""  # first and last month; empty = all time
    end: str = ""

    @classmethod
    def read(cls, choice: str, start: str, end: str, today: date | None = None) -> "Period":
        now = (today or date.today()).strftime("%Y-%m")
        if choice == "all":
            return cls("all")
        if choice == "custom":
            start, end = (m if re.fullmatch(r"[12]\d{3}-(0[1-9]|1[0-2])", m) else "" for m in (start, end))
            if not start and not end:
                start, end = f"{now[:4]}-01", now
            return cls("custom", *sorted([start or end, end or start]))
        choice = choice if choice in ("1", "2", "4") else "1"
        return cls(choice, _back(now, int(choice) - 1), now)

    def has(self, m: str) -> bool:
        return not self.start or self.start <= m <= self.end

    @property
    def text(self) -> str:
        if not self.start:
            return "All time"
        a, b = month_text(self.start), month_text(self.end)
        return a if a == b else f"{a} – {b}"

    @property
    def months(self) -> list[str]:
        """Newest first. Empty for all time."""
        out, m = [], self.end
        while self.start and m >= self.start:
            out.append(m)
            m = _back(m, 1)
        return out


# ── the page ───────────────────────────────────────────────────────────

@dataclass
class Overview:
    period: Period
    vendor: str
    any: bool  # there are receipts at all
    vendors: list[str]
    chosen: list[Receipt]  # by period and vendor, newest first
    confirmed: list[Receipt]  # of those, oldest first: what is counted and exported
    total: int = 0  # satang
    by_month: list[tuple[str, int]] = field(default_factory=list)
    open: int = 0  # not confirmed, so not counted
    outside: list[Receipt] = field(default_factory=list)  # of the same vendor, in other months: the page says that they exist


def amount(r: Receipt) -> int:
    """After discount and VAT: the sum of its rows in the sheet."""
    return sum(t.amount for t in review.transactions(r))


def _thai(text: str) -> str:
    """Sort key: Thai puts words in order of their first consonant, also when a vowel is written before it."""
    return re.sub("([เ-ไ])([ก-ฮ])", r"\2\1", text.casefold())


def load(db: Session, period: Period, vendor: str = "") -> Overview:
    all_ = list(db.scalars(select(Receipt).options(
        selectinload(Receipt.all_pages), selectinload(Receipt.lines), selectinload(Receipt.exports)).order_by(Receipt.number.desc())))
    chosen = [r for r in all_ if period.has(month_of(r)) and (not vendor or r.vendor == vendor)]
    done = sorted((r for r in chosen if r.status == CONFIRMED), key=lambda r: (r.date or date.min, r.number))
    names = {r.vendor for r in all_ if r.vendor} | ({vendor} if vendor else set())
    o = Overview(period, vendor, bool(all_), sorted(names, key=_thai), chosen, done, open=len(chosen) - len(done))
    o.outside = [r for r in all_ if not period.has(month_of(r)) and (not vendor or r.vendor == vendor)]
    sums = dict.fromkeys(period.months if len(period.months) <= 12 else [], 0)
    for r in done:
        sums[month_of(r)] = sums.get(month_of(r), 0) + amount(r)
    o.total, o.by_month = sum(sums.values()), sorted(sums.items(), reverse=True)
    return o


def narrow(receipts: list[Receipt], q: str, status: str, sort: str) -> list[Receipt]:
    """The list under the total. "unsent" is left to the caller, who knows the spreadsheet."""
    def fits(r: Receipt) -> bool:
        if status == "open":
            ok = r.status != CONFIRMED
        elif status in ("noproof", "unsent"):
            ok = r.status == CONFIRMED and not (status == "noproof" and r.proofs)
        else:
            ok = not status or (DRAFT if r.status == READING else r.status) == status
        text = " ".join(filter(None, [r.ref, r.vendor, r.doc_no, r.note, *(x.description for x in r.lines)])).casefold()
        return ok and all(w in text for w in q.casefold().split())

    out = [r for r in receipts if fits(r)]
    if sort == "vendor":  # within a vendor the newest receipt first; those without a vendor last
        out.sort(key=lambda r: (r.date or date.min, r.number), reverse=True)
        out.sort(key=lambda r: (not r.vendor, _thai(r.vendor or "")))
    return out


# ── exports ────────────────────────────────────────────────────────────

def file_name(o: Overview, ending: str) -> str:
    """receipts_2026-01_2026-04_Makro.csv"""
    p = o.period
    parts = ["receipts", *(dict.fromkeys([p.start, p.end]) if p.start else ["all"]), compiled._clean(o.vendor, 60)]
    return "_".join(x for x in parts if x) + ending


def _text(value: str | None) -> str:
    """Excel would run a text that starts like this as a formula."""
    value = value or ""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def _doc_no(value: str | None) -> str:
    """Excel turns 409901063249 into 4.09901E+11, 0012 into 12 and 10-12 into a date. As ="..." it stays as it is."""
    value = value or ""
    if re.fullmatch(r"[\d\W_]*\d[\d\W_]*|\d+[eE]\d+", value):
        return '="' + value.replace('"', '""') + '"'
    return _text(value)


def to_csv(o: Overview) -> bytes:
    """The rows and columns of the Google Sheet. The UTF-8 mark at the start tells Excel how to read Thai."""
    out = io.StringIO(newline="")
    w = csv.DictWriter(out, sheets.COLUMNS)
    w.writeheader()
    for r in o.confirmed:
        e = sending.export(r, sending.SHEET)
        sent = e.sent_at.replace(tzinfo=UTC).astimezone().strftime("%Y-%m-%d %H:%M") if e and e.sent_at else ""
        for row in sending.rows(r):
            w.writerow(row | {
                "Vendor": _text(row["Vendor"]), "Document no.": _doc_no(row["Document no."]),
                "Description": _text(row["Description"]), "Category": _text(row["Category"]),
                "Qty": "" if row["Qty"] is None else f"{row['Qty']:.10g}", "Net amount": f"{row['Net amount']:.2f}",
                "PDF link": sending.pdf_link(r) or "", "Sent at": sent})
    return out.getvalue().encode("utf-8-sig")


JOINING = threading.Lock()  # one at a time: a long period can be hundreds of MB


def to_pdf(settings, o: Overview) -> Path:
    """All receipts one after the other, each followed by its proof of payment. The caller deletes the file."""
    parts = []
    for r in o.confirmed:
        try:
            parts.append((f"{r.date or ''} {r.vendor or ''} {r.ref}".strip(), compiled.make(settings, r)))
        except ReceiptError as e:
            raise ReceiptError(f"{r.ref}: {e}") from e
    folder = settings.data_dir / "exports"
    folder.mkdir(exist_ok=True)
    for old in folder.glob("*.pdf"):  # left behind when the app was stopped during a download
        if time.time() - old.stat().st_mtime > 86400:
            old.unlink(missing_ok=True)
    dest = folder / f"{new_id()}.pdf"
    try:
        with JOINING:
            pdf.join(parts, dest, file_name(o, ""))
    except (PhotoError, OSError, RuntimeError) as e:
        dest.unlink(missing_ok=True)
        log.exception("joined PDF")
        raise ReceiptError("The PDF could not be made. Please try again.") from e
    return dest
