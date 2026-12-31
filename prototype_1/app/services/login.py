"""The account, its password, and which browsers are signed in."""

import base64
import hashlib
import hmac
import secrets
import threading
import time
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, joinedload

from app.models import Account, Login
from app.models.base import utcnow

COOKIE = "receipt_login"
DAYS = 30
MIN_PASSWORD, MAX_PASSWORD = 10, 200
SCRYPT = {"n": 2**14, "r": 8, "p": 5}


class LoginError(ValueError):
    """Shown to the user."""


# ── password ───────────────────────────────────────────────────────────

def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, dklen=32, **SCRYPT)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return "$".join(["scrypt", *(base64.b64encode(b).decode() for b in (salt, _scrypt(password, salt)))])


def verify(password: str, stored: str) -> bool:
    _, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password[:MAX_PASSWORD + 1], base64.b64decode(salt)), base64.b64decode(digest))


def check_new(username: str, password: str, again: str) -> None:
    if password != again:
        raise LoginError("The two passwords are not the same.")
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise LoginError(f"Use a password of {MIN_PASSWORD} to {MAX_PASSWORD} characters.")
    if password.casefold() == username.casefold():
        raise LoginError("The password must differ from the username.")


# ── account ────────────────────────────────────────────────────────────

def account(db: Session) -> Account | None:
    return db.scalar(select(Account).limit(1))


def create(db: Session, username: str, password: str, again: str) -> Account:
    username = username.strip()
    if account(db):
        raise LoginError("There is already an account.")
    if not username or len(username) > 100:
        raise LoginError("Enter a username of at most 100 characters.")
    check_new(username, password, again)
    a = Account(username=username, password_hash=hash_password(password))
    db.add(a)
    db.commit()
    return a


def set_password(db: Session, a: Account, password: str, again: str) -> None:
    """Signs out every browser."""
    check_new(a.username, password, again)
    a.password_hash = hash_password(password)
    db.execute(delete(Login).where(Login.account_id == a.id))
    db.commit()


# ── signed-in browsers ─────────────────────────────────────────────────

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start(db: Session, a: Account) -> str:
    """Returns the token for the browser's cookie."""
    token = secrets.token_urlsafe(32)
    db.execute(delete(Login).where(Login.expires_at <= utcnow()))
    db.add(Login(token_hash=_hash(token), account_id=a.id, expires_at=utcnow() + timedelta(days=DAYS)))
    db.commit()
    return token


def who(db: Session, token: str | None) -> Account | None:
    if not token:
        return None
    x = db.scalar(select(Login).options(joinedload(Login.account)).where(Login.token_hash == _hash(token)))
    return x.account if x and x.expires_at > utcnow() else None


def end(db: Session, token: str | None) -> None:
    db.execute(delete(Login).where(Login.token_hash == _hash(token or "")))
    db.commit()


# ── guessing ───────────────────────────────────────────────────────────

class Attempts:
    """Limits wrong passwords: per address, and for all addresses together (many computers guessing).

    The computer itself (also through an SSH tunnel) is not held by the second limit, so nobody on
    the internet can lock the owner out there. Signed-in browsers are never affected.
    """

    WINDOW, PER_ADDRESS, TOGETHER = 15 * 60, 5, 50

    def __init__(self, clock=time.monotonic):
        self.clock, self.lock = clock, threading.Lock()
        self.wrong: list[tuple[float, str]] = []

    def take(self, address: str, on_pc: bool) -> bool:
        """Counted before the password is checked, so that simultaneous guesses count too. False = refused."""
        with self.lock:
            now = self.clock()
            self.wrong = [x for x in self.wrong if now - x[0] < self.WINDOW]
            mine = sum(a == address for _, a in self.wrong)
            if mine >= self.PER_ADDRESS or not on_pc and len(self.wrong) >= self.TOGETHER:
                return False
            self.wrong.append((now, address))
            return True

    def clear(self, address: str) -> None:
        with self.lock:
            self.wrong = [x for x in self.wrong if x[1] != address]


def sign_in(db: Session, attempts: Attempts, username: str, password: str, address: str, on_pc: bool) -> str:
    """Returns the token for the cookie."""
    if not attempts.take(address, on_pc):
        raise LoginError("Too many wrong passwords. Wait 15 minutes, then try again.")
    a = account(db)
    right = a is not None and verify(password, a.password_hash)
    if not right or username.strip().casefold() != a.username.casefold():
        raise LoginError("Wrong username or password.")
    attempts.clear(address)
    return start(db, a)
