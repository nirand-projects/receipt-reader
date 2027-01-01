from fastapi import APIRouter, Request

from app.services import login, sheets
from app.services import settings as svc
from app.services.google import GoogleError
from app.web import DB, flash, on_pc, redirect, render

router = APIRouter()


@router.get("/settings")
def page(request: Request, db: DB):
    return render(request, "settings.html", tab="settings", google=request.app.state.google, on_pc=on_pc(request),
                  port=request.app.state.settings.port, host=request.app.state.settings.host,
                  spreadsheet=svc.get(db, svc.SPREADSHEET),
                  job=svc.last_test(db), columns=sheets.COLUMNS, sheet_tab=sheets.TAB,
                  account=login.account(db), least=login.MIN_PASSWORD)


@router.post("/google/connect")
def connect(request: Request):
    if not on_pc(request):
        flash(request, "Google can only be connected on the PC itself.", "error")
        return redirect("/settings")
    try:
        return redirect(request.app.state.google.start_url())
    except GoogleError as e:
        flash(request, str(e), "error")
        return redirect("/settings")


@router.get("/google/callback")
def callback(request: Request, db: DB, state: str = "", code: str = "", error: str = "", picked_file_ids: str = ""):
    g = request.app.state.google
    try:
        if error or not code:
            raise GoogleError("Google sign-in was cancelled." if error in ("", "access_denied")
                              else f"Google sign-in failed: {error}")
        g.finish(state, code)
        picked = picked_file_ids.split(",")[0].strip()
        if picked:
            svc.put(db, svc.SPREADSHEET, {"id": picked, "title": sheets.title(g, picked)})
            flash(request, "Connected to Google.")
        elif svc.get(db, svc.SPREADSHEET):
            flash(request, "Connected to Google. The spreadsheet is unchanged.")
        else:
            flash(request, "Signed in, but no spreadsheet was chosen. Please connect again and pick it.", "error")
    except GoogleError as e:
        flash(request, str(e), "error")
    return redirect("/settings")


@router.post("/google/disconnect")
def disconnect(request: Request):
    request.app.state.google.disconnect()
    flash(request, "Disconnected. Your spreadsheet was not changed.")
    return redirect("/settings")


@router.post("/settings/sheet-test")
def sheet_test(request: Request, db: DB):
    job = request.app.state.jobs.enqueue(db, svc.SHEET_TEST)
    return render(request, "_sheet_test.html", job=job)


@router.get("/settings/sheet-test")
def sheet_test_status(request: Request, db: DB):
    return render(request, "_sheet_test.html", job=svc.last_test(db))
