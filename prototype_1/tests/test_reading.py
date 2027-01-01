import cv2
import httpx
import numpy as np
import pytest

from app.models import AiCall, Category, Line, Page, Receipt
from tests.test_receipts import jpeg, upload

GOOD = {"vendor": "Makro", "tax_id": "0107567000414", "doc_no": "4099", "doc_type": "Receipt", "date": "2026-10-16",
        "date_printed": "16/10/2026", "discount": 6, "vat": 65.91, "vat_mode": "included", "total": 1007.5,
        "confidence": 95, "handwriting": "ครัว 290",
        "items": [{"description": "มายองเนส <b>", "qty": 2, "unit_price": 145, "net": 290, "category": "c1",
                   "confidence": 95, "category_confidence": 95, "page": 1},
                  {"description": "Snacks", "qty": 1, "unit_price": 723.5, "net": 723.5, "category": "c2",
                   "confidence": 60, "category_confidence": 95, "page": 2}]}


@pytest.fixture
def url(client, app):
    u = upload(client, jpeg(240), jpeg(230)).json()["url"]
    app.state.jobs.run_all()
    return u


def read(client, app, fake, url, *answers):
    fake.answers += answers
    client.post(url + "/read")
    app.state.jobs.run_all()
    return client.get(url).text


def get(app, model):
    with app.state.Session() as db:
        return db.query(model).all()


def test_read(client, app, fake, url):
    fake.answers.append(GOOD)
    assert "Reading the receipt" in client.post(url + "/read").text
    assert "Reading the receipt" in client.get(url + "/reading").text
    app.state.jobs.run_all()
    assert client.get(url + "/reading").headers["hx-refresh"] == "true"
    html = client.get(url).text
    assert "Makro" in html and 'value="1007.50"' in html and "มายองเนส &lt;b&gt;" in html
    assert "Hard to read" in html and "add up to" not in html
    (r,), lines = get(app, Receipt), get(app, Line)
    assert (r.status, r.total, r.discount, r.note) == ("review", 100750, 600, "ครัว 290")
    names = {c.id: c.name for c in get(app, Category)}
    assert [names[x.category_id] for x in lines] == ["ครัว", "ขนม"]
    assert "Makro" in client.get("/?period=all").text
    sent = fake.asked[0]
    assert len(sent["messages"][0]["content"]) == 3  # the prompt and 2 pages
    assert sent["provider"] == {"data_collection": "deny"} and sent["reasoning"] == {"effort": "none"}


def test_reads_again_carefully_when_it_does_not_add_up(client, app, fake, url):
    html = read(client, app, fake, url, GOOD | {"discount": 0}, GOOD)
    assert "add up to" not in html and [a["reasoning"]["effort"] for a in fake.asked] == ["none", "low"]
    assert len(get(app, AiCall)) == 2 and "$0.0020" in html


def test_still_wrong_is_shown(client, app, fake, url):
    html = read(client, app, fake, url, GOOD | {"discount": 0}, GOOD | {"discount": 1})
    assert "The items add up to 1,013.50, but the total is 1,007.50." in html


def test_careful_reading_fails_keeps_the_first(client, app, fake, url):
    html = read(client, app, fake, url, GOOD | {"discount": 0}, "x", "x", "x")
    assert "Makro" in html and "add up to" in html


def test_bad_answers_are_retried(client, app, fake, url):
    assert "Makro" in read(client, app, fake, url, "sorry", httpx.Response(503, json={"error": {"message": "busy"}}), GOOD)


def test_failure_goes_back_and_can_be_repeated(client, app, fake, url):
    html = read(client, app, fake, url, httpx.Response(401, json={"error": {"message": "API key expired."}}))
    assert "API key expired" in html and "Read receipt" in html and len(fake.asked) == 1
    assert "Reading failed" in client.get("/?period=all").text
    assert "API key expired" not in read(client, app, fake, url, GOOD)


def test_line_numbers_are_never_reused(client, app, fake, url):
    read(client, app, fake, url, GOOD)
    read(client, app, fake, url, GOOD)
    assert [x.number for x in get(app, Line)] == [3, 4]


def test_pages_are_fixed_while_reading_and_changes_are_noticed(client, app, fake, url):
    fake.answers.append(GOOD)
    client.post(url + "/read")
    p = get(app, Page)[0]
    for action in ("turn", "delete"):
        assert "is being read" in client.post(f"/pages/{p.id}/{action}").text
    assert upload(client, jpeg(), url=url + "/pages").status_code == 400
    app.state.jobs.run_all()
    assert "changed after reading" not in client.get(url).text
    assert "changed after reading" in client.post(f"/pages/{p.id}/turn").text


def test_same_document_twice(client, app, fake, url):
    read(client, app, fake, url, GOOD)
    other = upload(client, jpeg(200)).json()["url"]
    app.state.jobs.run_all()
    assert "R-000001 has the same vendor and document number" in read(client, app, fake, other, GOOD)


def test_deleted_while_reading(client, app, fake, url):
    fake.answers.append(GOOD)
    client.post(url + "/read")
    client.post(url + "/delete")
    app.state.jobs.run_all()
    assert get(app, Receipt) == [] and get(app, AiCall) == []


def test_not_before_the_photos_are_ready(client, app, fake):
    u = upload(client, jpeg()).json()["url"]
    assert "still being prepared" in client.post(u + "/read").text


def test_needs_a_key(client, app, url):
    app.state.settings.ai_api_key = ""
    assert "No AI key" in client.post(url + "/read").text


def test_job_threads_split_the_work(client, app, fake, url):
    fake.answers.append(GOOD)
    client.post(url + "/read")
    jobs = app.state.jobs
    assert not jobs.run_one(slow=False) and jobs.run_one(slow=True)


def screenshot() -> bytes:
    img = np.full((1800, 850, 3), 230, np.uint8)
    cv2.rectangle(img, (60, 300), (790, 1500), (255, 255, 255), -1)
    return cv2.imencode(".png", img)[1].tobytes()


def test_shopee_order(client, app, fake):
    url = upload(client, screenshot()).json()["url"]
    app.state.jobs.run_all()
    html = read(client, app, fake, url, GOOD | {"vendor": "Sino_Family_Shop", "order_app": "Shopee", "vat": None, "discount": 0,
                                               "total": 1000, "handwriting": ""})
    (r,) = get(app, Receipt)
    assert (r.vendor, r.note, r.discount, r.discount_mode) == ("Shopee", "ร้าน / Shop: Sino_Family_Shop", 1350, "spread")
    assert "add up to" not in html and "Choose what the discount" not in html
    assert "ONLINE ORDER" in fake.asked[0]["messages"][0]["content"][0]["text"]


def test_photos_are_not_asked_about_shopping_apps(client, app, fake, url):
    read(client, app, fake, url, GOOD)
    text = fake.asked[0]["messages"][0]["content"][0]["text"]
    assert "ONLINE ORDER" not in text and "order_app" not in text and "{" + "order" not in text
