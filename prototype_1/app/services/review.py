"""Checking and correcting what was read, and turning a receipt into transactions."""

import datetime as dt
from dataclasses import dataclass, field

from sqlalchemy import select, true
from sqlalchemy.orm import Session

from app.models import Category, DeletedReceipt, Line, Receipt, Vendor
from app.models.receipt import ADDED, AI, CONFIRMED, INCLUDED, ITEMS, NONE, REVIEW, SEPARATE, SIMILAR, SPREAD, USER
from app.pipeline import extract, taxid
from app.pipeline.split import split
from app.services import known, receipts
from app.services.receipts import ReceiptError

SURE = 80  # below this confidence a value is pointed out
SAME_PURCHASE = dt.timedelta(days=3)  # between a receipt and its payment


# ── transactions ───────────────────────────────────────────────────────

@dataclass
class Transaction:
    ref: str  # Line ID in the Google Sheet
    kind: str  # item | discount | vat
    description: str
    qty: float | None
    amount: int  # satang, after its share of discount and VAT
    category: Category | None
    line: Line | None = None


def _share(r: Receipt, amount: int, mode: str | None, flag: str, base: dict[str, int], what: str) -> dict[str, int]:
    """line id -> its part of the receipt's discount or VAT. {} when it stays a separate transaction."""
    if not amount or mode == SEPARATE:
        return {}
    if mode is None:
        raise ReceiptError(f"Choose what the {what} of {baht(amount)} applies to.")
    lines = [x for x in r.lines if base[x.id] > 0 and (mode == SPREAD or getattr(x, flag))]
    if not lines:
        raise ReceiptError(f"Tick the items the {what} applies to." if mode == ITEMS else f"There is no item for the {what}.")
    if what == "discount" and sum(base[x.id] for x in lines) < amount:
        raise ReceiptError("The discount is larger than the items it applies to.")
    return dict(zip([x.id for x in lines], split(amount, [base[x.id] for x in lines]), strict=True))


def transactions(r: Receipt) -> list[Transaction]:
    """What goes into the sheet. Raises ReceiptError while a choice is missing."""
    cost = {x.id: x.net or 0 for x in r.lines}
    discount, vat = r.discount or 0, (r.vat or 0) if r.vat_mode == ADDED else 0
    off = _share(r, discount, r.discount_mode, "takes_discount", cost, "discount")
    cost = {k: v - off.get(k, 0) for k, v in cost.items()}
    plus = _share(r, vat, r.vat_apply, "takes_vat", cost, "VAT")
    out = [Transaction(x.ref, "item", x.description, x.qty, cost[x.id] + plus.get(x.id, 0), x.category, x) for x in r.lines]
    if discount and r.discount_mode == SEPARATE:
        out.append(Transaction(f"{r.ref}-D", "discount", "ส่วนลด / Discount", None, -discount, r.discount_category))
    if vat and r.vat_apply == SEPARATE:
        out.append(Transaction(f"{r.ref}-V", "vat", "VAT", None, vat, r.vat_category))
    return out


# ── checks ─────────────────────────────────────────────────────────────

@dataclass
class Check:
    missing: list[str] = field(default_factory=list)  # confirming is refused until these are solved
    problems: list[str] = field(default_factory=list)  # may be right after all: "Confirm anyway"
    lines: dict[str, list[str]] = field(default_factory=dict)  # line id -> what to look at
    items: int = 0  # sum of the lines, satang
    amounts: dict[str, int] = field(default_factory=dict)  # line id -> after discount and VAT, where different
    by_category: list[tuple[str, int]] = field(default_factory=list)
    grand: int | None = None  # sum of the transactions


def baht(v: int) -> str:
    return f"{v / 100:,.2f}"


def _line(x: Line) -> list[str]:
    why = [] if x.description else ["Enter a name"]
    g = extract.gross(x.qty, x.unit_price)
    if x.net is None:
        why.append("Amount missing")
    elif g is not None and not extract.near(g - x.discount, x.net, max(extract.TOLERANCE, round((x.qty or 0) / 2))):
        why.append(f"{x.qty:g} × {baht(x.unit_price)}{f' − {baht(x.discount)}' if x.discount else ''} is not {baht(x.net)}")
    if x.category_id is None:
        why.append("Choose a category")
    elif x.source == SIMILAR:
        why.append("Like a known item: check the category")
    elif x.source == AI and x.category_confidence is not None and x.category_confidence < SURE:
        why.append("Category is uncertain")
    if x.confidence is not None and x.confidence < SURE:
        why.append("Hard to read")
    return why


def _counted_twice(db: Session, r: Receipt) -> list[str]:
    """The same purchase, once by its receipt and once by its payment slip."""
    out = []
    if r.slip_only:
        twins = receipts.twins(db, r)
        out += [f"The same payment slip is already in {t}." for t in dict.fromkeys(twins[p.id] for p in r.proofs if p.id in twins)]
    if r.total and r.date:
        near = select(Receipt).where(Receipt.total == r.total, Receipt.id != r.id,
                                     Receipt.date.between(r.date - SAME_PURCHASE, r.date + SAME_PURCHASE)).order_by(Receipt.number)
        for o in db.scalars(near):
            pair = {r.evidence, o.evidence}
            if any(o.ref in x for x in out):
                continue
            if "none" in pair and len(pair) == 2 and known.norm(r.vendor) == known.norm(o.vendor):
                out.append(f"{o.ref} ({o.vendor or 'no vendor'}, {o.date:%d %b %Y}) has the same amount and name. Is it the same purchase?")
                continue
            if pair != {"receipt", "slip"}:
                continue
            what, do = (("a receipt", "add this slip there as proof of payment") if r.slip_only
                        else ("a payment slip", "add the photo of this receipt there"))
            out.append(f"{o.ref} ({o.vendor or 'no vendor'}, {o.date:%d %b %Y}) is {what} of the same amount. "
                       f"If it is the same purchase, {do} and delete this one.")
    return out


def check(db: Session, r: Receipt) -> Check:
    """Computed whenever it is shown, so it is always about the current values."""
    c = Check(lines={x.id: why for x in r.lines if (why := _line(x))}, items=sum(x.net or 0 for x in r.lines))
    if not r.vendor:
        c.missing.append("Enter the vendor." if r.pages else "Enter who was paid.")
    if r.date is None:
        c.missing.append("Enter the date.")
    if r.total is None and r.evidence != "none":
        c.missing.append("Enter the total.")
    if not r.lines:
        c.missing.append("Add at least one item.")
    if any(not x.description for x in r.lines):
        c.missing.append("Some items have no name.")
    if any(x.net is None for x in r.lines):
        c.missing.append("Some items have no amount.")
    if any(x.category_id is None for x in r.lines):
        c.missing.append("Some items have no category.")
    try:
        tx = transactions(r)
    except ReceiptError as e:
        c.missing.append(str(e))
    else:
        if any(t.category is None for t in tx if t.kind != "item"):
            c.missing.append("Choose a category for the separate discount or VAT.")
        c.grand = sum(t.amount for t in tx)
        c.amounts = {t.line.id: t.amount for t in tx if t.line and t.amount != (t.line.net or 0)}
        sums: dict[str, int] = {}
        order = {}
        for t in tx:
            name = t.category.name if t.category else "No category"
            sums[name] = sums.get(name, 0) + t.amount
            order[name] = t.category.position if t.category else 10**6
        c.by_category = sorted(sums.items(), key=lambda kv: order[kv[0]])

    got = c.items - (r.discount or 0) + ((r.vat or 0) if r.vat_mode == ADDED else 0)
    if r.total is not None and r.lines and not extract.near(got, r.total):
        c.problems.append(f"The items add up to {baht(got)}, but the total is {baht(r.total)}.")
    if r.tax_id and not taxid.valid(r.tax_id):
        c.problems.append("The tax ID cannot be right (its check digit does not fit).")
    elif r.tax_id in known.own_tax_ids(db):
        c.problems.append("This is your own tax ID, not the vendor's.")
    if r.date:
        today = dt.date.today()
        if r.date > today + dt.timedelta(days=1):
            c.problems.append("The date is in the future.")
        elif r.date < today - dt.timedelta(days=366):
            c.problems.append("The date is more than a year ago.")
    c.problems += _counted_twice(db, r)
    if r.doc_no and (r.tax_id or r.vendor or r.slip_only):
        for model in (Receipt, DeletedReceipt):
            # a payment's reference is unique by itself, whatever name was read or typed
            same = true() if r.slip_only else model.tax_id == r.tax_id if r.tax_id else model.vendor == r.vendor
            for o in db.scalars(select(model).where(model.doc_no == r.doc_no, model.number != r.number, same)):
                gone = (" It was deleted here, but its rows are still in the Google Sheet." if model is DeletedReceipt and o.sent
                        else " It was confirmed and then deleted." if model is DeletedReceipt else "")
                c.problems.append(f"{o.ref} has the same {'reference' if r.slip_only else 'vendor and document'} number.{gone}")
    return c


# ── editing ────────────────────────────────────────────────────────────

def _editable(r: Receipt) -> None:
    if r.status != REVIEW:
        raise ReceiptError("This receipt cannot be edited right now.")


def _text(v: str, limit: int) -> str | None:
    return " ".join(v.split())[:limit] or None


def save(db: Session, r: Receipt, form) -> tuple[list[str], bool]:
    """Take over the review form. Returns (values that could not be used, whether the page must be reloaded).

    An unusable value is reported and the old one stays. Reload: the app recognised
    the vendor and filled in fields the browser does not know about.
    """
    _editable(r)
    errors: list[str] = []

    def money(name: str, label: str, old: int | None, sign: bool = False) -> int | None:
        raw = form.get(name)
        if raw is None:
            return old
        if not raw.strip():
            return None
        v = extract.satang(raw)
        if v is None:
            errors.append(f"{label}: “{raw.strip()[:30]}” is not an amount.")
            return old
        return v if sign else abs(v)

    def category(name: str, old: str | None) -> str | None:
        cid = form.get(name)
        if cid is None:
            return old
        return cid if cid and db.get(Category, cid) else None

    before = (known.norm(r.vendor), r.tax_id)
    for name, limit in (("vendor", 200), ("doc_no", 100)):
        if name in form:
            setattr(r, name, _text(form[name], limit))
    if "tax_id" in form:
        r.tax_id = taxid.digits(form["tax_id"])[:20] or None
    if "note" in form:
        r.note = form["note"].replace("\r\n", "\n").strip()[:2000] or None
    if "date" in form:
        try:
            r.date = dt.date.fromisoformat(form["date"]) if form["date"] else None
        except ValueError:
            errors.append("The date is not valid.")
    r.total = money("total", "Total", r.total, sign=True)
    r.discount = money("discount", "Discount", r.discount) or 0
    r.vat = money("vat", "VAT", r.vat)
    if form.get("vat_mode") in (INCLUDED, ADDED, NONE):
        r.vat_mode = form["vat_mode"]
    if form.get("discount_mode") in (SPREAD, ITEMS, SEPARATE):
        r.discount_mode = form["discount_mode"]
    if form.get("vat_apply") in (SPREAD, ITEMS, SEPARATE):
        r.vat_apply = form["vat_apply"]
    r.discount_category_id = category("discount_category", r.discount_category_id)
    r.vat_category_id = category("vat_category", r.vat_category_id)

    for x in r.lines:
        k = f"l-{x.id}-"
        if k + "description" not in form:
            continue  # added in another window in the meantime
        x.description = _text(form[k + "description"], 500) or x.description
        label = x.description[:30] or "New item"
        x.code = _text(form.get(k + "code", x.code or ""), 64)
        raw = form.get(k + "qty", "").strip()
        q = extract._decimal(raw) if raw else None
        if raw and q is None:
            errors.append(f"{label}: “{raw[:30]}” is not a quantity.")
        else:
            x.qty = None if q is None else float(q)
        x.unit_price = money(k + "unit_price", label, x.unit_price)
        x.discount = money(k + "discount", label, x.discount) or 0
        x.net = money(k + "net", label, x.net, sign=True)
        cid = category(k + "category", x.category_id)
        if cid != x.category_id:
            x.category_id, x.source = cid, USER
        x.takes_discount, x.takes_vat = k + "takes_discount" in form, k + "takes_vat" in form

    if r.evidence == "none":  # no printed total to compare with: it follows from the items
        r.total = (sum(x.net for x in r.lines) - (r.discount or 0) + ((r.vat or 0) if r.vat_mode == ADDED else 0)
                   if r.lines and all(x.net is not None for x in r.lines) else None)

    reload = False
    if r.tax_id != before[1]:
        reload = known.recognise(db, r)
    elif known.norm(r.vendor) != before[0] and not (taxid.valid(r.tax_id) and r.vendor_id):
        reload = known.recognise(db, r)  # a new name for a vendor known by tax ID is a correction: kept
    db.commit()
    db.expire_all()
    return errors, reload


def add_line(db: Session, r: Receipt) -> Line:
    _editable(r)
    r.last_line += 1
    x = Line(number=r.last_line, position=max((y.position for y in r.lines), default=-1) + 1, description="",
             qty=1, discount=0, source=USER)
    r.lines.append(x)
    db.commit()
    return x


def remove_line(db: Session, r: Receipt, line_id: str) -> None:
    _editable(r)
    if x := next((x for x in r.lines if x.id == line_id), None):
        r.lines.remove(x)
        db.commit()


def take_vendor(db: Session, r: Receipt, vendor_id: str) -> None:
    _editable(r)
    if v := db.get(Vendor, vendor_id):
        known.accept_vendor(db, r, v)
        db.commit()


def confirm(db: Session, r: Receipt, anyway: bool) -> int:
    """Finish the review and learn from it. Returns the number of items that are new to the app."""
    _editable(r)
    c = check(db, r)
    if c.missing:
        raise ReceiptError(" ".join(c.missing))
    if c.problems and not anyway:
        raise ReceiptError(" ".join(c.problems))
    new = known.learn(db, r)
    r.status = CONFIRMED
    db.commit()
    return new


def reopen(db: Session, r: Receipt) -> None:
    if r.status == CONFIRMED:
        r.status = REVIEW
        db.commit()
