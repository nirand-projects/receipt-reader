from datetime import datetime

from sqlalchemy import JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow, uuid_pk


class Category(Base):
    """An expense category. Deactivated, never deleted: old receipts keep pointing to it."""

    __tablename__ = "category"

    id: Mapped[str] = uuid_pk()
    name: Mapped[str] = mapped_column(String(100), unique=True)
    hint: Mapped[str] = mapped_column(String(500), default="")  # helps the AI choose
    position: Mapped[int] = mapped_column(default=0)
    active: Mapped[bool] = mapped_column(default=True)


class Setting(Base):
    """Small app-wide values, e.g. the chosen spreadsheet. Secrets are not kept here."""

    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


class Job(Base):
    """Background work, run one at a time by app.jobs.JobRunner."""

    __tablename__ = "job"

    id: Mapped[str] = uuid_pk()
    kind: Mapped[str] = mapped_column(String(32))
    target: Mapped[str | None] = mapped_column(String(36))  # e.g. a receipt id
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued | running | done | failed
    progress: Mapped[int] = mapped_column(default=0)  # 0-100
    message: Mapped[str | None] = mapped_column(String(1024))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
