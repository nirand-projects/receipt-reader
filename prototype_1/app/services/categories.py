from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Category


class CategoryError(ValueError):
    """Shown to the user."""


def all_(db: Session) -> list[Category]:
    return list(db.scalars(select(Category).order_by(Category.position, Category.name)))


def save(db: Session, cat: Category | None, name: str, hint: str) -> Category:
    """Create (cat=None) or change a category."""
    name, hint = " ".join(name.split()), hint.strip()
    if not name:
        raise CategoryError("Please enter a name.")
    if len(name) > 100 or len(hint) > 500:
        raise CategoryError("The name can have 100 characters and the hint 500.")
    twin = next((c for c in all_(db) if c.name.casefold() == name.casefold() and c is not cat), None)
    if twin:
        raise CategoryError(f"“{twin.name}” already exists" + ("." if twin.active else ", switched off."))
    if cat is None:
        last = db.scalar(select(func.max(Category.position)))
        cat = Category(position=0 if last is None else last + 1)
        db.add(cat)
    cat.name, cat.hint = name, hint
    db.commit()
    return cat


def move(db: Session, cat: Category, step: int) -> None:
    """One place up (-1) or down (+1) among the categories with the same on / off state."""
    cats = all_(db)
    group = [c for c in cats if c.active == cat.active]
    i = group.index(cat)
    j = i + step
    if 0 <= j < len(group):
        a, b = cats.index(group[i]), cats.index(group[j])
        cats[a], cats[b] = cats[b], cats[a]
    for n, c in enumerate(cats):
        c.position = n
    db.commit()
