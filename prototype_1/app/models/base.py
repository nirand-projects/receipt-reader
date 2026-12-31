import uuid
from datetime import UTC, datetime

from sqlalchemy import MetaData, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Named constraints: alembic's batch mode (needed for ALTER on SQLite) can only
# drop or change constraints that have a name.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    """Naive UTC (SQLite has no time zones)."""
    return datetime.now(UTC).replace(tzinfo=None)


def uuid_pk() -> Mapped[str]:
    """UUID primary key stored as TEXT, so ids are never reused."""
    return mapped_column(String(36), primary_key=True, default=new_id)
