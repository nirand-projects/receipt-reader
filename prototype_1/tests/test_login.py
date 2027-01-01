"""Signing in: nothing opens without it."""

import io
import os
import re

import pytest
import uvicorn
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app import account as cli_module
from app.models import Account, Category, Login
from app.models.base import utcnow
from app.routes.login import safe_next
from app.services import login
from tests.conftest import PASSWORD, sign_in

PC, PHONE = "http://127.0.0.1:8010", "https://pc.tail1234.ts.net"
HTML = {"accept": "text/html"}


@pytest.fixture
def visitor(app):
    """A browser on the phone, not signed in. The account exists."""
    with TestClient(app, base_url=PHONE, follow_redirects=False, headers=HTML) as c, app.state.Session() as db:
        login.account(db) or login.create(db, "Owner", PASSWORD, PASSWORD)
        yield c


def enter(c, password=PASSWORD, username="Owner", **kw):
    return c.post("/login", data={"username": username, "password": password}, **kw)


def rows(app, model):
    with app.state.Session() as db:
        return db.query(model).all()


def test_every_route_is_closed(app, visitor):
    paths = {(m, re.sub(r"\{.+?\}", "x", r.path)) for r in _routes(app) for m in r.methods}
    assert len(paths) > 30
    for method, path in paths:
        if path == "/login":
            continue
        r = visitor.request(method, path)
        assert (r.status_code, r.headers["location"].split("?")[0]) == (303, "/login"), (method, path)
        assert visitor.request(method, path, headers={"accept": "*/*"}).status_code == 401
    assert len(rows(app, Category)) == 4


def _routes(app):
    from app.routes import categories, known, receipts, settings
    from app.routes import login as login_routes
    return [r for m in (receipts, categories, known, settings, login_routes) for r in m.router.routes]


@pytest.mark.parametrize("path", ["/static/../", "/static/..%2f", "//static/", "/login/", "/LOGIN", "/loginx", "/login/../known"])
def test_odd_addresses(visitor, path):
    r = visitor.get(httpx_raw(path))
    assert r.status_code in (303, 307, 404) and "Search vendor" not in r.text and "Known" not in r.text


def httpx_raw(path):
    import httpx
    return httpx.URL(PHONE).copy_with(raw_path=path.encode())


def test_host_header_cannot_change_the_path(visitor):
    """request.url is put together from the Host header; the check must not depend on it."""
    for host in ("127.0.0.1/static/?x=", "127.0.0.1/login?x="):
        assert visitor.get("/known", headers={"host": host}).status_code in (303, 403)


def test_sign_in_and_out(app, visitor):
    assert visitor.get("/known?q=a b").headers["location"] == "/login?next=/known%3Fq%3Da%2520b"
    assert 'value="/known?q=a%20b"' in visitor.get("/login?next=/known%3Fq%3Da%2520b").text
    r = visitor.post("/login", data={"username": " owner ", "password": PASSWORD, "next": "/known"})
    assert r.headers["location"] == "/known"
    cookie = r.headers["set-cookie"].lower()
    assert all(x in cookie for x in ("httponly", "secure", "samesite=lax", "max-age=2592000"))
    assert visitor.get("/known").status_code == 200 and visitor.get("/login").status_code == 303
    token = visitor.cookies[login.COOKIE]
    assert token not in rows(app, Login)[0].token_hash
    visitor.post("/logout")
    visitor.cookies.set(login.COOKIE, token)  # a copy of the cookie is worthless too
    assert visitor.get("/known").status_code == 303 and rows(app, Login) == []


def test_sign_in_expires(app, visitor):
    enter(visitor)
    with app.state.Session() as db:
        db.query(Login).update({"expires_at": utcnow()})
        db.commit()
    assert visitor.get("/").status_code == 303


@pytest.mark.parametrize("name,password", [("Owner", "wrong"), ("other", PASSWORD), ("", ""), ("Owner", "x" * 5000)])
def test_wrong(app, visitor, name, password):
    r = enter(visitor, password, name)
    assert r.status_code == 401 and "Wrong username or password" in r.text and rows(app, Login) == []


@pytest.mark.parametrize("url,ok", [("/a?b=c%20d", True), ("//evil.example", False), ("/\\evil.example", False), ("https://evil.example", False),
                                    ("/\t/evil.example", False), ("", False), ("/x\n", False)])
def test_only_own_pages_after_signing_in(url, ok):
    assert safe_next(url) == (url if ok else "/")


def test_nginx_on_another_server(app, visitor, monkeypatch):
    """As uvicorn runs it with FORWARDED_ALLOW_IPS: only nginx is believed about the visitor's address."""
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "10.66.66.1")
    config = uvicorn.Config(app, host="10.66.66.32", log_config=None)
    config.load()

    def guess(peer, ip, password="wrong"):
        c = TestClient(config.loaded_app, base_url=PHONE, follow_redirects=False, client=(peer, 5))
        return enter(c, password, headers={"x-forwarded-for": ip})
    for _ in range(5):
        guess("10.66.66.1", "1.1.1.1")
    assert "Too many" in guess("10.66.66.1", "1.1.1.1", PASSWORD).text
    assert guess("10.66.66.1", "2.2.2.2", PASSWORD).status_code == 303  # others are not locked out
    for i in range(5):
        guess("10.66.66.9", f"3.3.3.{i}")
    assert "Too many" in guess("10.66.66.9", "4.4.4.4", PASSWORD).text  # another machine in the VPN cannot pretend


def test_guessing_is_limited(app, visitor):
    now = [0.0]
    app.state.attempts.clock = lambda: now[0]

    server = ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1")  # as uvicorn runs it

    def guess(ip, password="wrong", **headers):
        """Through nginx, which connects from this computer."""
        return enter(TestClient(server, base_url=PHONE, follow_redirects=False, client=("127.0.0.1", 5)), password,
                     headers={"x-forwarded-for": ip} | headers)
    for _ in range(5):
        assert "Wrong username" in guess("1.1.1.1").text
    assert "Too many" in guess("1.1.1.1", PASSWORD).text
    # headers a visitor can send do not make a new address
    assert "Too many" in guess("1.1.1.1", PASSWORD, **{"cf-connecting-ip": "9.9.9.9", "x-real-ip": "9.9.9.9"}).text
    assert "Too many" in guess("9.9.9.9, 1.1.1.1", PASSWORD).text
    assert guess("2.2.2.2", PASSWORD).status_code == 303
    for i in range(45):
        guess(f"3.3.3.{i}")
    assert "Too many" in guess("4.4.4.4", PASSWORD).text  # many computers together
    with TestClient(app, base_url=PC, follow_redirects=False) as pc:
        assert enter(pc).status_code == 303  # but never the owner at the PC
    now[0] = 15 * 60
    assert guess("1.1.1.1", PASSWORD).status_code == 303


def test_htmx_reloads_the_page(visitor):
    r = visitor.get("/known", headers={"hx-request": "true", "accept": "*/*"})
    assert r.status_code == 401 and r.headers["hx-refresh"] == "true"


# ── creating the account: on the command line only ─────────────────────

@pytest.fixture
def cli(app, monkeypatch, capsys):
    """cli(arguments, typed or piped password ...) -> (exit code, what was printed)"""
    monkeypatch.setenv("APP_DATA_DIR", str(app.state.settings.data_dir))

    def run(args, *typed, stdin=""):
        left = list(typed)
        monkeypatch.setattr(cli_module, "getpass", lambda _: left.pop(0))
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        code = cli_module.main(args.split())
        out = capsys.readouterr()
        return code, out.out + out.err
    return run


@pytest.mark.parametrize("base", [PC, PHONE])
def test_no_account_yet(app, base):
    with TestClient(app, base_url=base, headers=HTML) as c:
        assert "app.account create" in c.get("/").text
        c.post("/setup", data={"username": "x", "password": PASSWORD, "again": PASSWORD})
        assert "Wrong username" in enter(c).text and rows(app, Account) == []


def test_create(app, cli):
    assert "no account yet" in cli("show")[1] and cli("password")[0] == 1
    code, out = cli("create --username Me", PASSWORD, PASSWORD)
    assert code == 0 and "Me is ready" in out and PASSWORD not in out + rows(app, Account)[0].password_hash
    assert cli("show") == (0, f"Data folder: {app.state.settings.data_dir}\nUsername: Me\n")
    code, out = cli("create --username Second", PASSWORD, PASSWORD)
    assert code == 1 and "already an account: Me" in out and len(rows(app, Account)) == 1
    with TestClient(app, base_url=PHONE, follow_redirects=False) as c:
        assert enter(c, username="me").status_code == 303


def test_create_from_a_script(app, cli):
    assert cli("create --username Me --password-stdin", stdin=PASSWORD + "\n")[0] == 0
    with TestClient(app, base_url=PHONE, follow_redirects=False) as c:
        assert enter(c, username="me").status_code == 303


@pytest.mark.parametrize("name,typed,msg", [("Me", (PASSWORD, "other"), "not the same"), ("Me", ("short", "short"), "10 to 200"),
                                            ("long-enough", ("Long-Enough",) * 2, "must differ"), ("x" * 101, (PASSWORD,) * 2, "at most 100")])
def test_create_refused(app, cli, name, typed, msg):
    code, out = cli(f"create --username {name}", *typed)
    assert code == 1 and msg in out and rows(app, Account) == []


def test_as_the_wrong_linux_user(app, cli, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 12345, raising=False)
    code, out = cli("create --username Me", PASSWORD, PASSWORD)
    assert code == 1 and "another user" in out and rows(app, Account) == []


# ── changing the password ──────────────────────────────────────────────

def test_change_password(app, client, visitor):
    enter(visitor)
    data = {"current": "nope", "password": "another horse", "again": "another horse"}
    assert "current password is wrong" in client.post("/settings/password", data=data).text
    assert "not the same" in client.post("/settings/password", data=data | {"current": PASSWORD, "again": "x"}).text
    assert visitor.get("/").status_code == 200
    assert "password is changed" in client.post("/settings/password", data=data | {"current": PASSWORD}).text
    assert client.get("/known").status_code == 200 and visitor.get("/").status_code == 303
    assert enter(visitor).status_code == 401 and enter(visitor, "another horse").status_code == 303


def test_forgotten_password(app, client, cli):
    assert cli("password", "forgotten one", "forgotten one")[0] == 0 and rows(app, Login) == []
    sign_in(app, client)
    assert cli("password", "short", "short")[0] == 1 and len(rows(app, Login)) == 1


def test_real_hashing(monkeypatch):
    monkeypatch.setattr(login, "SCRYPT", {"n": 2**14, "r": 8, "p": 5})
    h = login.hash_password("กาแฟเย็นๆ")
    assert login.verify("กาแฟเย็นๆ", h) and not login.verify("กาแฟ", h) and login.hash_password("กาแฟเย็นๆ") != h
