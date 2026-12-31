import json
import re
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services import login


class FakeGoogle:
    """The parts of Google's token and Sheets APIs the app uses, applied to in-memory tabs."""

    def __init__(self):
        self.tabs = {"Sheet1": {"id": 0, "rows": [["mine"]], "size": [1000, 26]}}
        self.calls: list[httpx.Request] = []
        self.fail: httpx.Response | None = None
        self.token_error: dict | None = None
        self.expires_in = 3600
        self.files: dict[str, dict] = {}  # Drive: ID -> name, parents, trashed, content ...
        self.lost = False  # True: an upload arrives, but its answer does not
        self.answers: list = []  # the AI's: a dict (the JSON it returns), a str (raw text) or an httpx.Response
        self.asked: list[dict] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.host == "openrouter.ai":
            return self.ai(req)
        self.calls.append(req)
        if req.url.host == "oauth2.googleapis.com":
            if self.token_error:
                return httpx.Response(400, json=self.token_error)
            return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt", "expires_in": self.expires_in,
                                             "scope": "https://www.googleapis.com/auth/drive.file"})
        if self.fail:
            return self.fail
        assert req.headers["authorization"] == "Bearer at"
        path = req.url.raw_path.decode().split("?")[0]
        if "/drive/v3/files" in path:
            return self.drive(req, path)
        if path.endswith(":batchUpdate"):
            return httpx.Response(200, json={"replies": [self.apply(r) for r in json.loads(req.content)["requests"]]})
        if m := re.search(r"/values/(.+)$", path):
            rows = [list(r) for r in self.tabs[unquote(m[1]).strip("'")]["rows"]]
            for r in rows:  # like Google: no trailing empty cells / rows
                while r and r[-1] == "":
                    r.pop()
            while rows and not rows[-1]:
                rows.pop()
            return httpx.Response(200, json={"values": rows} if rows else {})
        return httpx.Response(200, json={"properties": {"title": "My expenses"}, "sheets": [
            {"properties": self.props(n)} for n in self.tabs]})

    def drive(self, req, path):
        q, fid = req.url.params, path.split("/files")[1].strip("/")
        if fid == "generateIds":
            return httpx.Response(200, json={"ids": [f"file{len(self.calls)}"]})
        if req.method == "PUT":  # the content, to the address given out below
            f = self.files.setdefault(fid, {"trashed": False}) | json.loads(q["meta"])
            self.files[fid] = f | {"content": req.content, "writes": f.get("writes", 0) + 1}
            if self.lost:
                raise httpx.ReadTimeout("late")
            return httpx.Response(200, json={"id": fid})
        if fid and (fid not in self.files):
            return httpx.Response(404, json={"error": {"message": f"File not found: {fid}."}})
        if req.method == "GET" and fid:
            return httpx.Response(200, json={"id": fid} | {k: v for k, v in self.files[fid].items() if k != "content"})
        if req.method == "GET":
            m = re.fullmatch(r"name = '(.*)' and '(.*)' in parents and mimeType = '(.*)' and trashed = false", q["q"])
            name = re.sub(r"\\\\(.)", r"\\1", m[1])
            return httpx.Response(200, json={"files": [{"id": i} for i, f in self.files.items() if not f["trashed"] and (
                f["name"], f["parents"], f["mimeType"]) == (name, [m[2]], m[3])]})
        body = json.loads(req.content)
        if path.startswith("/upload/"):
            assert q["uploadType"] == "resumable" and req.headers["x-upload-content-type"] == "application/pdf"
            url = httpx.URL("https://www.googleapis.com/upload/drive/v3/files/" + (fid or body.pop("id")), params={"meta": json.dumps(body)})
            return httpx.Response(200, headers={"location": str(url)})
        if req.method == "POST":
            fid = f"folder{len(self.files)}"
            self.files[fid] = body | {"trashed": False}
        else:
            f = self.files[fid]
            f |= body
            if "addParents" in q:
                f["parents"] = [p for p in f["parents"] if p not in q["removeParents"].split(",")] + [q["addParents"]]
        return httpx.Response(200, json={"id": fid})

    def tree(self) -> list[str]:
        """Paths of all files that are not folders."""
        def path(i):
            return "" if i == "root" else f"{path(self.files[i]['parents'][0])}/{self.files[i]['name']}"
        return sorted(path(i) for i, f in self.files.items() if "folder" not in f["mimeType"])

    def ai(self, req):
        self.asked.append(json.loads(req.content))
        a = self.answers.pop(0)
        if isinstance(a, httpx.Response):
            return a
        text = a if isinstance(a, str) else json.dumps(a)
        return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001}})

    def props(self, name):
        t = self.tabs[name]
        return {"sheetId": t["id"], "title": name, "gridProperties": {"rowCount": t["size"][0], "columnCount": t["size"][1]}}

    def apply(self, r: dict) -> dict:
        (kind, body), = r.items()
        if kind == "addSheet":
            name = body["properties"]["title"]
            self.tabs[name] = {"id": 7, "rows": [], "size": [1000, 26]}
            return {"addSheet": {"properties": self.props(name)}}
        sheet_id = body["start"]["sheetId"] if kind == "updateCells" else body["sheetId"]
        t = next(t for t in self.tabs.values() if t["id"] == sheet_id)
        if kind == "appendDimension":
            t["size"][body["dimension"] == "COLUMNS"] += body["length"]
        else:
            assert kind == "updateCells", f"unexpected request {kind}"
            i, j = body["start"]["rowIndex"], body["start"]["columnIndex"]
            assert i < t["size"][0] and j < t["size"][1], "outside the grid"
            while len(t["rows"]) <= i:
                t["rows"].append([])
            row = t["rows"][i]
            row += [""] * (j + 1 - len(row))
            row[j] = next(iter(body["rows"][0]["values"][0].get("userEnteredValue", {"": ""}).values()))
        return {}

    def table(self, name="transaction") -> list[dict]:
        head, *rows = self.tabs[name]["rows"]
        return [dict(zip(head, r + [""] * (len(head) - len(r)))) for r in rows]


@pytest.fixture
def fake():
    return FakeGoogle()


@pytest.fixture
def app(tmp_path, fake):
    a = create_app(Settings(data_dir=tmp_path / "data", secret_key="test", start_worker=False, ai_api_key="k",
                            google_client_id="cid", google_client_secret="sec",
                            http_transport=httpx.MockTransport(fake)))
    a.state.jobs.ai.pause = 0
    return a


PASSWORD = "correct horse"
login.SCRYPT = {"n": 2, "r": 1, "p": 1}  # the real one is slow on purpose


def sign_in(app, client) -> None:
    with app.state.Session() as db:
        a = login.account(db) or login.create(db, "Owner", PASSWORD, PASSWORD)
        client.cookies.set(login.COOKIE, login.start(db, a))


@pytest.fixture
def client(app):
    """A signed-in browser."""
    with TestClient(app, base_url="http://127.0.0.1:8010") as c:
        sign_in(app, c)
        yield c
