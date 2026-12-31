"""Confirmed receipts to the Google Sheet."""

import httpx
import pytest

from app.models import Category, DeletedReceipt, Export, Line, Receipt
from tests.test_google import connect
from tests.test_proof import confirmed  # noqa: F401
from tests.test_reading import get
from tests.test_review import MAKRO, WEALIMEX, form, opened  # noqa: F401


@pytest.fixture
def ready(client, confirmed):  # noqa: F811
    connect(client)
    return confirmed


def send(client, app, url):
    client.post(url + "/send/sheet")
    app.state.jobs.run_all()
    return client.get(url).text


def again(client, app, url, **changes):
    """Edit, confirm and send."""
    client.post(url + "/reopen")
    r = client.post(url + "/do/confirm", data=form(app, **changes) | {"arg": "anyway"})
    assert "is confirmed" in r.text
    return send(client, app, url)


def nets(fake):
    return {r["Line ID"]: r["Net amount"] for r in fake.table()}


def test_send(client, app, fake, ready):
    assert "Not sent yet" in client.get(ready).text and "Not in sheet" in client.get("/?period=all").text
    client.post(ready + "/send/sheet")
    assert "Sending…" in client.get(ready + "/sheet").text
    app.state.jobs.run_all()
    html = client.get(ready).text
    assert "Up to date" in html and "9 rows added" in html and "Not in sheet" not in client.get("/?period=all").text
    t = fake.table()
    assert len(t) == 9 and round(sum(r["Net amount"] for r in t), 2) == 1007.5
    x = t[0]
    assert (x["Line ID"], x["Receipt ID"], x["Date"], x["Vendor"], x["Document no."], x["Category"], x["Type"]) == (
        "R-000001-01", "R-000001", 46311, "Makro", "4099", "ขนม", "item")
    assert fake.tabs["Sheet1"]["rows"] == [["mine"]]


def test_send_twice_and_after_an_edit(client, app, fake, ready):
    send(client, app, ready)
    assert "9 rows updated" in send(client, app, ready) and len(fake.table()) == 9
    client.post(ready + "/reopen")
    assert "already in the Google Sheet" in client.get(ready).text
    client.post(ready + "/do/confirm", data=form(app, Lotus__net="50") | {"arg": "anyway"})
    assert "Changed since sent" in client.get(ready).text and "Changed since sent to sheet" in client.get("/?period=all").text
    assert "R-000001" in client.get("/?period=all&status=unsent").text
    html = send(client, app, ready)
    assert "Up to date" in html and len(fake.table()) == 9
    assert "Not in sheet" not in client.get("/?period=all&status=unsent").text


def test_removed_item_becomes_zero(client, app, fake, ready):
    send(client, app, ready)
    client.post(ready + "/reopen")
    x = get(app, Line)[3]
    client.post(ready + "/do/remove-line", data=form(app) | {"arg": x.id})
    client.post(ready + "/do/confirm", data=form(app) | {"arg": "anyway"})
    assert "8 rows updated, 1 row set to 0" in send(client, app, ready)
    assert len(fake.table()) == 9 and nets(fake)["R-000001-04"] == 0
    assert "8 rows updated." in send(client, app, ready)  # already 0


def test_discount_row_comes_and_goes(client, app, fake, ready):
    cid = get(app, Category)[0].id
    again(client, app, ready, discount_mode="separate", discount_category=cid)
    assert nets(fake)["R-000001-D"] == -6 and fake.table()[-1]["Type"] == "discount" and sum(nets(fake).values()) == 1007.5
    again(client, app, ready, discount_mode="spread")
    assert nets(fake)["R-000001-D"] == 0 and round(sum(nets(fake).values()), 2) == 1007.5


def test_two_receipts(client, app, fake, ready, opened):  # noqa: F811
    send(client, app, ready)
    other = opened(WEALIMEX | {"doc_no": "2"}, 200)
    client.post(other + "/do/confirm", data=form(app) | {"arg": "anyway"})
    send(client, app, other)
    before = nets(fake)
    send(client, app, ready)
    assert nets(fake) == before and len(before) == 11


def test_ids_already_used_by_another_installation(client, app, fake, ready):
    fake.tabs["transaction"] = {"id": 3, "rows": [["Line ID", "Receipt ID", "Net amount"], ["R-000001-01", "R-000001", 5]],
                                "size": [1000, 26]}
    for _ in range(2):  # also on the second try
        html = send(client, app, ready)
        assert "this receipt was never sent" in html and "Not sent" in html
        assert fake.tabs["transaction"]["rows"][1:] == [["R-000001-01", "R-000001", 5]]


def test_answer_lost_after_writing(client, app, fake, ready):
    """Google wrote the rows but the app never heard: sending again must update them."""
    call = fake.__class__.__call__

    def handler(req):
        if req.url.path.endswith(":batchUpdate") and b"updateCells" in req.content:
            call(fake, req)
            raise httpx.ReadTimeout("late")
        return call(fake, req)
    g = app.state.google
    old, g.http = g.http, httpx.Client(transport=httpx.MockTransport(handler))
    assert "Could not reach Google" in send(client, app, ready) and len(fake.table()) == 9
    g.http = old
    assert "9 rows updated" in send(client, app, ready) and len(fake.table()) == 9


def test_google_refuses(client, app, fake, ready):
    fake.fail = httpx.Response(403, json={"error": {"message": "No permission"}})
    html = send(client, app, ready)
    assert "No permission" in html and "Try again" in html and "Sending to sheet failed" in client.get("/?period=all").text
    fake.fail = None
    assert "9 rows added" in send(client, app, ready)


def test_other_spreadsheet(client, app, fake, ready):
    send(client, app, ready)
    connect(client, "OTHER")
    assert "sent to another spreadsheet" in client.get(ready).text
    assert "Up to date" in send(client, app, ready)


def test_not_connected_or_not_confirmed(client, app, confirmed):  # noqa: F811
    assert "Choose it in Settings" in client.get(confirmed).text
    assert "Google is not connected" in client.post(confirmed + "/send/sheet").text
    connect(client)
    client.post(confirmed + "/reopen")
    assert "Confirm the receipt before" in client.post(confirmed + "/send/sheet").text and get(app, Export) == []


def test_opened_for_editing_before_it_was_sent(client, app, fake, ready):
    client.post(ready + "/send/sheet")
    client.post(ready + "/reopen")
    app.state.jobs.run_all()
    assert "transaction" not in fake.tabs and "opened for editing" in get(app, Export)[0].message


def test_delete_leaves_the_sheet_alone(client, app, fake, ready, opened):  # noqa: F811
    send(client, app, ready)
    before, calls = nets(fake), len(fake.calls)
    client.post(ready + "/reopen")
    client.post(ready + "/delete")
    assert nets(fake) == before and len(fake.calls) == calls and get(app, Export) == [] == get(app, Receipt)
    assert get(app, DeletedReceipt)[0].sent
    assert "rows are still in the Google Sheet" in client.get(opened(MAKRO)).text
