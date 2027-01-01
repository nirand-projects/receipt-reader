"""The arithmetic of the 7 sample receipts, and replies that are not what was asked for."""

from datetime import date

import pytest

from app.pipeline import extract


def item(net, qty=1, price=None, disc=0, **kw):
    return {"description": "x", "qty": qty, "unit_price": price, "discount": disc, "net": net, "category": "c1", **kw}


def read(items, total, online=False, **kw):
    return extract.clean({"items": items, "total": total, "date": "2026-10-16", **kw}, ["cat-1", "cat-2"], 1, online)


WEALIMEX = [item(278.54, 1, 310.32, 31.78), item(211.42, 1, 219.84, 8.42)]
TOPS = [item(245, 10, 31, 65), item(240, 12, 30, 120), item(180, 9, 30, 90), item(240, 12, 30, 120)]


@pytest.mark.parametrize("items,total,kw,discount,mode", [
    ([item(7776), item(5508)], 13284, {}, 0, "none"),
    (WEALIMEX, 524.26, {"vat": 34.30, "vat_mode": "added"}, 0, "added"),
    (WEALIMEX, 524.26, {"vat": 34.30, "vat_mode": "included"}, 0, "added"),  # the sums decide
    (TOPS, 905, {"vat": 59.21, "vat_mode": "added"}, 0, "included"),
    (TOPS, 905, {"vat": 59.21, "discount": 395}, 0, "included"),  # items' discounts given twice
    ([item(1013.5)], 1007.5, {"vat": 65.91, "discount": 6}, 600, "included"),
    ([item(2487, 3, 829), item(1595)], 3623.80, {"vat": 237.07, "discount": -458.20}, 45820, "included"),
])
def test_sample_arithmetic(items, total, kw, discount, mode):
    r = read(items, total, **kw)
    assert extract.adds_up(r) and (r.discount, r.vat_mode) == (discount, mode)


def test_net_copied_before_discount():
    r = read([item(310, 10, 31, 65), item(360, 12, 30, 120)], 485, discount=185)
    assert extract.adds_up(r) and [i.net for i in r.items] == [24500, 24000] and r.discount == 0


def test_wrong_sum_is_left_alone():
    r = read([item(100)], 250, discount=5)
    assert not extract.adds_up(r) and r.items[0].net == 10000 and r.discount == 500


@pytest.mark.parametrize("v,want", [("1,007.50", 100750), (13284, 1328400), ("฿ 5.005", 501), (0.1 + 0.2, 30), (None, None),
                                    ("abc", None), (True, None), ("NaN", None), ("1e99", None)])
def test_money(v, want):
    assert extract.satang(v) == want


@pytest.mark.parametrize("v,want", [("2026-10-16", date(2026, 10, 16)), ("2569-10-10", date(2026, 10, 10)),
                                    ("2026-02-30", None), ("16/10/2026", None), (None, None)])
def test_dates(v, want):
    assert read([], 1, date=v).date == want


def test_unusable_values_become_unknown():
    r = read([item("?", category="c9", confidence=500, page=7), "junk", {"description": None}], "x",
             tax_id="123", vat_mode="maybe", vendor="null", handwriting=["a", "b"])
    (i,) = r.items
    assert (i.net, i.category_id, i.confidence, i.page_no) == (None, None, 100, 1)
    assert (r.total, r.tax_id, r.vat_mode, r.vendor, r.note) == (None, None, "none", None, "a\nb")


@pytest.mark.parametrize("raw", ['{"items": []}', '```json\n{"items": []}\n```', 'Here you are: {"items": []} Done.'])
def test_json_in_text(raw):
    assert extract.parse_json(raw) == {"items": []}


@pytest.mark.parametrize("raw", ["", "sorry", "[]", '{"a": 1}'])
def test_not_the_json_asked_for(raw):
    with pytest.raises(ValueError):
        extract.parse_json(raw)


def test_prompt_with_odd_category_names():
    p = extract.build_prompt([('a "b" {c}', "x\ny"), ("ครัว", "")])
    assert '- c1: "a \\"b\\" {c}" (x y)' in p and '- c2: "ครัว"' in p


@pytest.mark.parametrize("items,total,kw,discount,nets", [
    ([item(128)], 99, {}, 2900, [12800]),  # vouchers folded away
    ([item(128)], 128, {}, 0, [12800]),
    ([item(100), item(50)], 170, {"shipping": 40, "discount": 20}, 0, [10000, 5000, 2000]),  # shipping more than the vouchers
    ([item(100), item(50)], 140, {"shipping": 40, "discount": 50}, 1000, [10000, 5000]),
])
def test_shopping_app(items, total, kw, discount, nets):
    r = read(items, total, vendor="Sino_Family_Shop", order_app="shopee", tax_id="0107537000882", vat=7, **kw)
    assert extract.adds_up(r) and r.discount == discount and [i.net for i in r.items] == nets
    assert (r.vendor, r.note, r.tax_id, r.vat, r.vat_mode) == ("Shopee", "ร้าน / Shop: Sino_Family_Shop", None, None, "none")


def test_shopping_app_with_an_item_missing():
    assert not extract.adds_up(read([item(100)], 170, order_app="Shopee", shipping=40))
    assert not extract.adds_up(read([item(100)], 170, order_app="Shopee"))


@pytest.mark.parametrize("app,vendor,note", [
    ("LAZADA Thailand", "Lazada", "ร้าน / Shop: Shop A"), ("TikTok", "TikTok Shop", "ร้าน / Shop: Shop A"),
    ("LINE MAN", "LINE MAN", "ร้าน / Shop: Shop A"), ("GrabFood", "Grab", "ร้าน / Shop: Shop A"),
    ("NocNoc", "NocNoc", "ร้าน / Shop: Shop A"), (None, "Shop A", None), ("shop a", "shop a", None)])
def test_platforms(app, vendor, note):
    r = read([item(100)], 90, online=True, vendor="Shop A", order_app=app)
    assert (r.vendor, r.note, r.discount) == (vendor, note, 1000)


@pytest.mark.parametrize("currency", ["THB", "thb", "฿", "บาท", None])
def test_baht(currency):
    assert read([item(100)], 90, online=True, currency=currency).total == 9000


def test_other_currencies_are_not_counted_as_baht():
    r = read([item(10, price=10)], 12.5, online=True, vendor="X", currency="USD")
    assert (r.total, r.discount, r.items[0].net, r.items[0].unit_price) == (None, 0, None, None)
    assert "USD, total 12.50" in r.note
