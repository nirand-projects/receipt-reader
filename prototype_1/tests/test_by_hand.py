"""Expenses without any document, entered by hand."""

import datetime as dt

import pymupdf
import pytest

from app.models import Category, Line, Receipt
from tests.test_google import connect
from tests.test_overview import read_csv
from tests.test_proof import add, compiled_pdf
from tests.test_reading import GOOD, get, read
from tests.test_receipts import jpeg, upload


@pytest.fixture
def cash(client):
    return client.post("/by-hand", follow_redirects=False).headers["location"]


def fill(app, url, **more):
    rid = url.split("/")[-1]
    x = next(x for x in get(app, Line) if x.receipt_id == rid)
    k = f"l-{x.id}-"
    return {"vendor": "ป้าแดง", "date": "2026-12-20", k + "description": "ผักบุ้ง <b>", k + "net": "60", k + "qty": "2",
            k + "category": get(app, Category)[0].id} | more


def test_empty_form(client, app, fake, cash):
    (r,), (x,) = get(app, Receipt), get(app, Line)
    assert (r.status, r.date, r.total, x.description, x.qty) == ("review", dt.date.today(), None, "", 1) and fake.asked == []
    html = client.get(cash).text
    for there in ("Enter who was paid", "Some items have no amount", 'value="1"', "Add the receipt, if there is one"):
        assert there in html
    for absent in ('class="viewer"', 'name="total"', "Enter the total", "Read again", "Read as", "Discount and VAT"):
        assert absent not in html, absent


def test_total_follows_the_items(client, app, cash):
    assert "Ready to confirm" in client.post(cash + "/edit", data=fill(app, cash), headers={"hx-request": "true"}).text
    assert get(app, Receipt)[0].total == 6000
    client.post(cash + "/do/add-line", data=fill(app, cash))
    assert get(app, Receipt)[0].total == 6000  # of the form as it was sent, before the new empty item
    client.post(cash + "/edit", data=fill(app, cash))
    assert get(app, Receipt)[0].total is None
    new = max(get(app, Line), key=lambda x: x.number)
    client.post(cash + "/edit", data=fill(app, cash, **{f"l-{new.id}-description": "ไข่", f"l-{new.id}-net": "40.50"}))
    assert get(app, Receipt)[0].total == 10050


def test_confirm_export_and_pdf(client, app, cash):
    client.post(cash + "/do/confirm", data=fill(app, cash, note="ซื้อที่ตลาด"))
    assert get(app, Receipt)[0].status == "confirmed"
    home = client.get("/?period=all").text
    assert "entered by hand" in home and "No document</span>" in home and "60.00" in home
    (row,) = read_csv(client.get("/export.csv?period=all"))
    assert (row["Evidence"], row["Net amount"], row["Vendor"]) == ("none", "60.00", "ป้าแดง")
    d = compiled_pdf(client, cash)[1]
    text = d[0].get_text()
    assert d.page_count == 1 and "No receipt" in text and "60.00" in text and "20/12/2026" in text and "<b>" in text
    assert all("Sarabun" in f[3] for f in d[0].get_fonts())
    assert "A page with the details above" in client.get(cash).text
    joined = pymupdf.open(stream=client.get("/export.pdf?period=all").content, filetype="pdf")
    assert joined.page_count == 1


def test_pdf_follows_a_change_and_is_sent(client, app, fake, cash):
    connect(client)
    client.post(cash + "/do/confirm", data=fill(app, cash))
    client.post(cash + "/send/drive")
    app.state.jobs.run_all()
    (path,) = fake.tree()
    assert "ป้าแดง/2026-12/" in path and "Up to date" in client.get(cash).text.split('id="drive"')[1]
    client.post(cash + "/reopen")
    client.post(cash + "/do/confirm", data=fill(app, cash, note="new"))
    assert "Changed since sent" in client.get(cash).text.split('id="drive"')[1]


def test_many_items_need_more_pages(client, app, cash):
    client.post(cash + "/edit", data=fill(app, cash))
    with app.state.Session() as db:
        r = db.query(Receipt).one()
        for n in range(2, 80):
            r.lines.append(Line(number=n, position=n, description=f"item {n}", qty=1, net=100, category_id=r.lines[0].category_id, source="user"))
        db.commit()
    client.post(cash + "/do/confirm", data={})
    d = compiled_pdf(client, cash)[1]
    assert d.page_count > 1 and "item 79" in "".join(p.get_text() for p in d)


def test_slip_or_receipt_added_later(client, app, fake, cash):
    client.post(cash + "/edit", data=fill(app, cash))
    add(client, app, cash, jpeg(210))
    html = client.get(cash).text
    assert 'name="total"' in html and 'value="60.00"' in html and fake.asked == [] and "Read again" in html
    upload(client, jpeg(240), url=cash + "/pages")
    app.state.jobs.run_all()
    assert "Makro" in read(client, app, fake, cash, GOOD) and len(get(app, Receipt)) == 1


def test_warns_when_the_receipt_is_there_too(client, app, fake, cash):
    client.post(cash + "/edit", data=fill(app, cash, vendor="makro", date="2026-10-17", **{f"l-{get(app, Line)[0].id}-net": "1007.5"}))
    url = upload(client, jpeg(240)).json()["url"]
    app.state.jobs.run_all()
    assert "R-000001 (makro, 17 Oct 2026) has the same amount and name" in read(client, app, fake, url, GOOD)
    assert "R-000002 (Makro, 16 Oct 2026) has the same amount and name" in client.get(cash).text


def test_delete(client, app, cash):
    client.post(cash + "/delete")
    assert get(app, Receipt) == []
    client.post("/by-hand")
    assert get(app, Receipt)[0].number == 2
