import json
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.background import BackgroundTask

from app.models import Page, Receipt
from app.models.receipt import CONFIRMED, ONLINE, PROCESSING, PROOF, READING, RECEIPT
from app.pipeline import photo
from app.services import categories, compiled, known, overview, reading, review, sending
from app.services import receipts as svc
from app.services import settings as app_settings
from app.web import DB, NotFound, flash, redirect, render

router = APIRouter()
Files = Annotated[list[UploadFile], File()]


def _receipt(db, receipt_id: str) -> Receipt:
    if (r := db.get(Receipt, receipt_id)) is None:
        raise NotFound
    return r


def _page(db, page_id: str) -> Page:
    if (p := db.get(Page, page_id)) is None:
        raise NotFound
    return p


def _period(period: str = "1", start: Annotated[str, Query(alias="from")] = "", end: Annotated[str, Query(alias="to")] = ""):
    return overview.Period.read(period, start, end)


Period = Annotated[overview.Period, Depends(_period)]


@router.get("/")
def home(request: Request, db: DB, period: Period, vendor: str = "", q: str = "", status: str = "", sort: str = ""):
    o = overview.load(db, period, vendor)
    found, outside = (overview.narrow(x, q, status, sort) for x in (o.chosen, o.outside))
    sheet = app_settings.get(db, app_settings.SPREADSHEET)
    states = {r.id: (sending.state(r, sending.SHEET, sheet), sending.state(r, sending.DRIVE))
              for r in found + outside if r.status == CONFIRMED}
    if status == "unsent":
        found, outside = ([r for r in x if states[r.id] != ("sent", "sent")] for x in (found, outside))
    same = {"period": period.choice} | ({"from": period.start, "to": period.end} if period.choice == "custom" else {})
    busy = any(r.status == READING or any(p.status == PROCESSING for p in r.all_pages) for r in found)
    everything = urlencode({"period": "all"} | {k: v for k, v in (("vendor", vendor), ("q", q), ("status", status), ("sort", sort)) if v})
    return render(request, "home.html", tab="receipts", o=o, busy=busy, outside=outside, everything=everything, receipts=found, q=q, status=status, sort=sort,
                  periods=overview.PERIODS, statuses=overview.STATUSES, sorts=overview.SORTS, month_text=overview.month_text,
                  export=urlencode(same | {"vendor": vendor}), states=states if request.app.state.google.connected else {})


@router.get("/export.{kind}")
def export(request: Request, db: DB, kind: str, period: Period, vendor: str = ""):
    if kind not in ("csv", "pdf"):
        raise NotFound
    o = overview.load(db, period, vendor)
    try:
        if not o.confirmed:
            raise svc.ReceiptError("There are no confirmed receipts to export.")
        name = overview.file_name(o, "." + kind)
        if kind == "pdf":
            path = overview.to_pdf(request.app.state.settings, o)
            return FileResponse(path, media_type="application/pdf", filename=name, headers={"Cache-Control": "private, no-store"},
                                background=BackgroundTask(path.unlink, missing_ok=True))
        return Response(overview.to_csv(o), media_type="text/csv; charset=utf-8", headers={
            "Cache-Control": "private, no-store", "Content-Disposition": f"attachment; filename*=utf-8''{quote(name)}"})
    except svc.ReceiptError as e:
        flash(request, str(e), "error")
        return redirect("/?" + request.url.query)


# Uploads are sent by static/upload.js, which shows the progress; hence JSON replies.
def _upload(request: Request, db, files, receipt=None, kind=RECEIPT, read_as=None):
    st = request.app.state
    try:
        r = svc.add_pages(db, st.settings, st.jobs, files, receipt, kind, read_as)
    except svc.ReceiptError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"url": f"/receipts/{r.id}"}, status_code=201)


@router.post("/receipts")
def create(request: Request, db: DB, files: Files):
    return _upload(request, db, files)


@router.post("/orders")
def create_order(request: Request, db: DB, files: Files):
    """Screenshots of one online order."""
    return _upload(request, db, files, read_as=ONLINE)


@router.post("/by-hand")
def enter(db: DB):
    """An expense without any document."""
    return redirect(f"/receipts/{reading.enter(db).id}")


@router.post("/slips")
def create_slips(request: Request, db: DB, files: Files):
    """Expenses with only a payment slip, one per file."""
    st = request.app.state
    try:
        made = svc.add_slips(db, st.settings, st.jobs, files)
    except svc.ReceiptError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"url": f"/receipts/{made[0].id}" if len(made) == 1 else "/?period=all&status=open"}, status_code=201)


@router.post("/receipts/{receipt_id}/pages")
def add_pages(request: Request, db: DB, receipt_id: str, files: Files):
    return _upload(request, db, files, _receipt(db, receipt_id))


@router.post("/receipts/{receipt_id}/proofs")
def add_proofs(request: Request, db: DB, receipt_id: str, files: Files):
    return _upload(request, db, files, _receipt(db, receipt_id), PROOF)


@router.get("/receipts/{receipt_id}/proofs")
def proofs(request: Request, db: DB, receipt_id: str):
    """While a proof is being prepared: the whole page is loaded again once it is ready."""
    r = _receipt(db, receipt_id)
    if not any(p.status == PROCESSING for p in r.proofs):
        return Response(headers={"HX-Refresh": "true"})
    return render(request, "_proofs.html", r=r, twins=svc.twins(db, r))


@router.get("/receipts/{receipt_id}/receipt.pdf")
def receipt_pdf(request: Request, db: DB, receipt_id: str):
    r = _receipt(db, receipt_id)
    try:
        path = compiled.make(request.app.state.settings, r)
    except svc.ReceiptError as e:
        flash(request, str(e), "error")
        return redirect(f"/receipts/{r.id}")
    # private: Cloudflare would otherwise keep a copy of anything called .pdf
    return FileResponse(path, media_type="application/pdf", filename=compiled.file_name(r),
                        content_disposition_type="inline", headers={"Cache-Control": "private, no-cache"})


def _sheet_context(db, r: Receipt) -> dict:
    chosen = app_settings.get(db, app_settings.SPREADSHEET)
    return {"spreadsheet": chosen, "sheet": sending.state(r, sending.SHEET, chosen), "sent": sending.export(r, sending.SHEET)}


def _drive_context(request: Request, r: Receipt) -> dict:
    return {"drive": sending.state(r, sending.DRIVE), "in_drive": sending.export(r, sending.DRIVE),
            "drive_link": sending.pdf_link(r), "no_pdf": compiled.blocked(r), "connected": request.app.state.google.connected}


@router.post("/receipts/{receipt_id}/send/{target}")
def send(request: Request, db: DB, receipt_id: str, target: str):
    if target not in sending.JOBS:
        raise NotFound
    st = request.app.state
    return _act(request, _receipt(db, receipt_id), lambda r: sending.start(db, st.google, st.jobs, r, target), f"#{target}")


@router.get("/receipts/{receipt_id}/drive")
def drive_state(request: Request, db: DB, receipt_id: str):
    """While sending. Then the whole page is loaded again, because the sheet may get the link now."""
    r = _receipt(db, receipt_id)
    if r.status != CONFIRMED or sending.state(r, sending.DRIVE) != "sending":
        return Response(headers={"HX-Refresh": "true"})
    return render(request, "_drive.html", r=r, **_drive_context(request, r))


@router.get("/receipts/{receipt_id}/sheet")
def sheet_state(request: Request, db: DB, receipt_id: str):
    r = _receipt(db, receipt_id)
    if r.status != CONFIRMED:
        return Response(headers={"HX-Refresh": "true"})
    return render(request, "_sheet.html", r=r, **_sheet_context(db, r))


def _pages_context(db, r: Receipt) -> dict:
    return {"r": r, "twins": svc.twins(db, r), "busy": any(p.status == PROCESSING for p in r.pages)}


@router.get("/receipts/{receipt_id}")
def show(request: Request, db: DB, receipt_id: str):
    r = _receipt(db, receipt_id)
    return render(request, "receipt.html", tab="receipts", check=review.check(db, r), cost=reading.cost(db, r),
                  categories=categories.all_(db), vendors=known.all_vendors(db), maybe=known.suggest_vendor(db, r),
                  pdf_key=compiled.key(r), pdf_name=compiled.file_name(r),
                  outdated=r.read_pages is not None and r.read_pages != reading.pages_key(r), **_sheet_context(db, r),
                  **_drive_context(request, r), **_pages_context(db, r))


@router.post("/receipts/{receipt_id}/read")
def read(request: Request, db: DB, receipt_id: str):
    r = _receipt(db, receipt_id)
    try:
        reading.start(db, request.app.state.settings, request.app.state.jobs, r)
    except svc.ReceiptError as e:
        flash(request, str(e), "error")
    return redirect(f"/receipts/{r.id}")


@router.post("/receipts/{receipt_id}/read-as/{what}")
def read_as(request: Request, db: DB, receipt_id: str, what: str):
    st = request.app.state
    return _act(request, _receipt(db, receipt_id), lambda r: reading.switch(db, st.settings, st.jobs, r, what))


@router.post("/receipts/{receipt_id}/by-hand")
def by_hand(request: Request, db: DB, receipt_id: str):
    return _act(request, _receipt(db, receipt_id), lambda r: reading.by_hand(db, r))


# ── review: one form with all fields. Every change is saved by /edit; the other buttons save it as well. ──

def _act(request: Request, r: Receipt, fn, anchor: str = ""):
    try:
        fn(r)
    except svc.ReceiptError as e:
        flash(request, str(e), "error")
    return redirect(f"/receipts/{r.id}{anchor}")


def _save(request: Request, db, r: Receipt, form) -> None:
    for e in review.save(db, r, form)[0]:
        flash(request, e, "error")


@router.post("/receipts/{receipt_id}/edit")
async def edit(request: Request, db: DB, receipt_id: str):
    form = await request.form()
    return await run_in_threadpool(_edit, request, db, receipt_id, form)


def _edit(request: Request, db, receipt_id: str, form):
    r = _receipt(db, receipt_id)
    if not request.headers.get("hx-request"):
        return _act(request, r, lambda r: _save(request, db, r, form))
    try:
        errors, reload = review.save(db, r, form)
    except svc.ReceiptError:
        return Response(headers={"HX-Refresh": "true"})  # confirmed or being read again in another window
    if reload and not errors:
        return Response(headers={"HX-Refresh": "true"})
    return render(request, "_summary.html", r=r, check=review.check(db, r), errors=errors, oob=True)


@router.post("/receipts/{receipt_id}/do/{what}")
async def do(request: Request, db: DB, receipt_id: str, what: str):
    form = await request.form()
    return await run_in_threadpool(_do, request, db, receipt_id, what, form)


def _do(request: Request, db, receipt_id: str, what: str, form):
    r = _receipt(db, receipt_id)
    arg = str(form.get("arg", ""))
    anchor = {"add-line": "#last-line", "remove-line": "#items"}.get(what, "")

    def go(r: Receipt) -> None:
        errors, _ = review.save(db, r, form)
        if errors:
            raise svc.ReceiptError(" ".join(errors))
        if what == "add-line":
            review.add_line(db, r)
        elif what == "remove-line":
            review.remove_line(db, r, arg)
        elif what == "vendor":
            review.take_vendor(db, r, arg)
        elif what == "confirm":
            new = review.confirm(db, r, anyway=arg == "anyway")
            learnt = f" {new} new item{'' if new == 1 else 's'} remembered for {r.vendor}." if new else ""
            flash(request, f"{r.ref} is confirmed.{learnt}")
        else:
            raise NotFound

    return _act(request, r, go, anchor)


@router.post("/receipts/{receipt_id}/reopen")
def reopen(request: Request, db: DB, receipt_id: str):
    return _act(request, _receipt(db, receipt_id), lambda r: review.reopen(db, r))


@router.get("/receipts/{receipt_id}/reading")
def reading_status(request: Request, db: DB, receipt_id: str):
    """Polled while the AI reads; reloads the page when it is done."""
    if _receipt(db, receipt_id).status != READING:
        return Response(headers={"HX-Refresh": "true"})
    return render(request, "_reading.html", r=_receipt(db, receipt_id))


@router.get("/receipts/{receipt_id}/pages")
def pages(request: Request, db: DB, receipt_id: str):
    """The page list alone, polled while photos are being straightened."""
    r = _receipt(db, receipt_id)
    if r.status == READING:  # an online order, read as soon as it is ready
        return Response(headers={"HX-Refresh": "true"})
    return render(request, "_pages.html", **_pages_context(db, r))


@router.post("/receipts/{receipt_id}/delete")
def delete(request: Request, db: DB, receipt_id: str):
    r = _receipt(db, receipt_id)
    ref = r.ref
    svc.remove(db, request.app.state.settings, r)
    flash(request, f"{ref} was deleted from the app.")
    return redirect("/")


@router.get("/pages/{page_id}/{kind}.jpg")
def image(request: Request, db: DB, page_id: str, kind: str):
    if kind not in ("page", "photo"):
        raise NotFound
    path = svc.image_path(request.app.state.settings, _page(db, page_id), kind)
    if not path.exists():
        raise NotFound
    # The address carries ?v=<rev>, so a changed page has a new address. private: not kept by Cloudflare.
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"})


def _change(request: Request, page: Page, fn, *args):
    back = f"/receipts/{page.receipt_id}"
    try:
        fn(*args)
    except (svc.ReceiptError, photo.PhotoError) as e:
        flash(request, str(e), "error")
    return redirect(f"{back}#p-{page.id}")


@router.post("/pages/{page_id}/turn")
def turn(request: Request, db: DB, page_id: str):
    p = _page(db, page_id)
    return _change(request, p, svc.turn, db, request.app.state.settings, p)


@router.post("/pages/{page_id}/move")
def move(request: Request, db: DB, page_id: str, step: Annotated[int, Form()]):
    p = _page(db, page_id)
    return _change(request, p, svc.move, db, p, 1 if step > 0 else -1)


@router.post("/pages/{page_id}/delete")
def delete_page(request: Request, db: DB, page_id: str):
    p = _page(db, page_id)
    rid = p.receipt_id
    try:
        svc.remove_page(db, request.app.state.settings, p)
    except svc.ReceiptError as e:
        flash(request, str(e), "error")
    return redirect(f"/receipts/{rid}")


@router.get("/pages/{page_id}/corners")
def corners(request: Request, db: DB, page_id: str):
    p = _page(db, page_id)
    if p.auto_corners is None:
        raise NotFound
    return render(request, "corners.html", tab="receipts", p=p, corners=p.corners or p.auto_corners, full=photo.FULL,
                  outside=photo.OUTSIDE)


@router.post("/pages/{page_id}/corners")
def save_corners(request: Request, db: DB, page_id: str, corners: Annotated[str, Form()]):
    p = _page(db, page_id)
    try:
        value = json.loads(corners)
    except ValueError:
        value = "invalid"
    # exactly the detected corners = no fix by hand, but a warning about them has now been looked at
    if value == p.auto_corners and not p.problems:
        value = None
    return _change(request, p, svc.set_corners, db, request.app.state.settings, p, value)
