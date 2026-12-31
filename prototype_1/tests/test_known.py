"""Vendors and items the app has learnt."""

import pytest

from app.models import KnownItem, Line, Receipt, Vendor
from app.pipeline import taxid
from app.pipeline.split import split
from app.services import known
from tests.test_reading import GOOD, get, read
from tests.test_receipts import jpeg, upload

SURAPOL, MAKRO = "0115559027374", "0107567000414"


@pytest.mark.parametrize("t", ["0105559179697", "0105546148917", "0105535134278", MAKRO, SURAPOL])
def test_tax_ids_on_the_samples_are_valid(t):
    assert taxid.valid(t)
    unnoticed = {i for i in range(13) for d in "0123456789" if d != t[i] and taxid.valid(t[:i] + d + t[i + 1:])}
    assert unnoticed == {2}  # the third digit has no weight; see suggest_vendor


def test_odd_tax_ids():
    assert not any(map(taxid.valid, [None, "", "123", "๑" * 13, "0" * 12 + "x"]))


@pytest.mark.parametrize("amount,weights", [(600, [6700, 4750, 20600]), (100, [1, 1, 1]), (1, [5, 5]), (0, [3]), (45820, [248700, 159500])])
def test_split_is_exact(amount, weights):
    parts = split(amount, weights)
    assert sum(parts) == amount and min(parts) >= 0
    assert all(abs(p - amount * w / sum(weights)) < 1 for p, w in zip(parts, weights, strict=True))


def surapol(vendor="Sara Fun", tax=SURAPOL, name="เกี๊ยวชาบูหมู", code="ODSGY0070", **kw):
    return {"vendor": vendor, "tax_id": tax, "doc_no": "1", "date": "2026-10-20", "total": 100, "confidence": 95,
            "items": [{"description": name, "code": code, "qty": 1, "unit_price": 100, "net": 100, "category": "c2",
                       "confidence": 95, "category_confidence": 90}]} | kw


@pytest.fixture
def add(client, app, fake):
    """add(answer) -> the page of a new receipt that was read like this"""
    n = iter(range(100, 200))

    def _add(answer, confirm=None):
        url = upload(client, jpeg(next(n))).json()["url"]
        app.state.jobs.run_all()
        html = read(client, app, fake, url, answer)
        if confirm is None:
            return url, html
        x = get(app, Line)[-1]
        cats = {c.name: c.id for c in get(app, type(x).category.property.mapper.class_)}
        data = {f"l-{x.id}-description": confirm["name"], f"l-{x.id}-category": cats[confirm["category"]],
                f"l-{x.id}-net": "100", f"l-{x.id}-code": x.code or "", "arg": "anyway"}
        r = client.post(url + "/do/confirm", data=data | ({"vendor": confirm["vendor"]} if "vendor" in confirm else {}))
        assert "is confirmed" in r.text
        return url, r.text
    return _add


def last(app):
    r, x = get(app, Receipt)[-1], get(app, Line)[-1]
    with app.state.Session() as db:
        return r.vendor, x.description, db.get(Line, x.id).category.name, x.source


def test_learns_vendor_and_item(add, app):
    add(surapol(), {"vendor": "สุรพล", "name": "เกี๊ยวซ่า (หมู)", "category": "ครัว"})
    # the same product, everything misread differently except the tax ID and the code
    _, html = add(surapol(vendor="สราวลฟู้ดส์", name="เกี๊ยราชุ้มนม", code="odsgy-0070", doc_no="2"))
    assert last(app) == ("สุรพล", "เกี๊ยวซ่า (หมู)", "ครัว", "known")
    assert "Known vendor" in html and "AI guess" not in html


def test_reading_alone_teaches_nothing(add, app):
    add(surapol())
    assert get(app, Vendor) == [] and get(app, KnownItem) == []


def test_latest_confirmation_wins(add, app):
    add(surapol(), {"vendor": "สุรพล", "name": "A item", "category": "ครัว"})
    add(surapol(doc_no="2"), {"name": "B item", "category": "ขนม"})
    (i,) = get(app, KnownItem)
    assert i.name == "B item" and len(get(app, Vendor)) == 1
    add(surapol(doc_no="3"))
    assert last(app)[1:] == ("B item", "ขนม", "known")


def test_items_without_code(add, app):
    kw = {"tax": "0105535134278", "code": None}
    add(surapol("Tops", name="โออิชิโกลด์เครื่องดื่มชาเขียวญี่ปุ่นต้นตำรับ", **kw), {"name": "Oishi tea", "category": "น้ำตู้แช่"})
    add(surapol("Tops", name="โออิชิโกลด์ เครื่องดื่มชาเขียวญี่ปุ่นต้นตำรับ", doc_no="2", **kw))
    assert last(app) == ("Tops", "Oishi tea", "น้ำตู้แช่", "known")
    _, html = add(surapol("Tops", name="โออิชิโกลด์เครื่องดื่มชาเขียวญี่ปุ่นต้นตำหรับX", doc_no="3", **kw))
    assert last(app)[1:] == ("โออิชิโกลด์เครื่องดื่มชาเขียวญี่ปุ่นต้นตำหรับX", "น้ำตู้แช่", "similar")
    assert "Like a known item" in html
    add(surapol("Tops", name="โดริโทส", doc_no="4", **kw))
    assert last(app)[3] == "ai"


def test_same_item_name_at_another_vendor_is_not_known(add, app):
    add(surapol(), {"name": "X item", "category": "ครัว"})
    add(surapol(vendor="Makro", tax=MAKRO))
    assert last(app)[3] == "ai"


def test_without_tax_id(client, add, app):
    add(surapol("GO WHOLESALE", tax=None), {"name": "Eggs", "category": "ครัว"})
    add(surapol("Go-Wholesale", tax=None, doc_no="2"))
    assert last(app)[0] == "GO WHOLESALE"  # exactly a name used before
    url, html = add(surapol("GO WHOLESALES Ltd", tax=None, doc_no="3"))
    assert "Is it GO WHOLESALE?" in html and last(app)[3] == "ai"
    v = get(app, Vendor)[0]
    html = client.post(url + "/do/vendor", data={"arg": v.id}).text
    assert "Known vendor" in html and last(app) == ("GO WHOLESALE", "Eggs", "ครัว", "known")


def test_misread_tax_id_is_suggested_and_corrected(client, add, app):
    add(surapol(), {"vendor": "สุรพล", "name": "Gyoza", "category": "ครัว"})
    url, html = add(surapol(tax="0115559027874", doc_no="2", vendor="Zzz"))
    assert "Is it สุรพล?" in html and "check digit" in html
    client.post(url + "/do/vendor", data={"arg": get(app, Vendor)[0].id})
    assert get(app, Receipt)[-1].tax_id == SURAPOL


def test_misread_third_digit_is_suggested(client, add, app):
    add(surapol(), {"vendor": "สุรพล", "name": "Gyoza", "category": "ครัว"})
    url, html = add(surapol(tax="0165559027374", doc_no="2", vendor="Zzz"))
    assert taxid.valid("0165559027374") and "Is it สุรพล?" in html
    client.post(url + "/do/vendor", data={"arg": get(app, Vendor)[0].id})
    assert get(app, Receipt)[-1].tax_id == SURAPOL and last(app)[3] == "known"


def test_other_valid_tax_id_is_another_company(add, app):
    add(surapol("Makro", tax=MAKRO), {"name": "X", "category": "ครัว"})
    _, html = add(surapol("Makro", tax=SURAPOL, doc_no="2"), {"name": "X", "category": "ครัว"})
    assert "Is it" not in html and len(get(app, Vendor)) == 2


def test_own_tax_id(client, add, app, fake):
    assert "not a valid" in client.post("/known/own", data={"ids": "123"}).text
    assert MAKRO in client.post("/known/own", data={"ids": "0-1075-67000-41-4"}).text
    add(surapol("Shop", tax=MAKRO), {"name": "X", "category": "ครัว"})
    assert get(app, Receipt)[0].tax_id is None and get(app, Vendor)[0].tax_id is None
    assert MAKRO in fake.asked[-1]["messages"][0]["content"][0]["text"]


def test_confirmed_items_are_examples_for_the_ai(add, fake):
    add(surapol(), {"name": 'Gyoza "pork"', "category": "ครัว"})
    add(GOOD)
    first, second = (a["messages"][0]["content"][0]["text"] for a in (fake.asked[0], fake.asked[1]))
    assert "similar items the same way" not in first and '- "Gyoza \\"pork\\"" -> c1' in second


def test_switched_off_category_is_not_used(client, add, app):
    add(surapol(), {"name": "X", "category": "ครัว"})
    cid = get(app, KnownItem)[0].category_id
    client.post(f"/categories/{cid}/active", data={"on": "false"})
    add(surapol(doc_no="2"))
    assert last(app)[3] == "ai"


def test_known_page(client, add, app):
    add(surapol(), {"vendor": "สุรพล", "name": "Gyoza", "category": "ครัว"})
    v, i = get(app, Vendor)[0], get(app, KnownItem)[0]
    assert "Gyoza" in client.get("/known").text
    assert "not a valid tax ID" in client.post(f"/known/vendors/{v.id}", data={"name": "S", "tax_id": "5"}).text
    client.post(f"/known/vendors/{v.id}", data={"name": "Surapol", "tax_id": SURAPOL})
    client.post(f"/known/items/{i.id}", data={"name": "Dumpling", "category": i.category_id})
    add(surapol(doc_no="2"))
    assert last(app)[:2] == ("Surapol", "Dumpling")
    client.post(f"/known/items/{i.id}/delete")
    assert get(app, KnownItem) == []
    client.post(f"/known/vendors/{v.id}/delete")
    assert get(app, Vendor) == [] and get(app, Receipt)[0].vendor_id is None and get(app, Receipt)[0].vendor == "สุรพล"


def test_different_codes_are_different_products():
    items = [KnownItem(code="111", names=[known.norm("Oishi tea")], name="Oishi tea")]
    assert not known.match_item(items, "222", "Oishi tea").exact
    assert known.match_item(items, None, "Oishi tea").exact
