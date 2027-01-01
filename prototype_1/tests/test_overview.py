"""The first page: period, vendor, total. And the exports."""

import csv
import io
from datetime import UTC, date, datetime

import pymupdf
import pytest

from app.models import Page, Receipt
from app.services import overview
from app.services.overview import Period
from tests.test_google import connect
from tests.test_proof import add, pdf
from tests.test_reading import get
from tests.test_receipts import jpeg, upload
from tests.test_review import MAKRO, WEALIMEX, form, opened  # noqa: F401

TODAY = date(2027, 2, 15)


@pytest.mark.parametrize("args,start,end,text", [
    (("1", "", ""), "2027-02", "2027-02", "Feb 2027"),
    (("2", "", ""), "2027-01", "2027-02", "Jan 2027 – Feb 2027"),
    (("4", "", ""), "2026-11", "2027-02", "Nov 2026 – Feb 2027"),
    (("custom", "2026-01", "2026-04"), "2026-01", "2026-04", "Jan 2026 – Apr 2026"),
    (("custom", "2026-04", "2026-01"), "2026-01", "2026-04", "Jan 2026 – Apr 2026"),
    (("custom", "2026-04", ""), "2026-04", "2026-04", "Apr 2026"),
    (("custom", "", "nonsense"), "2027-01", "2027-02", "Jan 2027 – Feb 2027"),
    (("custom", "2026-13", "2026-12"), "2026-12", "2026-12", "Dec 2026"),
    (("all", "", ""), "", "", "All time"),
    (("junk", "2026-01", ""), "2027-02", "2027-02", "Feb 2027"),
])
def test_periods(args, start, end, text):
    p = Period.read(*args, today=TODAY)
    assert (p.start, p.end, p.text) == (start, end, text)


def test_months():
    assert Period.read("4", "", "", TODAY).months == ["2027-02", "2027-01", "2026-12", "2026-11"]


def test_month_of_an_undated_receipt_is_local():
    t = datetime(2026, 12, 31, 23, 30)
    assert overview.month_of(Receipt(created_at=t)) == t.replace(tzinfo=UTC).astimezone().strftime("%Y-%m")


@pytest.fixture
def three(client, app, opened):  # noqa: F811
    """R-1 Makro 1007.50 in October, R-2 เวลิเม็กซ์ 524.26 in November (both confirmed), R-3 Makro in November, to review."""
    urls = [opened(MAKRO)]
    client.post(urls[0] + "/do/confirm", data=form(app, discount_mode="spread"))
    urls.append(opened(WEALIMEX | {"vendor": "เวลิเม็กซ์", "tax_id": "", "date": "2026-11-02", "doc_no": "00012"}, 200))
    client.post(urls[1] + "/do/confirm", data=form(app) | {"arg": "anyway"})
    urls.append(opened(MAKRO | {"date": "2026-11-05", "doc_no": "9"}, 220))
    assert [r.status for r in get(app, Receipt)] == ["confirmed", "confirmed", "review"]
    return urls


OCT, NOV, BOTH = (f"period=custom&from={a}&to={b}" for a, b in (("2026-10", "2026-10"), ("2026-11", "2026-11"), ("2026-10", "2026-11")))


def big(html):
    return html.split('class="big num">฿')[1].split("<")[0]


def shown(html):
    listed = html.split('<ul class="list"')[1]
    return sorted((x for x in ("R-000001", "R-000002", "R-000003") if x in listed), key=listed.index)


def test_total_and_list(client, three):
    page = lambda q: client.get("/?" + q).text
    html = page(BOTH)
    assert big(html) == "1,531.76" and shown(html) == ["R-000003", "R-000002", "R-000001"]
    assert "<dt>Nov 2026</dt><dd class=\"num\">524.26</dd><dt>Oct 2026</dt><dd class=\"num\">1,007.50</dd>" in html
    assert "1 receipt is not confirmed yet, and not counted" in html and "2 receipts</small>" in html
    html = page(OCT)
    assert big(html) == "1,007.50" and shown(html) == ["R-000001"] and "not counted" not in html
    assert "2 more expenses dated outside Oct 2026, 1 of them not confirmed." in html
    assert 'href="/?period=all#list"' in html and "dated outside" not in page(BOTH) + page("period=all")
    html = page(OCT + "&vendor=Makro&q=makro")  # the same vendor and search, in other months
    assert "1 more expense dated outside Oct 2026, 1 of them not confirmed." in html and "period=all&amp;vendor=Makro&amp;q=makro#list" in html
    assert "dated outside" not in page(OCT + "&q=nothing")
    assert "1 more expense dated outside" in page(OCT + "&status=unsent") and "1 more expense dated outside" in page(OCT + "&status=review")
    assert big(page(NOV + "&vendor=Makro")) == "0.00" and shown(page(NOV + "&vendor=Makro")) == ["R-000003"]
    assert big(page("period=all&vendor=Makro")) == "1,007.50"
    assert big(page(BOTH + "&q=lotus")) == "1,531.76"  # searching does not change the total
    assert shown(page("period=all&status=open")) == ["R-000003"]
    assert "Total expense" in page("") and "Total expense" in page("period=1&vendor=gone")


def test_sort_by_vendor(client, three):
    assert shown(client.get("/?period=all&sort=vendor").text) == ["R-000003", "R-000001", "R-000002"]
    assert sorted(["เวลา", "กาแฟ", "แม็คโคร", "ฟ้า", "Makro", "โลตัส"], key=overview._thai) == ["Makro", "กาแฟ", "ฟ้า", "แม็คโคร", "โลตัส", "เวลา"]


def test_nothing_yet(client):
    html = client.get("/").text
    assert "Total expense" not in html and "No receipts yet" in html


def read_csv(r):
    assert r.content.startswith(b"\xef\xbb\xbf") and b"\r\n" in r.content
    return list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"), newline="")))


def test_csv(client, app, three):
    r = client.get("/export.csv?" + BOTH)
    assert r.headers["content-type"].startswith("text/csv") and "receipts_2026-10_2026-11.csv" in r.headers["content-disposition"]
    rows = read_csv(r)
    assert len(rows) == 11 and round(sum(float(x["Net amount"]) for x in rows), 2) == 1531.76  # = the big total
    x = rows[0]
    assert (x["Line ID"], x["Date"], x["Vendor"], x["Document no."], x["Category"], x["Qty"]) == (
        "R-000001-01", "2026-10-16", "Makro", '="4099"', "ขนม", "1")
    assert rows[-1]["Vendor"] == "เวลิเม็กซ์" and rows[-1]["Document no."] == '="00012"'
    r = client.get("/export.csv", params={"period": "all", "vendor": "เวลิเม็กซ์"})
    assert {x["Receipt ID"] for x in read_csv(r)} == {"R-000002"} and "receipts_all_%E0%B9%80" in r.headers["content-disposition"]


def test_csv_same_rows_as_the_sheet(client, app, fake, three):
    connect(client)
    client.post(three[0] + "/send/sheet")
    app.state.jobs.run_all()
    ours, sheet = read_csv(client.get("/export.csv?" + OCT)), fake.table()
    assert list(ours[0]) == list(sheet[0]) and ours[0]["Sent at"]
    for k in ("Line ID", "Description", "Category", "Type"):
        assert [x[k] for x in ours] == [x[k] for x in sheet]
    assert [float(x["Net amount"]) for x in ours] == [x["Net amount"] for x in sheet]


@pytest.mark.parametrize("value,out", [("=1+1", "'=1+1"), ("-5 baht", "'-5 baht"), ("กาแฟ = ดี", "กาแฟ = ดี"), (None, "")])
def test_no_formulas(value, out):
    assert overview._text(value) == out


@pytest.mark.parametrize("value,out", [("409901063249", '="409901063249"'), ("10-12", '="10-12"'), ("1E5", '="1E5"'), ("INV-7", "INV-7"),
                                       ('1"&A1', '1"&A1'), ('1"2', '="1""2"'), ("=A1", "'=A1"), ("", ""), (None, "")])
def test_document_numbers(value, out):
    assert overview._doc_no(value) == out


def test_one_pdf(client, app, three):
    add(client, app, three[0], pdf("slip of makro"))
    r = client.get("/export.pdf?" + BOTH)
    assert r.headers["content-type"] == "application/pdf" and "receipts_2026-10_2026-11.pdf" in r.headers["content-disposition"]
    d = pymupdf.open(stream=r.content, filetype="pdf")
    assert d.page_count == 3 and "slip of makro" in d[1].get_text()
    assert [(t[1], t[2]) for t in d.get_toc()] == [("2026-10-16 Makro R-000001", 1), ("2026-11-02 เวลิเม็กซ์ R-000002", 3)]
    assert list((app.state.settings.data_dir / "exports").iterdir()) == []


def test_export_problems(client, app, three):
    assert "no confirmed receipts" in client.get("/export.pdf?period=custom&from=2020-01").text
    assert "no confirmed receipts" in client.get("/export.csv?period=custom&from=2020-01").text
    assert client.get("/export.exe?period=all").status_code == 404
    with app.state.Session() as db:
        db.query(Page).filter(Page.receipt_id == three[1].split("/")[-1]).update({"status": "failed"})
        db.commit()
    assert "R-000002: Remove the file that failed first" in client.get("/export.pdf?" + BOTH).text


def test_new_upload_is_in_this_month(client):
    upload(client, jpeg())
    assert shown(client.get("/").text) == ["R-000001"]
