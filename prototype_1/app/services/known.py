"""Known vendors and items: recognise them on a new receipt, and learn them from a confirmed one.

A lookup has the last word over the AI. Only confirming a receipt teaches the app
something; the AI's own guesses never do. The latest confirmation wins.
"""

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Category, KnownItem, Receipt, Setting, Vendor
from app.models.base import utcnow
from app.models.receipt import AI, KNOWN, SIMILAR
from app.pipeline import taxid

OWN = "own_tax_ids"
EXAMPLES = 100  # confirmed items sent to the AI
ALIKE_ITEM = 0.85
ALIKE_VENDOR = 0.7
MAX_NAMES = 30


class KnownError(ValueError):
    """Shown to the user."""


def norm(name: str | None) -> str:
    """For comparing names: no spaces, punctuation or upper case. Thai vowel and tone marks stay."""
    s = unicodedata.normalize("NFC", name or "").casefold()
    return "".join(c for c in s if unicodedata.category(c)[0] in "LNM")


def norm_code(code: str | None) -> str | None:
    return re.sub(r"[^0-9A-Z]", "", (code or "").upper()) or None


def alike(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else 0.0


def _with(names: list, *more: str | None) -> list:
    """Newest last, no doubles, at most MAX_NAMES. A new list, so that the change is saved."""
    out = list(names)
    for n in map(norm, more):
        if n:
            out = [x for x in out if x != n] + [n]
    return out[-MAX_NAMES:]


# ── own tax IDs ────────────────────────────────────────────────────────

def own_tax_ids(db: Session) -> list[str]:
    row = db.get(Setting, OWN)
    return row.value["ids"] if row else []


def set_own_tax_ids(db: Session, text: str) -> None:
    ids = [taxid.digits(x) for x in re.split(r"[,;\n]", text) if x.strip()]
    if bad := [x for x in ids if not taxid.valid(x)]:
        raise KnownError(f"{bad[0] or 'This'} is not a valid 13-digit tax ID.")
    if v := db.scalar(select(Vendor).where(Vendor.tax_id.in_(ids))):
        raise KnownError(f"{v.tax_id} belongs to the vendor {v.name}.")
    db.merge(Setting(key=OWN, value={"ids": list(dict.fromkeys(ids))}))
    db.commit()


# ── recognising ────────────────────────────────────────────────────────

def _by_tax_id(db: Session, tax_id: str | None) -> Vendor | None:
    return db.scalar(select(Vendor).where(Vendor.tax_id == tax_id)) if taxid.valid(tax_id) else None


def find_vendor(db: Session, r: Receipt) -> Vendor | None:
    """The vendor for sure: by tax ID, or without a usable one by exactly a name used before."""
    if v := _by_tax_id(db, r.tax_id):
        return v
    n = norm(r.vendor)
    if taxid.valid(r.tax_id) or not n:
        return None
    hits = [v for v in db.scalars(select(Vendor)) if n == norm(v.name) or n in v.names]
    return hits[0] if len(hits) == 1 else None


def suggest_vendor(db: Session, r: Receipt) -> Vendor | None:
    """A vendor it may be: the tax ID has one digit wrong, or the name is similar. The user decides."""
    if r.vendor_id:
        return None
    vendors = list(db.scalars(select(Vendor)))
    good = taxid.valid(r.tax_id)
    if r.tax_id:  # also a valid one: the check digit does not notice a misread third digit
        for v in vendors:
            if v.tax_id and taxid.one_digit_off(v.tax_id, r.tax_id):
                return v
    n = norm(r.vendor)
    if len(n) < 3:
        return None
    best, score = None, ALIKE_VENDOR
    for v in vendors:
        if good and v.tax_id:
            continue  # two different valid tax IDs: another company
        s = max(1.0 if min(len(n), len(x)) >= 4 and (n in x or x in n) else alike(n, x) for x in [norm(v.name), *v.names])
        if s >= score:
            best, score = v, s
    return best


@dataclass
class Match:
    item: KnownItem
    exact: bool


def match_item(items: list[KnownItem], code: str | None, name: str | None) -> Match | None:
    """1. the same code  2. exactly a name used before  3. a similar name (not exact)."""
    c, n = norm_code(code), norm(name)
    if c and (hit := next((i for i in items if i.code == c), None)):
        return Match(hit, True)
    if not n:
        return None
    # two products with different codes are different, however similar their names
    named = [i for i in items if not (c and i.code)]
    if len(hits := [i for i in named if n in i.names]) == 1:
        return Match(hits[0], True)
    score, hit = max(((max((alike(n, x) for x in i.names), default=0.0), i) for i in items),
                     key=lambda t: t[0], default=(0.0, None))
    return Match(hit, False) if hit and score >= ALIKE_ITEM else None


def apply_items(r: Receipt, vendor: Vendor) -> bool:
    """Fill in categories (and confirmed names) the app knows. What the user chose stays. True = changed."""
    changed = False
    usable = [i for i in vendor.items if i.category.active]
    for x in r.lines:
        if x.source not in (AI, SIMILAR):
            continue
        m = match_item(usable, x.code, x.description_read or x.description)
        if m is None:
            continue
        x.category_id, x.source, changed = m.item.category_id, KNOWN if m.exact else SIMILAR, True
        if m.exact:
            x.description = m.item.name
    return changed


def use_vendor(r: Receipt, v: Vendor) -> bool:
    r.vendor_id, r.vendor = v.id, v.name
    return apply_items(r, v)


def recognise(db: Session, r: Receipt) -> bool:
    v = find_vendor(db, r)
    if v is None:
        r.vendor_id = None
        return False
    use_vendor(r, v)
    return True


def accept_vendor(db: Session, r: Receipt, v: Vendor) -> None:
    """The user says it is this one."""
    if v.tax_id and (not taxid.valid(r.tax_id) or taxid.one_digit_off(v.tax_id, r.tax_id)):
        r.tax_id = v.tax_id
    use_vendor(r, v)


def examples(db: Session, category_ids: list[str]) -> list[tuple[str, int]]:
    place = {c: i for i, c in enumerate(category_ids)}
    q = select(KnownItem).where(KnownItem.category_id.in_(category_ids)).order_by(KnownItem.updated_at.desc())
    seen = {}
    for i in db.scalars(q.limit(EXAMPLES)):
        seen.setdefault(" ".join(i.name.split())[:80], place[i.category_id])
    return list(seen.items())


# ── learning ───────────────────────────────────────────────────────────

def learn(db: Session, r: Receipt) -> int:
    """Remember the vendor and items of a receipt the user has just confirmed. Returns how many items are new."""
    tax = r.tax_id if taxid.valid(r.tax_id) and r.tax_id not in own_tax_ids(db) else None
    v = _by_tax_id(db, tax)
    if v is None and r.vendor_id and (known := db.get(Vendor, r.vendor_id)) and (not tax or not known.tax_id):
        v = known
    if v is None:
        n = norm(r.vendor)
        v = next((x for x in db.scalars(select(Vendor)) if norm(x.name) == n and (not tax or not x.tax_id)), None)
    if v is None:
        v = Vendor(name=r.vendor, names=[])
        db.add(v)
    v.name, v.tax_id, v.updated_at = r.vendor, v.tax_id or tax, utcnow()
    v.names = _with(v.names, r.vendor_read, r.vendor)
    db.flush()
    r.vendor_id = v.id

    new = 0
    for x in r.lines:
        if not x.category_id or not norm(x.description):
            continue
        m = match_item(v.items, x.code, x.description_read or x.description)
        item = m.item if m and m.exact else None
        if item is None:
            item = KnownItem(names=[], code=norm_code(x.code))
            v.items.append(item)
            new += 1
        item.code = item.code or norm_code(x.code)
        item.name, item.category_id, item.updated_at = x.description, x.category_id, utcnow()
        item.names = _with(item.names, x.description_read, x.description)
        db.flush()
    return new


# ── editing by hand ────────────────────────────────────────────────────

def all_vendors(db: Session) -> list[Vendor]:
    return sorted(db.scalars(select(Vendor)), key=lambda v: v.name.casefold())


def save_vendor(db: Session, v: Vendor, name: str, tax_id: str) -> None:
    name, tax = " ".join(name.split())[:200], taxid.digits(tax_id)
    if not norm(name):
        raise KnownError("Please enter a name.")
    if tax and not taxid.valid(tax):
        raise KnownError("This is not a valid tax ID: 13 digits, of which the last one is a check digit.")
    if tax in own_tax_ids(db):
        raise KnownError("This is your own tax ID.")
    if tax and (o := _by_tax_id(db, tax)) and o is not v:
        raise KnownError(f"This tax ID belongs to {o.name}.")
    v.name, v.tax_id, v.names = name, tax or None, _with(v.names, name)
    db.commit()


def save_item(db: Session, i: KnownItem, name: str, category_id: str) -> None:
    name = " ".join(name.split())[:500]
    if not norm(name):
        raise KnownError("Please enter a name.")
    if db.get(Category, category_id) is None:
        raise KnownError("Please choose a category.")
    i.name, i.category_id, i.names, i.updated_at = name, category_id, _with(i.names, name), utcnow()
    db.commit()
