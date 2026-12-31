"""View helpers: templates, one-time messages, redirects, the DB dependency."""

import hashlib
from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import BASE_DIR

STATIC = BASE_DIR / "app" / "static"
templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")


class NotFound(Exception):
    pass


def get_db(request: Request):
    with request.app.state.Session() as db:
        yield db


DB = Annotated[Session, Depends(get_db)]


def on_pc(request: Request) -> bool:
    """Opened on the PC itself (or through an SSH tunnel): a local address, not passed on by nginx or a tunnel.

    Only for what works there alone, like connecting Google. It is no proof of who it is: an nginx without
    the headers of deploy/nginx.conf makes every visitor look like this.
    """
    h = request.headers
    return request.url.hostname in ("127.0.0.1", "localhost") and not any(
        x in h for x in ("cf-ray", "cf-connecting-ip", "x-forwarded-for", "forwarded"))


def flash(request: Request, message: str, kind: str = "ok") -> None:
    """kind: ok | error"""
    request.session["flash"] = [*request.session.get("flash", []), [kind, message[:500]]]


templates.env.globals["pop_flashes"] = lambda request: request.session.pop("flash", [])


def local(t: datetime) -> str:
    """Stored times are UTC; shown in the PC's time zone."""
    return t.replace(tzinfo=UTC).astimezone().strftime("%d %b %Y, %H:%M")


templates.env.filters["local"] = local
templates.env.filters["baht"] = lambda satang: "–" if satang is None else f"{satang / 100:,.2f}"
templates.env.filters["qty"] = lambda q: "" if q is None else f"{q:g}"


@lru_cache
def _fingerprint(path: str, _changed: int) -> str:
    return hashlib.sha256((STATIC / path).read_bytes()).hexdigest()[:10]


def static(path: str) -> str:
    """Address of a static file, with its content's fingerprint: a changed file is a new address.

    Needed because Cloudflare tells browsers to keep .css and .js files for hours, whatever the app says.
    """
    return f"/static/{path}?v={_fingerprint(path, (STATIC / path).stat().st_mtime_ns)}"


templates.env.globals["static"] = static


def render(request: Request, name: str, status_code: int = 200, **ctx):
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    """303 so the browser follows a POST with a GET."""
    return RedirectResponse(url, status_code=303)
