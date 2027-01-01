"""Online orders: screenshots chosen with their own button."""

import pytest

from app.models import AiCall, Page, Receipt
from app.pipeline import photo
from tests.test_reading import GOOD, get, read, screenshot
from tests.test_receipts import jpeg, upload

ORDER = GOOD | {"vendor": "Shop A", "order_app": "Lazada", "vat": None, "discount": 0, "total": 1000, "handwriting": ""}


@pytest.fixture
def order(client, app, fake):
    fake.answers.append(ORDER)
    url = upload(client, jpeg(240), jpeg(230), url="/orders").json()["url"]
    assert client.get(url + "/pages").headers.get("hx-refresh") is None
    app.state.jobs.run_all()
    return url


def prompt(fake, i=-1):
    return fake.asked[i]["messages"][0]["content"][0]["text"]


def test_read_at_once_as_one_order_and_not_cropped(client, app, fake, order):
    (r,) = get(app, Receipt)
    assert (r.status, r.vendor, r.note, r.total, r.discount, r.read_as) == ("review", "Lazada", "ร้าน / Shop: Shop A", 100000, 1350, "online")
    assert len(fake.asked) == 1 and len(fake.asked[0]["messages"][0]["content"]) == 3  # the prompt and both screenshots
    assert "ONE order placed online" in prompt(fake) and get(app, AiCall)[0].prompt_version == "r2-order2"
    assert all(p.auto_corners == photo.FULL and not p.needs_check for p in get(app, Page))
    html = client.get(order).text
    assert "Read as a normal receipt" in html and "changed after reading" not in html


def test_the_page_reloads_when_reading_starts(client, app, fake):
    url = upload(client, jpeg(240), url="/orders").json()["url"]
    app.state.jobs.run_one()
    assert client.get(url + "/pages").headers["hx-refresh"] == "true" and "Reading the online order" in client.get(url).text


def test_wrong_button_paper(client, app, fake, order):
    fake.answers.append(GOOD)
    client.post(order + "/read-as/paper")
    app.state.jobs.run_all()
    (r,) = get(app, Receipt)
    assert (r.vendor, r.total, r.read_as, r.status) == ("Makro", 100750, "paper", "review") and "ONLINE ORDER" not in prompt(fake)
    assert all(p.auto_corners != photo.FULL for p in get(app, Page)) and "Read as an online order" in client.get(order).text


def test_wrong_button_order(client, app, fake):
    url = upload(client, jpeg(240)).json()["url"]
    app.state.jobs.run_all()
    read(client, app, fake, url, GOOD)
    fake.answers.append(ORDER)
    client.post(url + "/read-as/online")
    app.state.jobs.run_all()
    assert get(app, Receipt)[0].vendor == "Lazada" and get(app, Page)[0].auto_corners == photo.FULL


def test_screenshot_added_as_a_receipt(client, app, fake):
    """Not chosen as an order, but recognised as one; a paper receipt by choice stays one."""
    url = upload(client, screenshot()).json()["url"]
    app.state.jobs.run_all()
    read(client, app, fake, url, ORDER)
    assert get(app, Receipt)[0].read_as == "online" and "only if the images" in prompt(fake)
    fake.answers.append(GOOD)
    client.post(url + "/read-as/paper")
    app.state.jobs.run_all()
    assert "ONLINE ORDER" not in prompt(fake) and get(app, Receipt)[0].vendor == "Makro"


def test_no_switching_when_it_cannot_be_read(client, app, fake, order):
    assert "no photo of a receipt" in client.post(order + "/read-as/nonsense").text
    app.state.settings.ai_api_key = ""
    assert "No AI key" in client.post(order + "/read-as/paper").text
    assert get(app, Receipt)[0].status == "review" and get(app, Receipt)[0].read_as == "online"


def test_bad_file(client, app):
    assert upload(client, jpeg(), b"hello", url="/orders").status_code == 400 and get(app, Receipt) == []
