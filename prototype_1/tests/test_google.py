from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.services import sheets
from app.services.google import GoogleError


def connect(client, picked="SID"):
    r = client.post("/google/connect", follow_redirects=False)
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    return q, client.get("/google/callback", params={"state": q["state"], "code": "c", "picked_file_ids": picked})


@pytest.fixture
def google(client, app):
    connect(client)
    return app.state.google


def line(n, net, **kw):
    return {"Line ID": f"R-1-{n:02}", "Receipt ID": "R-1", "Date": date(2026, 10, 16), "Net amount": Decimal(net), **kw}


def test_connect(client, app, fake):
    q, r = connect(client)
    assert q["trigger_onepick"] == "true" and q["scope"].endswith("/drive.file")
    assert q["redirect_uri"] == "http://127.0.0.1:8010/google/callback" and q["code_challenge_method"] == "S256"
    assert "Connected to Google." in r.text and "My expenses" in r.text
    assert app.state.google.token_file.exists()


def test_connect_only_on_the_pc(client):
    r = client.post("/google/connect", headers={"host": "pc.t.ts.net"}, follow_redirects=False)
    assert r.headers["location"] == "/settings"


@pytest.mark.parametrize("params,msg", [
    ({"state": "made-up", "code": "c"}, "not started here"),
    ({"error": "access_denied"}, "cancelled"),
])
def test_bad_callback(client, app, params, msg):
    assert msg in client.get("/google/callback", params=params).text
    assert not app.state.google.connected


def test_state_works_once(client):
    q, _ = connect(client)
    assert "not started here" in client.get("/google/callback", params={"state": q["state"], "code": "c"}).text


def test_token_is_refreshed(client, app, fake):
    fake.expires_in = 0
    connect(client)
    fake.calls.clear()
    sheets.title(app.state.google, "SID")
    assert b"grant_type=refresh_token" in fake.calls[0].content
    fake.token_error = {"error": "invalid_grant"}
    with pytest.raises(GoogleError, match="connect again"):
        sheets.title(app.state.google, "SID")


def test_creates_tab_and_rows(google, fake):
    assert sheets.sync_receipt(google, "SID", "R-1", [line(1, "245"), line(2, "660")])["added"] == 2
    assert fake.tabs["transaction"]["rows"][0] == sheets.COLUMNS
    assert [r["Net amount"] for r in fake.table()] == [245, 660]
    assert fake.table()[0]["Date"] == 46311  # 2026-10-16 as a Sheets day number
    assert fake.tabs["Sheet1"]["rows"] == [["mine"]]


def test_resend_updates_and_never_removes(google, fake):
    sheets.sync_receipt(google, "SID", "R-1", [line(1, "245"), line(2, "660")])
    sheets.sync_receipt(google, "SID", "R-2", [line(1, "5") | {"Line ID": "R-2-01", "Receipt ID": "R-2"}])
    got = sheets.sync_receipt(google, "SID", "R-1", [line(2, "600.50", Category="ขนม"), line(3, "10")])
    assert got == {"updated": 1, "added": 1, "zeroed": 1}
    assert [(r["Line ID"], r["Net amount"]) for r in fake.table()] == [
        ("R-1-01", 0), ("R-1-02", 600.5), ("R-2-01", 5), ("R-1-03", 10)]
    assert fake.table()[1]["Category"] == "ขนม"


def test_found_after_sorting(google, fake):
    sheets.sync_receipt(google, "SID", "R-1", [line(1, "1"), line(2, "2")])
    rows = fake.tabs["transaction"]["rows"]
    rows[1], rows[2] = rows[2], rows[1]
    sheets.sync_receipt(google, "SID", "R-1", [line(1, "10"), line(2, "20")])
    assert [(r["Line ID"], r["Net amount"]) for r in fake.table()] == [("R-1-02", 20), ("R-1-01", 10)]


def test_appends_to_existing_tab(google, fake):
    """A tab the user already has: other columns and rows stay, the full grid is extended."""
    fake.tabs["Transaction"] = {"id": 3, "rows": [["Date", "Note"], [1, "old"], [2, "older", "stray"]], "size": [3, 4]}
    sheets.sync_receipt(google, "SID", "R-1", [line(1, "9")])
    assert "transaction" not in fake.tabs
    rows = fake.tabs["Transaction"]["rows"]
    assert rows[1] == [1, "old"] and rows[2] == [2, "older", "stray"] and rows[0][:2] == ["Date", "Note"]
    new = fake.table("Transaction")[2]
    assert (new["Line ID"], new["Net amount"], new["Note"], new["Date"]) == ("R-1-01", 9, "", 46311)


def test_same_id_twice_in_sheet(google, fake):
    sheets.sync_receipt(google, "SID", "R-1", [line(1, "1")])
    fake.tabs["transaction"]["rows"].append(list(fake.tabs["transaction"]["rows"][1]))
    with pytest.raises(GoogleError, match="twice"):
        sheets.sync_receipt(google, "SID", "R-1", [line(1, "2")])


def test_text_never_becomes_a_formula():
    assert sheets.cell("=1+1") == {"userEnteredValue": {"stringValue": "=1+1"}}


def test_test_row_button(client, app, fake):
    connect(client)
    assert "Writing" in client.post("/settings/sheet-test").text
    app.state.jobs.run_all()
    assert "Added the test row" in client.get("/settings/sheet-test").text
    client.post("/settings/sheet-test")
    app.state.jobs.run_all()
    assert "no duplicate" in client.get("/settings/sheet-test").text
    assert len(fake.table()) == 1


def test_google_error_is_shown(client, app, fake):
    connect(client)
    fake.fail = httpx.Response(403, json={"error": {"message": "Google Sheets API has not been used"}})
    client.post("/settings/sheet-test")
    app.state.jobs.run_all()
    assert "Google Sheets API has not been used" in client.get("/settings/sheet-test").text
