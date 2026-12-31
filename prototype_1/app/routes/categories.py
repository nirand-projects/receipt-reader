from typing import Annotated

from fastapi import APIRouter, Form, Request

from app.models import Category
from app.services import categories as svc
from app.web import DB, NotFound, flash, redirect, render

router = APIRouter(prefix="/categories")
Text = Annotated[str, Form()]


def _get(db, category_id: str) -> Category:
    cat = db.get(Category, category_id)
    if cat is None:
        raise NotFound
    return cat


@router.get("")
def page(request: Request, db: DB):
    cats = svc.all_(db)
    return render(request, "categories.html", tab="categories",
                  active=[c for c in cats if c.active], off=[c for c in cats if not c.active])


def _save(request, db, cat, name, hint):
    try:
        cat = svc.save(db, cat, name, hint)
        flash(request, f"Saved “{cat.name}”.")
    except svc.CategoryError as e:
        flash(request, str(e), "error")
    return redirect("/categories")


@router.post("")
def add(request: Request, db: DB, name: Text = "", hint: Text = ""):
    return _save(request, db, None, name, hint)


@router.post("/{category_id}")
def edit(request: Request, db: DB, category_id: str, name: Text = "", hint: Text = ""):
    return _save(request, db, _get(db, category_id), name, hint)


@router.post("/{category_id}/move")
def move(db: DB, category_id: str, step: Annotated[int, Form()]):
    svc.move(db, _get(db, category_id), 1 if step > 0 else -1)
    return redirect("/categories")


@router.post("/{category_id}/active")
def active(db: DB, category_id: str, on: Annotated[bool, Form()]):
    _get(db, category_id).active = on
    db.commit()
    return redirect("/categories")
