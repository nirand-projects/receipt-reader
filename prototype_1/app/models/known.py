"""What the app has learnt from confirmed receipts: vendors, and the category of their products."""

from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, utcnow, uuid_pk
from app.models.core import Category


class Vendor(Base):
    __tablename__ = "vendor"

    id: Mapped[str] = uuid_pk()
    name: Mapped[str] = mapped_column(String(200))
    tax_id: Mapped[str | None] = mapped_column(String(13), unique=True)
    names: Mapped[list] = mapped_column(JSON, default=list)  # normalised names it was read or saved under
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)

    items: Mapped[list["KnownItem"]] = relationship(back_populates="vendor", order_by="KnownItem.name",
                                                    cascade="all, delete-orphan", passive_deletes=True)


class KnownItem(Base):
    """One product of one vendor. Found by its code, or by a name it was read under."""

    __tablename__ = "known_item"
    __table_args__ = (UniqueConstraint("vendor_id", "code"),)

    id: Mapped[str] = uuid_pk()
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendor.id", ondelete="CASCADE"))
    code: Mapped[str | None] = mapped_column(String(64))  # normalised
    name: Mapped[str] = mapped_column(String(500))  # as confirmed by the user
    names: Mapped[list] = mapped_column(JSON, default=list)  # normalised names it was read or saved under
    category_id: Mapped[str] = mapped_column(ForeignKey("category.id"))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)

    vendor: Mapped[Vendor] = relationship(back_populates="items")
    category: Mapped[Category] = relationship()
