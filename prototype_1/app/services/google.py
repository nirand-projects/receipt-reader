"""Google sign-in for the one user, and authorised requests.

Uses Google's picker for desktop apps: one browser visit signs in AND lets the
user choose the spreadsheet (`trigger_onepick`). The only permission is
`drive.file`, i.e. files this app created or the user picked for it.
Google sends the browser back to 127.0.0.1, so it has to be done on the PC.
https://developers.google.com/workspace/drive/picker/guides/overview-desktop

The tokens are in <data dir>/google_token.json, never in the database or in git.
"""

import base64
import hashlib
import json
import os
import secrets
import threading
import time
from urllib.parse import urlencode

import httpx

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/drive.file"
SHEET_MIME = "application/vnd.google-apps.spreadsheet"
STATE_SECONDS = 900


class GoogleError(Exception):
    """A problem to show to the user as it is."""

    for_user = True  # app.jobs shows the message without the class name


class Google:
    def __init__(self, settings):
        self.settings = settings
        self.token_file = settings.data_dir / "google_token.json"
        self.http = httpx.Client(timeout=30, transport=settings.http_transport)
        self._lock = threading.Lock()  # web requests and the job thread share the token
        self._pending: dict[str, tuple[str, float]] = {}  # state -> (PKCE verifier, started)

    # ── sign-in ────────────────────────────────────────────────────────

    @property
    def configured(self) -> bool:
        return bool(self.settings.google_client_id and self.settings.google_client_secret)

    @property
    def connected(self) -> bool:
        return self.token_file.exists()

    def start_url(self) -> str:
        if not self.configured:
            raise GoogleError("Google is not set up yet: add the client ID and secret to .env and restart the app.")
        now = time.time()
        self._pending = {s: p for s, p in self._pending.items() if now - p[1] < STATE_SECONDS}
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        self._pending[state] = (verifier, now)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return AUTH_URL + "?" + urlencode({
            "client_id": self.settings.google_client_id, "redirect_uri": self.settings.google_redirect_uri,
            "response_type": "code", "scope": SCOPE, "access_type": "offline", "prompt": "consent",
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            "trigger_onepick": "true", "mimetypes": SHEET_MIME})

    def finish(self, state: str, code: str) -> None:
        """Exchange the code Google sent back for tokens and store them."""
        verifier, started = self._pending.pop(state, ("", 0.0))
        if not verifier or time.time() - started > STATE_SECONDS:
            raise GoogleError("This Google sign-in was not started here or is too old. Please connect again.")
        got = self._token_request({"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                                   "redirect_uri": self.settings.google_redirect_uri})
        if SCOPE not in got.get("scope", SCOPE).split():
            raise GoogleError("Google did not give access to the file. Please connect again and allow it.")
        if not got.get("refresh_token"):
            raise GoogleError("Google did not return a lasting sign-in. Please connect again.")
        with self._lock:
            self._save(got, got["refresh_token"])

    def disconnect(self) -> None:
        with self._lock:
            self.token_file.unlink(missing_ok=True)

    # ── tokens ─────────────────────────────────────────────────────────

    def _token_request(self, data: dict) -> dict:
        data |= {"client_id": self.settings.google_client_id, "client_secret": self.settings.google_client_secret}
        try:
            r = self.http.post(TOKEN_URL, data=data)
        except httpx.HTTPError as e:
            raise GoogleError(f"Could not reach Google ({type(e).__name__}).") from e
        if r.is_success:
            return r.json()
        try:
            err = r.json()
        except ValueError:
            err = {}
        if err.get("error") == "invalid_grant":
            raise GoogleError("The Google sign-in has expired or was withdrawn. Please connect again in Settings.")
        raise GoogleError(f"Google sign-in failed: {err.get('error_description') or err.get('error') or r.status_code}")

    def _save(self, got: dict, refresh_token: str) -> None:
        tmp = self.token_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"access_token": got["access_token"], "refresh_token": refresh_token,
                                   "expires_at": time.time() + int(got.get("expires_in", 3600))}), encoding="utf-8")
        os.replace(tmp, self.token_file)

    def _access_token(self) -> str:
        with self._lock:
            if not self.token_file.exists():
                raise GoogleError("Google is not connected. Connect it in Settings on the PC.")
            t = json.loads(self.token_file.read_text(encoding="utf-8"))
            if t["expires_at"] > time.time() + 60:
                return t["access_token"]
            got = self._token_request({"grant_type": "refresh_token", "refresh_token": t["refresh_token"]})
            self._save(got, got.get("refresh_token") or t["refresh_token"])
            return got["access_token"]

    # ── API calls ──────────────────────────────────────────────────────

    def call(self, method: str, url: str, **kw) -> dict:
        return self.request(method, url, **kw).json()

    def request(self, method: str, url: str, ok: tuple[int, ...] = (), headers: dict | None = None, **kw) -> httpx.Response:
        """ok: error statuses the caller handles itself."""
        try:
            r = self.http.request(method, url, headers={"Authorization": f"Bearer {self._access_token()}"} | (headers or {}), **kw)
        except httpx.HTTPError as e:
            raise GoogleError(f"Could not reach Google ({type(e).__name__}).") from e
        if r.is_success or r.status_code in ok:
            return r
        try:
            msg = r.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            msg = r.reason_phrase
        if r.status_code == 404 and url.startswith("https://sheets."):
            msg = "the spreadsheet was not found, or this app has no access to it. Choose it again in Settings."
        raise GoogleError(f"Google error {r.status_code}: {msg}")
