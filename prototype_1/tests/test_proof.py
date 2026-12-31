"""Proof of payment and the compiled PDF."""

import io

import pymupdf
import pytest

from app.models import DeletedReceipt, Page, Receipt
from app.services import compiled
from tests.test_reading import get
from tests.test_receipts import files, jpeg, upload
from tests.test_review import MAKRO, form, opened  # noqa: F401


def pdf(*texts, size=(300, 500), **save) -> bytes:
    with pymupdf.open() as d:
        for t in texts:
            d.new_page(width=size[0], height=size[1]).insert_text((40, 60), t)
        return d.tobytes(**save)


def add(client, app, url, *datas, name="slip"):
    r = client.post(url + "/proofs", files=[("files", (name, io.BytesIO(d), "x/y")) for d in datas])
    app.state.jobs.run_all()
    return r


@pytest.fixture
def confirmed(client, app, opened):  # noqa: F811
    url = opened(MAKRO)
    client.post(url + "/do/confirm", data=form(app, discount_mode="spread"))
    assert get(app, Receipt)[0].status == "confirmed"
    return url


def compiled_pdf(client, url):
    r = client.get(url + "/receipt.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    return r, pymupdf.open(stream=r.content, filetype="pdf")


def test_pdf_has_receipt_then_proof(client, app, confirmed):
    assert add(client, app, confirmed, jpeg(210), pdf("page one", "page two")).status_code == 201
    r, d = compiled_pdf(client, confirmed)
    assert d.page_count == 4 and "page one" in d[2].get_text() and "page two" in d[3].get_text()
    assert [tuple(map(round, p.rect[2:])) for p in d] == [(595, 842), (595, 842), (300, 500), (300, 500)]
    assert len(d[0].get_images()) == 1 and d.metadata["title"] == "2026-10-16_Makro_4099_R-000001"
    assert "2026-10-16_Makro_4099_R-000001.pdf" in r.headers["content-disposition"]
    assert r.headers["cache-control"].startswith("private")


def test_pdf_follows_changes_and_keeps_one_file(client, app, confirmed):
    def stored():
        return [f for f in files(app) if "/pdf/" in f]
    assert compiled_pdf(client, confirmed)[1].page_count == 1
    first = stored()
    compiled_pdf(client, confirmed)
    assert stored() == first
    add(client, app, confirmed, jpeg(210))
    assert compiled_pdf(client, confirmed)[1].page_count == 2
    second = stored()
    assert len(second) == 1 and second != first
    client.post(f"/pages/{get(app, Receipt) and proofs(app)[0].id}/turn")
    compiled_pdf(client, confirmed)
    assert len(stored()) == 1 and stored() != second


def proofs(app):
    return sorted((p for p in get(app, Page) if p.kind == "proof"), key=lambda p: p.position)


def test_photo_is_not_cropped_unless_asked(client, app, confirmed):
    add(client, app, confirmed, jpeg(210))
    (p,) = proofs(app)
    assert p.corners == [[0, 0], [1, 0], [1, 1], [0, 1]] and p.auto_corners != p.corners and not p.needs_check
    import json
    client.post(f"/pages/{p.id}/corners", data={"corners": json.dumps(p.auto_corners)})
    assert proofs(app)[0].corners is None and proofs(app)[0].rev == p.rev + 1


def test_proof_is_not_part_of_the_receipt(client, app, fake, opened):  # noqa: F811
    url = opened(MAKRO)
    add(client, app, url, jpeg(210))
    html = client.get(url).text
    assert "Pages (1)" in html and "changed after reading" not in html
    fake.answers.append(MAKRO)
    client.post(url + "/read")
    app.state.jobs.run_all()
    assert len(fake.asked[-1]["messages"][0]["content"]) == 2  # prompt and one page


def test_after_confirming_only_the_proof_can_change(client, app, confirmed):
    add(client, app, confirmed, jpeg(210), jpeg(200))
    page = next(p for p in get(app, Page) if p.kind == "receipt")
    a, b = proofs(app)
    assert "Press Edit" in client.post(f"/pages/{page.id}/turn").text
    client.post(f"/pages/{b.id}/move", data={"step": "-1"})
    assert [p.id for p in proofs(app)] == [b.id, a.id]
    client.post(f"/pages/{b.id}/delete")
    assert [p.id for p in proofs(app)] == [a.id] and get(app, Receipt)[0].status == "confirmed"


def test_bad_files(client, app, confirmed):
    locked = pdf("x", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="1", owner_pw="2")
    for data, why in ((locked, "has a password"), (b"%PDF-1.7 rubbish", "damaged"), (b"hello", "not a photo"),
                      (pdf(*["x"] * 21), "at most 20")):
        r = add(client, app, confirmed, jpeg(210), data)
        assert r.status_code == 400 and why in r.json()["error"], r.text
    assert proofs(app) == [] and len([f for f in files(app) if "original" in f]) == 1
    assert upload(client, pdf("x")).status_code == 400  # a receipt itself must be a photo


def test_pdf_proof_stays_as_it_is(client, app, confirmed):
    add(client, app, confirmed, pdf("x"))
    (p,) = proofs(app)
    assert client.get(f"/pages/{p.id}/page.jpg").status_code == 200
    assert "kept as it is" in client.post(f"/pages/{p.id}/turn").text
    assert client.get(f"/pages/{p.id}/corners").status_code == 404


def test_no_pdf_before_confirming_or_while_preparing(client, app, opened):  # noqa: F811
    url = opened(MAKRO)
    assert "Confirm the receipt first" in client.get(url + "/receipt.pdf").text
    client.post(url + "/do/confirm", data=form(app, discount_mode="spread"))
    client.post(url + "/proofs", files=[("files", ("s", io.BytesIO(jpeg(210)), "x/y"))])
    html = client.get(url).text
    assert "still being prepared" in html and "Open PDF" not in html
    assert "still being prepared" in client.get(url + "/receipt.pdf").text
    assert "Preparing" in client.get(url + "/proofs").text
    app.state.jobs.run_all()
    assert client.get(url + "/proofs").headers["hx-refresh"] == "true" and "Open PDF" in client.get(url).text


def test_one_slip_for_two_receipts(client, app, confirmed, opened):  # noqa: F811
    add(client, app, confirmed, jpeg(210))
    other = opened(MAKRO | {"doc_no": "2"}, 200)
    add(client, app, other, jpeg(210))
    assert "The same file is also in R-000001" in client.get(other).text


def test_list_shows_missing_proof(client, app, confirmed):
    assert "R-000001" in client.get("/?period=all&status=noproof").text
    add(client, app, confirmed, jpeg(210))
    assert "R-000001" not in client.get("/?period=all&status=noproof").text


def test_delete_removes_all_files(client, app, confirmed):
    add(client, app, confirmed, jpeg(210), pdf("x"))
    compiled_pdf(client, confirmed)
    client.post(confirmed + "/delete")
    assert files(app) == [] and get(app, Page) == [] and len(get(app, DeletedReceipt)[0].hashes) == 1


@pytest.mark.parametrize("vendor,doc,name", [
    ("สุรพล ไฟน์เนสท์", "INV/12:3", "2026-01-02_สุรพล ไฟน์เนสท์_INV-12-3_R-000007.pdf"),
    ("A\\B<c>?.", None, "2026-01-02_A-B-c_R-000007.pdf"), ("x" * 99, "", f"2026-01-02_{'x' * 60}_R-000007.pdf")])
def test_file_name(vendor, doc, name):
    import datetime as dt
    assert compiled.file_name(Receipt(number=7, vendor=vendor, doc_no=doc, date=dt.date(2026, 1, 2))) == name


def test_thai_file_name_is_sent(client, app, opened):  # noqa: F811
    url = opened(MAKRO | {"vendor": "สุรพล"})
    client.post(url + "/do/confirm", data=form(app, discount_mode="spread"))
    assert "filename*=utf-8''2026-10-16_%E0" in client.get(url + "/receipt.pdf").headers["content-disposition"]
