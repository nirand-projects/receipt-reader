"""App factory. Run from prototype_1/:  uv run python -m app.main

One process, with the job threads in it. It listens on 127.0.0.1 only; the phone gets
in through nginx or a tunnel (README.md). `guard` stands before every page: it refuses unknown host
names (DNS rebinding) and posts sent by other websites, and lets in only signed-in browsers.
"""

from contextlib import asynccontextmanager
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.config import BASE_DIR, Settings
from app.db import make_engine, make_sessionmaker, upgrade_to_head
from app.jobs import JobRunner
from app.routes import categories, known, receipts
from app.routes import login as login_routes
from app.routes import settings as settings_routes
from app.services import login
from app.services.ai import Ai
from app.services.google import Google
from app.web import NotFound, redirect, render

HOST = "127.0.0.1"  # never 0.0.0.0: nginx or a tunnel stands in front, with HTTPS
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
OPEN = ("/login",)  # besides /static/; everything else needs a signed-in browser


def refusal(request: Request, allowed_hosts: tuple[str, ...]) -> str | None:
    """Why this request must not be served, or None."""
    host = request.headers.get("host", "").lower()
    name = urlsplit("//" + host).hostname or ""
    if not (name in LOCAL_HOSTS or name.endswith(".ts.net") or name in allowed_hosts):
        return f"Unknown host name: {name}. Add it to APP_ALLOWED_HOSTS in .env and restart the app."
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin is not None and urlsplit(origin.lower()).netloc != host:
            return "This request came from another website."
        if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            return "This request came from another website."
    return None


def sign_in_first(request: Request) -> Response:
    """The answer to a browser that is not signed in."""
    if request.headers.get("hx-request"):
        return Response(status_code=401, headers={"HX-Refresh": "true"})  # loads the page again, so the case below
    if "text/html" not in request.headers.get("accept", ""):  # an upload, a photo
        return JSONResponse({"error": "You are signed out. Reload the page and sign in."}, status_code=401)
    query = request.scope["query_string"].decode("latin-1")
    here = quote(request.scope["path"]) + (f"?{query}" if query else "") if request.method == "GET" else "/"
    return redirect("/login" if here == "/" else f"/login?next={quote(here, safe='/')}")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = (settings or Settings.from_env()).prepare()
    upgrade_to_head(settings.db_url)
    engine = make_engine(settings.db_url)
    google = Google(settings)
    jobs = JobRunner(make_sessionmaker(engine), settings)
    jobs.google, jobs.ai = google, Ai(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if settings.start_worker:
            jobs.start()
        yield
        if settings.start_worker:
            jobs.stop()
        google.http.close()
        jobs.ai.http.close()
        engine.dispose()

    app = FastAPI(title="Receipt reader", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings, app.state.google, app.state.jobs = settings, google, jobs
    app.state.Session = jobs.Session
    app.state.attempts = login.Attempts()

    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="receipt_session",
                       same_site="lax", max_age=None)

    def signed_in(request: Request) -> bool:
        with jobs.Session() as db:
            return login.who(db, request.cookies.get(login.COOKIE)) is not None

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.scope["path"]  # what is routed by; request.url also depends on the Host header
        if why := refusal(request, settings.allowed_hosts):
            response = PlainTextResponse(why, status_code=403)
        elif path in OPEN or path.startswith("/static/") or await run_in_threadpool(signed_in, request):
            response = await call_next(request)
        else:
            response = sign_in_first(request)
        response.headers.setdefault(
            "Cache-Control", "no-cache" if path.startswith("/static/") else "no-store")
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.exception_handler(NotFound)
    async def _not_found(request: Request, _exc: NotFound):
        return render(request, "error.html", status_code=404, message="This page does not exist.")

    app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")
    for r in (login_routes.router, receipts.router, categories.router, known.router, settings_routes.router):
        app.include_router(r)
    return app


if __name__ == "__main__":
    import uvicorn

    s = Settings.from_env()
    uvicorn.run(create_app(s), host=HOST, port=s.port, workers=1)
