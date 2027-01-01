"""App settings: environment variables, then prototype_1/.env, then .env in the repository root. See .env.example."""

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent  # prototype_1/
load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR.parent / ".env")  # values already set are kept


def host_names(text: str) -> tuple[str, ...]:
    """'https://a.example.com/, b.example.com:8010' -> ('a.example.com', 'b.example.com')"""
    parts = (p.strip() for p in text.split(","))
    names = (urlsplit(p if "//" in p else "//" + p).hostname for p in parts if p)
    return tuple(n for n in names if n)


@dataclass
class Settings:
    data_dir: Path
    host: str = "127.0.0.1"  # the address to listen on; nginx or a tunnel stands in front, with HTTPS
    port: int = 8010
    secret_key: str = ""  # signs the cookie that carries one-time messages
    allowed_hosts: tuple[str, ...] = ()  # besides 127.0.0.1 and *.ts.net
    google_client_id: str = ""
    google_client_secret: str = ""
    ai_base_url: str = "https://openrouter.ai/api/v1"
    ai_api_key: str = ""
    ai_model: str = "qwen/qwen3.8-flash"
    # Reasoning (none | low | medium | high). On the samples "none" took 6-12 s and "low" up to 2 min, with
    # equally good numbers; so the slow one is only used when the first reading does not add up.
    ai_effort: str = "none"
    ai_effort_retry: str = "low"
    ai_private: bool = True  # only providers that do not collect the data (an OpenRouter option)
    start_worker: bool = True  # tests set False and call app.state.jobs.run_all()
    http_transport: httpx.BaseTransport | None = None  # tests: a fake Google and AI

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        return cls(
            data_dir=Path(env("APP_DATA_DIR") or BASE_DIR / "data").resolve(),
            host=(env("APP_HOST") or cls.host).strip(),
            port=int(env("APP_PORT") or 8010),
            allowed_hosts=host_names(env("APP_ALLOWED_HOSTS") or ""),
            ai_base_url=(env("APP_AI_BASE_URL") or cls.ai_base_url).rstrip("/"),
            ai_api_key=(env("APP_AI_API_KEY") or "").strip(),
            ai_model=env("APP_AI_MODEL") or cls.ai_model,
            ai_effort=env("APP_AI_EFFORT") or cls.ai_effort,
            ai_effort_retry=env("APP_AI_EFFORT_RETRY") or cls.ai_effort_retry,
            ai_private=(env("APP_AI_PRIVATE") or "1").strip().lower() not in ("0", "false", "no"),
            google_client_id=(env("APP_GOOGLE_CLIENT_ID") or "").strip(),
            google_client_secret=(env("APP_GOOGLE_CLIENT_SECRET") or "").strip(),
        )

    @property
    def db_url(self) -> str:
        return f"sqlite:///{(self.data_dir / 'app.db').as_posix()}"

    @property
    def google_redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}/google/callback"

    def prepare(self) -> "Settings":
        """Create the data folder and load (or create) the secret key."""
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)  # receipts and tokens: for this user only
        if not self.secret_key:
            key_file = self.data_dir / "secret_key"
            if not key_file.exists():
                key_file.write_text(secrets.token_urlsafe(32), encoding="utf-8")
            self.secret_key = key_file.read_text(encoding="utf-8").strip()
        return self
