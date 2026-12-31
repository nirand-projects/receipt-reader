import pytest

from app.models import Category, DeletedReceipt, Line, Receipt
from app.services import review
from tests.test_reading import GOOD, get, read
from tests.test_receipts import jpeg, upload


def it(name, net, cat, qty=1, price=None, disc=0):
    return {"description": name, "qty": qty, "unit_price": price or net, "discount": disc, "net": net, "category": cat,
            "confidence": 95, "category_confidence": 95}


# Makro as the AI reads it, with the categories as in the handwriting
MAKRO = GOOD | {"handwriting": "", "items": [
    it("Jax", 67, "c2"), it("Pu Thai", 47.5, "c2"), it("Lay's", 206, "c2", 2, 103), it("Lotus", 48, "c2"),
    it("Dip", 54, "c3", 2, 27), it("Mayonnaise", 290, "c1", 2, 145), it("Mama 1", 138, "c2", 3, 46), it("Mama 2", 65, "c2"),
    it("YumYum", 98, "c2", 2, 49)]}
WEALIMEX = GOOD | {"discount": 0, "vat": 34.30, "vat_mode": "added", "total": 524.26, "items": [
    it("Can", 278.54, "c4", 1, 310.32, 31.78), it("Bottle", 211.42, "c1", 1, 219.84, 8.42)]}


@pytest.fixture
def opened(client, app, fake):
    """opened(answer) -> address of a receipt that was read like this"""
    def _open(answer, shade=240, readings=1):
        url = upload(client, jpeg(shade)).json()["url"]
        app.state.jobs.run_all()
        read(client, app, fake, url, *[answer] * readings)
        return url
    return _open


def form(app, **changes):
    """The review form as the browser sends it. Keys of `changes`: a field, or <item name>__<field>."""
    r = get(app, Receipt)[-1]
    m = lambda v: "" if v is None else f"{v / 100:.2f}"
    f = {"vendor": r.vendor or "", "tax_id": r.tax_id or "", "doc_no": r.doc_no or "", "note": r.note or "",
         "date": r.date.isoformat() if r.date else "", "total": m(r.total), "discount": m(r.discount), "vat": m(r.vat),
         "vat_mode": r.vat_mode, "vat_apply": r.vat_apply, "discount_category": "", "vat_category": ""}
    if r.discount_mode:
        f["discount_mode"] = r.discount_mode
    for x in [x for x in get(app, Line) if x.receipt_id == r.id]:
        k = f"l-{x.id}-"
        f |= {k + "description": x.description, k + "qty": f"{x.qty or 1:g}", k + "unit_price": m(x.unit_price),
              k + "discount": m(x.discount), k + "net": m(x.net), k + "category": x.category_id or "", k + "code": x.code or ""}
        for c in list(changes):
            if c.startswith(x.description + "__"):
                f[k + c.split("__")[1]] = changes.pop(c)
    return f | changes


def tx(app):
    with app.state.Session() as db:
        r = db.query(Receipt).order_by(Receipt.number).all()[-1]
        return [(t.ref, t.amount, t.category and t.category.name) for t in review.transactions(r)], review.check(db, r)


def edit(client, app, url, **changes):
    r = client.post(url + "/edit", data=form(app, **changes), headers={"hx-request": "true"})
    assert r.status_code == 200
    return r


def test_makro_like_the_handwriting(client, app, opened):
    url = opened(MAKRO)
    html = client.get(url).text
    assert "Choose what the discount of 6.00 applies to" in html
    assert "Choose what" in client.post(url + "/do/confirm", data=form(app)).text  # refused
    r = edit(client, app, url, discount_mode="items", **{"Lay's__takes_discount": "on"})
    assert "Everything adds up" in r.text and "Counts as 200.00" in r.text and 'hx-swap-oob="true"' in r.text
    assert dict(tx(app)[1].by_category) == {"ครัว": 29000, "ขนม": 66350, "เครื่องปรุง": 5400}


@pytest.mark.parametrize("mode", ["spread", "separate"])
def test_other_ways_to_use_the_discount(client, app, opened, mode):
    url = opened(MAKRO)
    cid = get(app, Category)[0].id
    edit(client, app, url, discount_mode=mode, discount_category=cid)
    rows, check = tx(app)
    assert not check.missing and sum(a for _, a, _ in rows) == 100750
    if mode == "separate":
        assert rows[-1][:2] == ("R-000001-D", -600) and len(rows) == 10
    else:
        assert len(rows) == 9


@pytest.mark.parametrize("how,amounts", [("spread", [29804, 22622]), ("items", [31284, 21142]), ("separate", [27854, 21142, 3430])])
def test_vat_on_top(client, app, opened, how, amounts):
    url = opened(WEALIMEX)
    edit(client, app, url, vat_apply=how, vat_category=get(app, Category)[0].id, Can__takes_vat="on")
    rows, check = tx(app)
    assert [a for _, a, _ in rows] == amounts and not check.missing and not check.problems


def test_discount_larger_than_the_chosen_items(client, app, opened):
    url = opened(MAKRO | {"discount": 60, "total": 953.5})
    r = edit(client, app, url, discount_mode="items", Lotus__takes_discount="on")
    assert "larger than the items" in r.text
    r = edit(client, app, url, discount_mode="items")
    assert "Tick the items" in r.text


def test_unusable_values_are_reported_and_not_stored(client, app, opened):
    url = opened(MAKRO)
    r = edit(client, app, url, total="abc", Lotus__net="4,8x", Dip__qty="two", date="2026-13-01")
    assert all(w in r.text for w in ("“abc” is not an amount", "“4,8x”", "“two” is not a quantity", "date is not valid"))
    assert get(app, Receipt)[0].total == 100750
    assert "is not an amount" in client.post(url + "/do/confirm", data=form(app, total="abc") | {"arg": "anyway"}).text
    assert get(app, Receipt)[0].status == "review"


def test_edit_and_totals(client, app, opened):
    url = opened(MAKRO)
    r = edit(client, app, url, discount_mode="spread", Lotus__net="1,048.00")
    assert "add up to 2,007.50" in r.text and "Confirm anyway" in r.text and "1 × 48.00 is not 1,048.00" in r.text


def test_add_and_remove_item(client, app, opened):
    url = opened(MAKRO)
    client.post(url + "/do/add-line", data=form(app))
    new = get(app, Line)[-1]
    assert new.number == 10 and "Some items have no name" in client.get(url).text
    client.post(url + "/do/remove-line", data=form(app) | {"arg": new.id})
    assert len(get(app, Line)) == 9
    client.post(url + "/do/add-line", data=form(app))
    assert get(app, Line)[-1].number == 11  # not used again


def test_confirm_lock_and_reopen(client, app, opened):
    url = opened(MAKRO)
    html = client.post(url + "/do/confirm", data=form(app, discount_mode="spread")).text
    assert "R-000001 is confirmed. 9 new items remembered" in html and 'id="review"' not in html
    assert edit(client, app, url, vendor="X").headers["hx-refresh"] == "true"
    assert get(app, Receipt)[0].vendor == "Makro"
    assert "Press Edit" in client.post(url + "/read").text
    assert upload(client, jpeg(), url=url + "/pages").status_code == 400
    assert 'id="review"' in client.post(url + "/reopen").text


def test_problem_needs_anyway(client, app, opened):
    url = opened(MAKRO | {"total": 1000}, readings=2)
    data = form(app, discount_mode="spread")
    client.post(url + "/do/confirm", data=data)
    assert get(app, Receipt)[0].status == "review"
    client.post(url + "/do/confirm", data=data | {"arg": "anyway"})
    assert get(app, Receipt)[0].status == "confirmed"


def test_corrected_vendor_name_stays(client, app, opened):
    url = opened(MAKRO)
    client.post(url + "/do/confirm", data=form(app, discount_mode="spread"))
    url = opened(MAKRO | {"doc_no": "2"}, 200)
    edit(client, app, url, vendor="Makro Rangsit")
    assert get(app, Receipt)[-1].vendor == "Makro Rangsit"


def test_deleted_receipt_is_remembered(client, app, opened):
    url = opened(MAKRO)
    client.post(url + "/do/confirm", data=form(app, discount_mode="spread"))
    client.post(url + "/delete")
    assert get(app, Receipt) == [] and len(get(app, DeletedReceipt)) == 1
    html = client.get(opened(MAKRO)).text
    assert "R-000001, which was confirmed and then deleted" in html
    assert "R-000001 has the same vendor and document number" in html


def test_by_hand(client, app):
    url = upload(client, jpeg()).json()["url"]
    app.state.jobs.run_all()
    html = client.post(url + "/by-hand").text
    assert 'id="review"' in html and "Add at least one item" in html


def test_find(client, app, opened):
    opened(MAKRO)
    opened(WEALIMEX | {"vendor": "Wealimex", "date": "2026-11-02", "doc_no": "7"}, 200)
    refs = lambda q: [x for x in ("R-000002", "R-000001") if x in client.get(q).text]
    assert refs("/?period=all") == ["R-000002", "R-000001"]
    assert refs("/?period=all&q=weali") == ["R-000002"] and refs("/?period=all&q=lotus+makro") == ["R-000001"]
    assert refs("/?period=custom&from=2026-10") == ["R-000001"] and refs("/?period=all&status=confirmed") == []
    assert "Nothing found" in client.get("/?period=all&q=zzz").text


def test_unknown_action(client, app, opened):
    assert client.post(opened(MAKRO) + "/do/nothing", data=form(app)).status_code == 404


def test_second_receipt_in_another_window(client, app, opened):
    """A form without fields of a line added elsewhere must not clear that line."""
    url = opened(MAKRO)
    data = form(app)
    client.post(url + "/do/add-line", data=data)
    client.post(url + "/edit", data=data, headers={"hx-request": "true"})
    assert len(get(app, Line)) == 10 and get(app, Line)[-1].qty == 1
