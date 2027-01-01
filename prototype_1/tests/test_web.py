import re

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, host_names
from app.main import create_app
from app.models import Category
from tests.conftest import sign_in


def names(client):
    return re.findall(r"<b>(.+?)</b>", client.get("/categories").text)


def ids(app):
    with app.state.Session() as db:
        return {c.name: c.id for c in db.query(Category)}


def test_pages_open(client):
    for url in ("/", "/categories", "/settings"):
        assert client.get(url).status_code == 200


def test_starting_categories(client):
    assert names(client) == ["ครัว", "ขนม", "เครื่องปรุง", "น้ำตู้แช่"]


def test_category_add_edit_move_switch(client, app):
    assert "Saved" in client.post("/categories", data={"name": " Coffee ", "hint": "beans"}).text
    assert names(client)[-1] == "Coffee"
    cid = ids(app)["Coffee"]
    client.post(f"/categories/{cid}/move", data={"step": -1})
    assert names(client)[-2] == "Coffee"
    client.post(f"/categories/{cid}", data={"name": "กาแฟ", "hint": ""})
    assert "กาแฟ" in names(client)
    client.post(f"/categories/{cid}/active", data={"on": "false"})
    assert "กาแฟ" not in names(client)
    assert "Switched off" in client.get("/categories").text
    client.post(f"/categories/{cid}/active", data={"on": "true"})
    assert "กาแฟ" in names(client)


@pytest.mark.parametrize("name,msg", [("  ", "enter a name"), ("ครัว", "already exists")])
def test_category_refused(client, name, msg):
    assert msg in client.post("/categories", data={"name": name}).text
    assert len(names(client)) == 4


def test_unknown_category(client):
    assert client.post("/categories/nope", data={"name": "x"}).status_code == 404


def test_user_text_is_escaped(client):
    client.post("/categories", data={"name": "<script>x</script>"})
    assert "<script>x" not in client.get("/categories").text


def test_host_setting(monkeypatch):
    monkeypatch.delenv("APP_HOST", raising=False)
    assert Settings.from_env().host == "127.0.0.1"
    monkeypatch.setenv("APP_HOST", "10.66.66.32")
    assert Settings.from_env().host == "10.66.66.32"


@pytest.mark.parametrize("headers,status", [
    ({"host": "evil.example"}, 403),
    ({"host": "pc.tail1234.ts.net"}, 200),
    ({"host": "evilts.net"}, 403),
])
def test_host_names(client, headers, status):
    assert client.get("/", headers=headers).status_code == status


@pytest.mark.parametrize("headers,status", [
    ({"origin": "https://evil.example"}, 403),
    ({"origin": "null"}, 403),
    ({"sec-fetch-site": "cross-site"}, 403),
    ({"origin": "http://127.0.0.1:8010", "sec-fetch-site": "same-origin"}, 200),
    ({"host": "pc.tail1234.ts.net", "origin": "https://pc.tail1234.ts.net"}, 303),
])
def test_posts_from_other_sites(client, headers, status):
    r = client.post("/categories", data={"name": "New"}, headers=headers, follow_redirects=status == 200)
    assert r.status_code == status


def test_allowed_hosts(tmp_path):
    hosts = host_names("localhost, https://App.example.com/,b.example.com:8010,")
    assert hosts == ("localhost", "app.example.com", "b.example.com")
    app = create_app(Settings(data_dir=tmp_path, secret_key="t", start_worker=False, allowed_hosts=hosts))
    with TestClient(app, base_url="https://app.example.com", follow_redirects=False) as c:
        sign_in(app, c)
        assert c.get("/").status_code == 200
        assert c.post("/categories", data={"name": "x"}, headers={"origin": "https://app.example.com"}).status_code == 303
        assert "Unknown host name: other.example.com" in c.get("/", headers={"host": "other.example.com"}).text


def test_static_files_have_versioned_addresses(client):
    """Without this a phone combines new pages with an old stylesheet (Cloudflare caches for hours)."""
    html = client.get("/").text
    links = re.findall(r'(?:href|src)="(/static/[^"]+)"', html)
    assert len(links) >= 4 and all(re.search(r"\?v=[0-9a-f]{10}$", x) for x in links)
    assert all(client.get(x).status_code == 200 for x in links)
