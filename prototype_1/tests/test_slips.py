"""Expenses with only a payment slip."""

import pytest

from app.models import AiCall, Category, DeletedReceipt, Line, Receipt
from app.pipeline import extract
from app.services import sending
from tests.test_overview import read_csv
from tests.test_proof import add, compiled_pdf
from tests.test_reading import GOOD, get, read
from tests.test_receipts import files, jpeg, upload
from tests.test_review import form

SLIP = {"vendor": "หมีปิ้งหมู", "doc_no": "2026122574vEwQ", "date_printed": "25 ธ.ค. 2569", "date": "2026-12-25", "total": 80,
        "fee": 0, "item": "หมูปิ้ง", "category": "c1", "category_confidence": 95, "confidence": 95,
        "tax_id": "0107537000882", "vat": 5, "discount": 3}


def slips(client, app, fake, *answers, shades=(210, 200, 190)):
    fake.answers += answers
    r = upload(client, *(jpeg(s) for s in shades[:len(answers)]), url="/slips")
    assert r.status_code == 201, r.text
    app.state.jobs.run_all()
    return r.json()["url"]


def test_slip_is_read_at_once(client, app, fake):
    url = slips(client, app, fake, SLIP)
    (r,), (x,) = get(app, Receipt), get(app, Line)
    assert (r.status, r.vendor, str(r.date), r.total, r.doc_no) == ("review", "หมีปิ้งหมู", "2026-12-25", 8000, "2026122574vEwQ")
    assert (r.tax_id, r.vat, r.discount, r.note) == (None, None, 0, None)
    assert (x.description, x.net, x.qty) == ("หมูปิ้ง", 8000, 1)
    assert get(app, AiCall)[0].prompt_version == extract.SLIP_VERSION
    html = client.get(url).text
    assert "Everything adds up" in html and "Paid to" in html and "No photo" not in html and "changed after reading" not in html
    assert len(fake.asked[0]["messages"][0]["content"]) == 2 and "payment slip" in fake.asked[0]["messages"][0]["content"][0]["text"]


def test_without_a_note_the_user_names_the_item(client, app, fake):
    url = slips(client, app, fake, SLIP | {"item": None, "category": "c1", "fee": 10})
    html = client.get(url).text
    assert "Some items have no name" in html and "Some items have no category" in html and "Fee 10.00" in html
    x, cat = get(app, Line)[0], get(app, Category)[0]
    client.post(url + "/do/confirm", data=form(app, **{f"l-{x.id}-description": "หมู", f"l-{x.id}-category": cat.id}))
    assert get(app, Receipt)[0].status == "confirmed"
    assert "payment slip only" in client.get("/?period=all").text and "No proof of payment</span>" not in client.get("/?period=all").text
    assert compiled_pdf(client, url)[1].page_count == 1
    (row,) = read_csv(client.get("/export.csv?period=all"))
    assert row["Evidence"] == "slip" and row["Net amount"] == "80.00"


def test_several_slips_are_several_expenses(client, app, fake):
    url = slips(client, app, fake, SLIP, SLIP | {"doc_no": "b", "total": 90}, SLIP | {"doc_no": "c", "total": 70})
    assert url == "/?period=all&status=open" and [r.total for r in get(app, Receipt)] == [8000, 9000, 7000]
    assert "hx-get" not in client.get(url).text.split('id="receipts"')[1].split(">")[0]


def test_list_updates_itself_while_reading(client, app):
    upload(client, jpeg(210), jpeg(200), url="/slips")
    assert 'hx-get="/?period=all&amp;status=open"' in client.get("/?period=all&status=open").text


def test_all_slips_or_none(client, app):
    r = upload(client, jpeg(210), b"hello", url="/slips")
    assert r.status_code == 400 and "not a photo" in r.json()["error"]
    assert get(app, Receipt) == [] and files(app) == [] and get(app, DeletedReceipt) == []
    app.state.jobs.run_all()
    assert upload(client, *[jpeg(210)] * 21, url="/slips").status_code == 400


def test_failed_reading_can_be_repeated_or_typed(client, app, fake):
    url = slips(client, app, fake, "x")  # further answers are missing: no connection
    assert get(app, Receipt)[0].status in ("draft", "reading")
    with app.state.Session() as db:
        db.query(Receipt).update({"status": "draft"})
        db.commit()
    assert "Read payment slip" in client.get(url).text and "Enter it by hand" in client.get(url).text
    fake.answers = [SLIP]
    client.post(url + "/read")
    app.state.jobs.run_all()
    assert get(app, Receipt)[0].total == 8000


def test_no_ai_key(client, app):
    app.state.settings.ai_api_key = ""
    url = upload(client, jpeg(210), url="/slips").json()["url"]
    app.state.jobs.run_all()
    assert get(app, Receipt)[0].status == "draft"
    client.post(url + "/by-hand")
    assert get(app, Receipt)[0].status == "review"


def test_same_slip_twice(client, app, fake):
    slips(client, app, fake, SLIP)
    url = slips(client, app, fake, SLIP | {"vendor": "other"})
    html = client.get(url).text
    assert "The same payment slip is already in R-000001" in html and "R-000001 has the same reference number" in html
    assert "Confirm anyway" in html


def test_deleted_slip_is_remembered(client, app, fake):
    url = slips(client, app, fake, SLIP)
    client.post(url + "/do/confirm", data=form(app))
    client.post(url + "/delete")
    assert "which was confirmed and then deleted" in client.get(slips(client, app, fake, SLIP | {"doc_no": None})).text


@pytest.mark.parametrize("date,warn", [("2026-10-16", True), ("2026-10-19", True), ("2026-10-20", False)])
def test_receipt_and_slip_of_the_same_purchase(client, app, fake, date, warn):
    a = upload(client, jpeg(240)).json()["url"]
    app.state.jobs.run_all()
    read(client, app, fake, a, GOOD)
    b = slips(client, app, fake, SLIP | {"total": 1007.5, "date": date})
    assert ("R-000001 (Makro, 16 Oct 2026) is a receipt of the same amount" in client.get(b).text) == warn
    assert ("R-000002 (หมีปิ้งหมู" in client.get(a).text) == warn


def test_two_equal_slips_are_two_purchases(client, app, fake):
    slips(client, app, fake, SLIP)
    assert "of the same amount" not in client.get(slips(client, app, fake, SLIP | {"doc_no": "b"}, shades=(200,))).text


def test_receipt_found_later(client, app, fake):
    url = slips(client, app, fake, SLIP)
    upload(client, jpeg(240), url=url + "/pages")
    app.state.jobs.run_all()
    assert "changed after reading" in client.get(url).text
    html = read(client, app, fake, url, GOOD)
    assert "Makro" in html and get(app, Receipt)[0].total == 100750 and len(get(app, Receipt)) == 1


def test_proof_of_a_receipt_is_not_read(client, app, fake):
    a = upload(client, jpeg(240)).json()["url"]
    app.state.jobs.run_all()
    add(client, app, a, jpeg(210))
    assert fake.asked == [] and get(app, Receipt)[0].status == "draft"


def test_rows_sent_before_the_evidence_column_are_not_changed():
    old = [{"Line ID": "a", "Net amount": 1}]
    assert sending.key(old) == sending.key([old[0] | {"Evidence": "receipt"}]) != sending.key([old[0] | {"Evidence": "slip"}])
