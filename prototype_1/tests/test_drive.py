"""The PDF of a confirmed receipt to Google Drive."""

import httpx
import pymupdf
import pytest

from app.models import Export
from app.services import sheets
from tests.test_proof import add, confirmed  # noqa: F401
from tests.test_reading import get
from tests.test_receipts import jpeg
from tests.test_review import MAKRO, form, opened  # noqa: F401
from tests.test_sending import ready  # noqa: F401
from tests.test_sending import send as send_sheet

PATH = "/Receipt reader/Makro/2026-10/2026-10-16_Makro_4099_R-000001.pdf"


def send(client, app, url):
    client.post(url + "/send/drive")
    app.state.jobs.run_all()
    return client.get(url).text


def pdfs(fake):
    return {i: f for i, f in fake.files.items() if f["mimeType"] == "application/pdf"}


def again(client, app, url, **changes):
    client.post(url + "/reopen")
    assert "is confirmed" in client.post(url + "/do/confirm", data=form(app, **changes) | {"arg": "anyway"}).text
    return send(client, app, url)


def test_send(client, app, fake, ready):  # noqa: F811
    assert "Not in Drive" in client.get("/?period=all").text
    client.post(ready + "/send/drive")
    assert "Sending…" in client.get(ready + "/drive").text
    app.state.jobs.run_all()
    assert client.get(ready + "/drive").headers["hx-refresh"] == "true"
    html = client.get(ready).text
    assert fake.tree() == [PATH] and "Added to Receipt reader / Makro / 2026-10" in html
    (fid, f), = pdfs(fake).items()
    assert pymupdf.open(stream=f["content"], filetype="pdf").page_count == 1
    assert f"https://drive.google.com/file/d/{fid}/view" in html


def test_send_again_replaces_the_same_file(client, app, fake, ready):  # noqa: F811
    send(client, app, ready)
    add(client, app, ready, jpeg(210))
    assert "Changed since sent to Drive" in client.get("/?period=all").text
    assert "Updated in" in send(client, app, ready)
    (f,) = pdfs(fake).values()
    assert f["writes"] == 2 and pymupdf.open(stream=f["content"], filetype="pdf").page_count == 2
    assert fake.tree() == [PATH] and len(fake.files) == 4


def test_moves_when_vendor_or_date_changes(client, app, fake, ready):  # noqa: F811
    send(client, app, ready)
    again(client, app, ready, vendor="O'Neil \\ Sons", date="2026-11-02")
    assert fake.tree() == ["/Receipt reader/O'Neil - Sons/2026-11/2026-11-02_O'Neil - Sons_4099_R-000001.pdf"]


def test_folders_are_shared_and_may_be_renamed_and_moved(client, app, fake, ready, opened):  # noqa: F811
    send(client, app, ready)
    fake.files["mine"] = {"name": "Accounting", "parents": ["root"], "mimeType": "x/folder", "trashed": False}
    root = next(f for f in fake.files.values() if f["name"] == "Receipt reader")
    root |= {"name": "Bills", "parents": ["mine"]}
    other = opened(MAKRO | {"doc_no": "2"}, 200)
    client.post(other + "/do/confirm", data=form(app, discount_mode="spread") | {"arg": "anyway"})
    send(client, app, other)
    assert [p.rsplit("/", 1)[0] for p in fake.tree()] == ["/Accounting/Bills/Makro/2026-10"] * 2


@pytest.mark.parametrize("forget", [False, True])
def test_folder_lost_from_memory_or_in_the_bin(client, app, fake, ready, forget):  # noqa: F811
    from app.services import settings
    send(client, app, ready)
    if forget:  # found again by name
        with app.state.Session() as db:
            settings.put(db, "drive_folders", {})
        send(client, app, ready)
        assert len(fake.files) == 4
    else:  # everything thrown away: made again
        for f in fake.files.values():
            f["trashed"] = True
        assert "Added to" in send(client, app, ready)
        assert len(pdfs(fake)) == 2 and len([f for f in fake.files.values() if not f["trashed"]]) == 4


def test_answer_lost_after_the_upload(client, app, fake, ready):  # noqa: F811
    fake.lost = True
    html = send(client, app, ready)
    assert "Could not reach Google" in html and "Try again" in html and "Open in Google Drive" not in html
    fake.lost = False
    assert "Updated in" in send(client, app, ready) and fake.tree() == [PATH]


def test_link_goes_into_the_sheet(client, app, fake, ready):  # noqa: F811
    send_sheet(client, app, ready)
    assert {r["PDF link"] for r in fake.table()} == {""}
    html = send(client, app, ready)  # the sheet follows by itself
    fid, = pdfs(fake)
    link = f"https://drive.google.com/file/d/{fid}/view"
    assert {r["PDF link"] for r in fake.table()} == {link} and html.count("Up to date") == 2
    assert '<span class="tag ok">Sent</span>' in client.get("/?period=all").text and "R-000001" not in client.get("/?period=all&status=unsent").text
    jobs = len(fake.calls)
    send_sheet(client, app, ready)
    assert {r["PDF link"] for r in fake.table()} == {link} and len(fake.calls) > jobs


def test_sheet_with_open_changes_is_left_for_the_user(client, app, fake, ready):  # noqa: F811
    send_sheet(client, app, ready)
    again(client, app, ready, Lotus__net="50")
    assert {r["PDF link"] for r in fake.table()} == {""} and "Changed since sent" in client.get(ready).text


def test_link_cell():
    c = sheets.cell(sheets.Link("https://x"))
    assert c["userEnteredValue"] == {"stringValue": "https://x"} and c["userEnteredFormat"]["textFormat"]["link"]["uri"] == "https://x"
    assert "userEnteredFormat" not in sheets.cell("https://x")


def test_refused(client, app, fake, ready):  # noqa: F811
    fake.fail = httpx.Response(403, json={"error": {"message": "Google Drive API has not been used"}})
    assert "Google Drive API has not been used" in send(client, app, ready)
    fake.fail = None
    assert "Added to" in send(client, app, ready)


def test_not_possible(client, app, fake, confirmed):  # noqa: F811
    assert "Google is not connected" in client.post(confirmed + "/send/drive").text
    assert client.post(confirmed + "/send/elsewhere").status_code == 404 and get(app, Export) == []


def test_delete_leaves_drive_alone(client, app, fake, ready):  # noqa: F811
    send(client, app, ready)
    calls = len(fake.calls)
    assert "Google Drive stays there" in client.get(ready).text
    client.post(ready + "/delete")
    assert fake.tree() == [PATH] and len(fake.calls) == calls
