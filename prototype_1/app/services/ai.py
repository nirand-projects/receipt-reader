"""Calls to the AI: an OpenAI-compatible chat API with images (OpenRouter by default)."""

import base64
import logging
import time
from dataclasses import dataclass, field

import httpx

from app.pipeline import extract

log = logging.getLogger("app.ai")

ATTEMPTS = 3
MAX_TOKENS = 12_000
MAX_TOKENS_CAP = 32_000


class AiError(Exception):
    """A problem to show to the user as it is."""

    for_user = True


class _Again(Exception):
    """Worth another attempt."""


@dataclass
class Result:
    parsed: dict | None = None
    raw: str | None = None
    error: str | None = None
    attempts: int = 0
    seconds: float = 0
    usage: dict = field(default_factory=dict)  # summed over the attempts, as every one is paid


class Ai:
    def __init__(self, settings):
        self.settings = settings
        self.http = httpx.Client(timeout=httpx.Timeout(180, connect=15), transport=settings.http_transport)
        self.pause = 2.0  # seconds x attempt; tests set 0

    def ask(self, prompt: str, images: list[bytes], effort: str | None = None) -> Result:
        """One request, with retries. Never raises: a failure is in `error`."""
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b).decode()}}
            for b in images]
        out, budget, t0 = Result(), MAX_TOKENS, time.monotonic()
        for attempt in range(1, ATTEMPTS + 1):
            out.attempts = attempt
            try:
                finish = self._send(content, budget, effort or self.settings.ai_effort, out)
                if finish == "length":
                    budget = MAX_TOKENS_CAP
                    raise _Again("the answer was too long and got cut off")
                out.parsed, out.error = extract.parse_json(out.raw), None
                break
            except AiError as e:
                out.error = str(e)
                break
            except (_Again, ValueError) as e:  # ValueError: not the JSON asked for
                out.error = f"The AI could not read the receipt: {e}"[:900]
                log.warning("AI attempt %s: %s", attempt, e)
                if attempt < ATTEMPTS:
                    time.sleep(self.pause * attempt)
        out.seconds = round(time.monotonic() - t0, 1)
        return out

    def _send(self, content: list, max_tokens: int, effort: str, out: Result) -> str | None:
        s = self.settings
        body = {"model": s.ai_model, "messages": [{"role": "user", "content": content}], "temperature": 0,
                "max_tokens": max_tokens, "response_format": {"type": "json_object"}}
        if "openrouter.ai" in s.ai_base_url:
            body["reasoning"] = {"effort": effort}
            body["usage"] = {"include": True}
            if s.ai_private:
                body["provider"] = {"data_collection": "deny"}
        try:
            r = self.http.post(f"{s.ai_base_url}/chat/completions", json=body,
                               headers={"Authorization": f"Bearer {s.ai_api_key}"})
        except httpx.HTTPError as e:
            raise _Again(f"no connection to the AI service ({type(e).__name__})") from e
        try:
            j = r.json()
        except ValueError:
            j = {}
        err = j.get("error") if isinstance(j, dict) else None
        if not r.is_success or err:
            msg = err.get("message") if isinstance(err, dict) else err
            msg, code = str(msg or r.reason_phrase)[:300], r.status_code
            if r.is_success and isinstance(err, dict):
                code = err.get("code") or 500  # OpenRouter reports a provider's failure this way
            if code == 401:
                raise AiError(f"The AI service refused the API key: {msg} Check APP_AI_API_KEY in .env and restart the app.")
            if code == 402:
                raise AiError(f"The AI service has no credit left: {msg}")
            if code in (408, 409, 425, 429) or not isinstance(code, int) or code >= 500:
                raise _Again(msg)
            raise AiError(f"The AI service refused the request ({code}): {msg}")
        for k, v in (j.get("usage") or {}).items():
            if isinstance(v, (int, float)):
                out.usage[k] = out.usage.get(k, 0) + v
        choice = (j.get("choices") or [{}])[0]
        out.raw = (choice.get("message") or {}).get("content") or ""
        if choice.get("finish_reason") != "length" and not out.raw.strip():
            raise _Again("the answer was empty")
        return choice.get("finish_reason")
