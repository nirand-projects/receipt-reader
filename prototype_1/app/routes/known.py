from typing import Annotated

from fastapi import APIRouter, Form, Request

from app.models import KnownItem, Vendor
from app.services import categories
from app.services import known as svc
from app.web import DB, NotFound, flash, redirect, render

router = APIRouter(prefix="/known")
Text = Annotated[str, Form()]


def _get(db, model, id_: str):
    if (x := db.get(model, id_)) is None:
        raise NotFound
    return x


def _try(request: Request, fn, *args, done: str = "Saved.", anchor: str = ""):
    try:
        fn(*args)
        flash(request, done)
    except svc.KnownError as e:
        flash(request, str(e), "error")
    return redirect(f"/known{anchor}")


@router.get("")
def page(request: Request, db: DB):
    return render(request, "known.html", tab="known", vendors=svc.all_vendors(db), own=svc.own_tax_ids(db),
                  categories=categories.all_(db))


@router.post("/own")
def own(request: Request, db: DB, ids: Text = ""):
    return _try(request, svc.set_own_tax_ids, db, ids)


@router.post("/vendors/{vendor_id}")
def vendor(request: Request, db: DB, vendor_id: str, name: Text = "", tax_id: Text = ""):
    return _try(request, svc.save_vendor, db, _get(db, Vendor, vendor_id), name, tax_id, anchor=f"#v-{vendor_id}")


@router.post("/vendors/{vendor_id}/delete")
def delete_vendor(request: Request, db: DB, vendor_id: str):
    db.delete(_get(db, Vendor, vendor_id))
    db.commit()
    flash(request, "Vendor removed from the known list. Your receipts are unchanged.")
    return redirect("/known")


@router.post("/items/{item_id}")
def item(request: Request, db: DB, item_id: str, name: Text = "", category: Text = ""):
    i = _get(db, KnownItem, item_id)
    return _try(request, svc.save_item, db, i, name, category, anchor=f"#v-{i.vendor_id}")


@router.post("/items/{item_id}/delete")
def delete_item(db: DB, item_id: str):
    i = _get(db, KnownItem, item_id)
    vid = i.vendor_id
    db.delete(i)
    db.commit()
    return redirect(f"/known#v-{vid}")
