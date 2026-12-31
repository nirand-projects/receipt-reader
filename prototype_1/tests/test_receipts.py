import io
import json
import re

import cv2
import numpy as np
import pytest

from app.models import Page, Receipt


def jpeg(shade=240) -> bytes:
    img = np.full((800, 600, 3), (40, 60, 90), np.uint8)
    cv2.rectangle(img, (100, 100), (500, 700), (shade, shade, shade), -1)
    return cv2.imencode(".jpg", img)[1].tobytes()


def upload(client, *datas, url="/receipts"):
    return client.post(url, files=[("files", (f"p{i}.jpg", io.BytesIO(d), "image/jpeg")) for i, d in enumerate(datas)])


@pytest.fixture
def receipt(client, app):
    """A prepared receipt with 2 pages: its address."""
    url = upload(client, jpeg(240), jpeg(230)).json()["url"]
    app.state.jobs.run_all()
    return url


def rows(app, model=Page):
    with app.state.Session() as db:
        return db.query(model).order_by(model.position if model is Page else model.number).all()


def files(app):
    root = app.state.settings.data_dir / "receipts"
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def test_upload_and_prepare(client, app):
    r = upload(client, jpeg(), jpeg(230))
    assert r.status_code == 201
    url = r.json()["url"]
    assert "Straightening" in client.get(url).text and "hx-get" in client.get(url + "/pages").text
    app.state.jobs.run_all()
    html = client.get(url).text
    assert html.count("Looks good") == 2 and "hx-get" not in client.get(url + "/pages").text
    img = client.get(re.search(r'src="(/pages/[^"]+)"', html)[1])
    assert img.headers["content-type"] == "image/jpeg" and img.headers["cache-control"].startswith("private")
    h, w = cv2.imdecode(np.frombuffer(img.content, np.uint8), 1).shape[:2]
    assert abs(h / w - 1.5) < 0.05
    assert "R-000001" in client.get("/?period=all").text


def test_bad_file_rejects_the_whole_upload(client, app):
    r = upload(client, jpeg(), b"not a photo")
    assert r.status_code == 400 and "p1.jpg" in r.json()["error"]
    assert rows(app) == [] and files(app) == []


def test_damaged_photo_is_reported(client, app):
    big = cv2.imencode(".jpg", np.random.default_rng(0).integers(0, 255, (800, 600, 3), np.uint8))[1].tobytes()
    url = upload(client, big[: len(big) // 3]).json()["url"]
    app.state.jobs.run_all()
    assert "Failed" in client.get(url).text


def test_add_and_move_and_remove_page(client, app, receipt):
    a, b = [p.id for p in rows(app)]
    client.post(f"/pages/{b}/move", data={"step": -1})
    assert [p.id for p in rows(app)] == [b, a]
    assert upload(client, jpeg(220), url=receipt + "/pages").json()["url"] == receipt
    app.state.jobs.run_all()
    assert [p.id for p in rows(app)][:2] == [b, a] and len(rows(app)) == 3
    client.post(f"/pages/{b}/delete")
    assert len(rows(app)) == 2 and not any(b in f for f in files(app))


def test_turn(client, app, receipt):
    p = rows(app)[0]
    for _ in range(5):
        client.post(f"/pages/{p.id}/turn")
    q = rows(app)[0]
    assert q.turn == 90 and q.rev == p.rev + 5


def test_corners(client, app, receipt):
    p = rows(app)[0]
    assert client.get(f"/pages/{p.id}/corners").status_code == 200
    mine = [[.1, .1], [.9, .1], [.9, .5], [.1, .5]]
    client.post(f"/pages/{p.id}/corners", data={"corners": json.dumps(mine)})
    q = rows(app)[0]
    assert q.corners == mine and q.auto_corners == p.auto_corners
    assert "Set by hand" in client.get(receipt).text
    for bad in ("nonsense", "null", json.dumps([mine[0], mine[2], mine[1], mine[3]])):
        if bad != "null":
            assert "flash error" in client.post(f"/pages/{p.id}/corners", data={"corners": bad}).text
            assert rows(app)[0].corners == mine
    client.post(f"/pages/{p.id}/corners", data={"corners": json.dumps(p.auto_corners)})
    assert rows(app)[0].corners is None


def test_same_photo_is_pointed_out(client, app, receipt):
    url = upload(client, jpeg(240)).json()["url"]
    assert "already in R-000001" in client.get(url).text


def test_delete_removes_files_and_never_reuses_the_number(client, app, receipt):
    client.post(receipt + "/delete")
    assert rows(app, Receipt) == [] and rows(app) == [] and files(app) == []
    upload(client, jpeg())
    assert rows(app, Receipt)[0].ref == "R-000002"


def test_page_removed_before_it_was_prepared(client, app):
    upload(client, jpeg())
    client.post(f"/pages/{rows(app)[0].id}/delete")
    app.state.jobs.run_all()
    assert files(app) == []


@pytest.mark.parametrize("url", ["/receipts/x", "/pages/x/page.jpg", "/pages/x/corners"])
def test_unknown(client, url):
    assert client.get(url).status_code == 404
