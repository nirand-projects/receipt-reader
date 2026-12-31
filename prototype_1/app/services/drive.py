"""Put a receipt's PDF into the user's Google Drive: <ROOT>/<Vendor>/<YYYY-MM>/<file>.pdf

Rules (_note/design.md, "Google Drive"):
- a file gets its Drive ID before it is uploaded (`reserve`), so an upload whose answer was lost is
  found again instead of being made twice;
- sending again replaces the content of the same file, and renames or moves it when needed;
- folders are remembered by ID, so the user may rename or move them;
- nothing is ever deleted. The permission `drive.file` shows the app only what it made itself.
"""

from collections.abc import Callable
from pathlib import Path

from app.services.google import Google, GoogleError

FILES = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
PDF_MIME = "application/pdf"
ROOT = "Receipt reader"


def link(file_id: str) -> str:
    return f"https://drive.google.com/file/d/{file_id}/view"


def folder_link(folder_id: str) -> str:
    return f"https://drive.google.com/drive/folders/{folder_id}"


def lookup(g: Google, file_id: str) -> dict | None:
    """None when it does not exist (any more) or is in the bin."""
    r = g.request("GET", f"{FILES}/{file_id}", ok=(404,), params={"fields": "id,name,parents,trashed"})
    return None if r.status_code == 404 or r.json().get("trashed") else r.json()


def _quoted(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _folder(g: Google, name: str, parent: str, known: str | None) -> str:
    if known and lookup(g, known):
        return known
    q = f"name = {_quoted(name)} and {_quoted(parent)} in parents and mimeType = '{FOLDER_MIME}' and trashed = false"
    if found := g.call("GET", FILES, params={"q": q, "fields": "files(id)", "orderBy": "createdTime"}).get("files"):
        return found[0]["id"]
    return g.call("POST", FILES, params={"fields": "id"}, json={"name": name, "mimeType": FOLDER_MIME, "parents": [parent]})["id"]


def folders(g: Google, names: list[str], cache: dict[str, str]) -> str:
    """The ID of the innermost folder; makes what is missing. `cache`: path -> ID, brought up to date."""
    parent, path = "root", ""
    for name in [ROOT, *names]:
        path = f"{path}/{name}"
        parent = cache[path] = _folder(g, name, parent, cache.get(path))
    return parent


def _send_bytes(g: Google, method: str, url: str, meta: dict, data: bytes) -> None:
    """A resumable upload with the whole file in one piece (other kinds are limited to 5 MB)."""
    r = g.request(method, url, params={"uploadType": "resumable", "fields": "id"}, json=meta,
                  headers={"X-Upload-Content-Type": PDF_MIME, "X-Upload-Content-Length": str(len(data))})
    if not (session := r.headers.get("location")):
        raise GoogleError("Google did not accept the upload. Please try again.")
    g.request("PUT", session, content=data, headers={"Content-Type": PDF_MIME}, timeout=180)


def put(g: Google, file_id: str | None, folder: str, name: str, pdf: Path, reserve: Callable[[str], None]) -> str:
    """Create the file, or bring the existing one up to date. Returns "added" or "updated".

    file_id: from the last time. reserve(id) is called before a new file is made, to store its ID.
    """
    data = pdf.read_bytes()
    there = lookup(g, file_id) if file_id else None
    if there is None:
        new = g.call("GET", f"{FILES}/generateIds", params={"count": 1, "space": "drive", "type": "files"})["ids"][0]
        reserve(new)
        _send_bytes(g, "POST", UPLOAD, {"id": new, "name": name, "mimeType": PDF_MIME, "parents": [folder]}, data)
        return "added"
    parents = there.get("parents", [])
    if there["name"] != name or folder not in parents:
        move = {} if folder in parents else {"addParents": folder, "removeParents": ",".join(parents)}
        g.call("PATCH", f"{FILES}/{file_id}", params={"fields": "id"} | {k: v for k, v in move.items() if v}, json={"name": name})
    _send_bytes(g, "PATCH", f"{UPLOAD}/{file_id}", {}, data)
    return "updated"
