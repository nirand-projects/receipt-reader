import re
from typing import Annotated

from fastapi import APIRouter, Form, Request

from app.services import login as svc
from app.web import DB, flash, on_pc, redirect, render

router = APIRouter()
Text = Annotated[str, Form()]


def safe_next(url: str) -> str:
    """Only a page of this app: never '//other.site', nor anything a browser would turn into that."""
    return url if re.fullmatch(r"/(?!/)[!-\[\]-~]*", url) else "/"


def _address(request: Request) -> str:
    """The visitor's, also behind nginx or a tunnel: uvicorn takes it from X-Forwarded-For, but only when the
    connection comes from this computer or from FORWARDED_ALLOW_IPS (nginx on another server). Other headers must not be used: a visitor can send them."""
    return request.client.host if request.client else ""


def _signed_in(request: Request, token: str, to: str):
    response = redirect(to)
    https = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto"))
    response.set_cookie(svc.COOKIE, token, max_age=svc.DAYS * 86400, httponly=True, samesite="lax", secure=https)
    return response


@router.get("/login")
def page(request: Request, db: DB, next: str = "/"):
    if svc.who(db, request.cookies.get(svc.COOKIE)):
        return redirect(safe_next(next))
    if not svc.account(db):
        return render(request, "login.html", no_account=True)
    return render(request, "login.html", next=safe_next(next))


@router.post("/login")
def sign_in(request: Request, db: DB, username: Text = "", password: Text = "", next: Text = "/"):
    try:
        token = svc.sign_in(db, request.app.state.attempts, username, password, _address(request), on_pc(request))
    except svc.LoginError as e:
        return render(request, "login.html", status_code=401, error=str(e), username=username, next=safe_next(next))
    return _signed_in(request, token, safe_next(next))


@router.post("/logout")
def sign_out(request: Request, db: DB):
    svc.end(db, request.cookies.get(svc.COOKIE))
    response = redirect("/login")
    response.delete_cookie(svc.COOKIE)
    return response


@router.post("/settings/password")
def change_password(request: Request, db: DB, current: Text = "", password: Text = "", again: Text = ""):
    a = svc.account(db)
    try:
        # goes through sign_in, so guessing the current password is limited here as well
        svc.end(db, svc.sign_in(db, request.app.state.attempts, a.username, current, _address(request), on_pc(request)))
        svc.set_password(db, a, password, again)
    except svc.LoginError as e:
        flash(request, "The current password is wrong." if "Wrong username" in str(e) else str(e), "error")
        return redirect("/settings#account")
    flash(request, "The password is changed. Other phones and browsers have to sign in again.")
    return _signed_in(request, svc.start(db, a), "/settings")
