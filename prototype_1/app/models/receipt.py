import datetime as dt
from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, utcnow, uuid_pk
from app.models.core import Category

RECEIPT, PROOF = "receipt", "proof"  # page.kind
PROCESSING, READY, FAILED = "processing", "ready", "failed"  # page.status
DRAFT, READING, REVIEW, CONFIRMED = "draft", "reading", "review", "confirmed"  # receipt.status
INCLUDED, ADDED, NONE = "included", "added", "none"  # receipt.vat_mode
SPREAD, ITEMS, SEPARATE = "spread", "items", "separate"  # receipt.discount_mode, .vat_apply
PAPER, ONLINE = "paper", "online"  # receipt.read_as
KNOWN, SIMILAR, AI, USER = "known", "similar", "ai", "user"  # line.source


class Receipt(Base):
    """One receipt, of one or more pages. Money is in satang (whole numbers), None = not known."""

    __tablename__ = "receipt"

    id: Mapped[str] = uuid_pk()
    number: Mapped[int] = mapped_column(unique=True)  # from a counter that never goes back
    status: Mapped[str] = mapped_column(String(16), default=DRAFT)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    vendor: Mapped[str | None] = mapped_column(String(200))
    vendor_read: Mapped[str | None] = mapped_column(String(200))  # as the AI read it
    vendor_id: Mapped[str | None] = mapped_column(ForeignKey("vendor.id", ondelete="SET NULL"))  # recognised
    tax_id: Mapped[str | None] = mapped_column(String(20))
    doc_no: Mapped[str | None] = mapped_column(String(100))
    doc_type: Mapped[str | None] = mapped_column(String(100))
    date: Mapped[dt.date | None]
    date_printed: Mapped[str | None] = mapped_column(String(100))
    discount: Mapped[int | None]  # on the whole receipt, beyond the discounts of single lines
    vat: Mapped[int | None]
    vat_mode: Mapped[str | None] = mapped_column(String(16))
    discount_mode: Mapped[str | None] = mapped_column(String(16))  # None = the user has not chosen yet
    discount_category_id: Mapped[str | None] = mapped_column(ForeignKey("category.id"))  # when separate
    vat_apply: Mapped[str] = mapped_column(String(16), default=SPREAD)  # matters when VAT is added on top
    vat_category_id: Mapped[str | None] = mapped_column(ForeignKey("category.id"))
    total: Mapped[int | None]
    confidence: Mapped[int | None]  # 0-100, for vendor, date and totals
    note: Mapped[str | None] = mapped_column(Text)
    read_as: Mapped[str | None] = mapped_column(String(16))  # None = nobody has said; a screenshot may turn out to be an order
    read_pages: Mapped[str | None] = mapped_column(String(64))  # which page images were read (pages_key)
    read_error: Mapped[str | None] = mapped_column(String(1000))
    last_line: Mapped[int] = mapped_column(default=0)  # line numbers are never reused

    discount_category: Mapped[Category | None] = relationship(foreign_keys=[discount_category_id])
    vat_category: Mapped[Category | None] = relationship(foreign_keys=[vat_category_id])
    lines: Mapped[list["Line"]] = relationship(back_populates="receipt", order_by="Line.position",
                                               cascade="all, delete-orphan", passive_deletes=True)
    all_pages: Mapped[list["Page"]] = relationship(back_populates="receipt", order_by="Page.position",
                                                   cascade="all, delete-orphan", passive_deletes=True)
    exports: Mapped[list["Export"]] = relationship(cascade="all, delete-orphan", passive_deletes=True)

    @property
    def pages(self) -> list["Page"]:
        """Of the receipt itself."""
        return [p for p in self.all_pages if p.kind == RECEIPT]

    @property
    def proofs(self) -> list["Page"]:
        """Proof of payment."""
        return [p for p in self.all_pages if p.kind == PROOF]

    @property
    def slip_only(self) -> bool:
        """An expense without a receipt, only a payment slip."""
        return bool(self.proofs) and not self.pages

    @property
    def documents(self) -> list["Page"]:
        """What the AI reads: the receipt, or without one the payment slip."""
        return self.pages or self.proofs

    @property
    def evidence(self) -> str:
        return "receipt" if self.pages else "slip" if self.proofs else "none"

    @property
    def ref(self) -> str:
        return f"R-{self.number:06}"


class Line(Base):
    """One item of a receipt."""

    __tablename__ = "line"

    id: Mapped[str] = uuid_pk()
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipt.id", ondelete="CASCADE"), index=True)
    number: Mapped[int]  # with the receipt's ref: the Line ID in the Google Sheet
    position: Mapped[int]
    description: Mapped[str] = mapped_column(String(500))
    description_read: Mapped[str | None] = mapped_column(String(500))  # as the AI read it
    code: Mapped[str | None] = mapped_column(String(64))
    qty: Mapped[float | None]
    unit_price: Mapped[int | None]
    discount: Mapped[int] = mapped_column(default=0)  # of this line alone, already taken off `net`
    net: Mapped[int | None]
    category_id: Mapped[str | None] = mapped_column(ForeignKey("category.id"))
    confidence: Mapped[int | None]  # 0-100, of the reading
    category_confidence: Mapped[int | None]
    source: Mapped[str] = mapped_column(String(16), default=AI)  # where the category comes from
    takes_discount: Mapped[bool] = mapped_column(default=False)  # when the discount goes to chosen items
    takes_vat: Mapped[bool] = mapped_column(default=False)
    page_no: Mapped[int | None]

    receipt: Mapped[Receipt] = relationship(back_populates="lines")
    category: Mapped[Category | None] = relationship()

    @property
    def ref(self) -> str:
        """The Line ID in the Google Sheet."""
        return f"{self.receipt.ref}-{self.number:02}"


class Export(Base):
    """The state of a receipt at Google. One row per target."""

    __tablename__ = "export"
    __table_args__ = (UniqueConstraint("receipt_id", "target"),)

    id: Mapped[str] = uuid_pk()
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipt.id", ondelete="CASCADE"))
    target: Mapped[str] = mapped_column(String(16))  # sheet | drive
    status: Mapped[str] = mapped_column(String(16))  # sending | done | failed
    remote_id: Mapped[str | None] = mapped_column(String(255))  # the spreadsheet or the file; None = never written there
    key: Mapped[str | None] = mapped_column(String(64))  # of the content last sent
    sent_at: Mapped[datetime | None]
    message: Mapped[str | None] = mapped_column(String(1000))  # result or error


class DeletedReceipt(Base):
    """What is left of a confirmed receipt after deleting it: enough to notice when it is added again."""

    __tablename__ = "deleted_receipt"

    number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    vendor: Mapped[str | None] = mapped_column(String(200))
    tax_id: Mapped[str | None] = mapped_column(String(20))
    doc_no: Mapped[str | None] = mapped_column(String(100))
    hashes: Mapped[list] = mapped_column(JSON)  # of its photos
    sent: Mapped[bool] = mapped_column(default=False)  # its rows are still in the Google Sheet
    deleted_at: Mapped[datetime] = mapped_column(default=utcnow)

    @property
    def ref(self) -> str:
        return f"R-{self.number:06}"


class AiCall(Base):
    """What was sent to the AI and what came back; kept for checking and for the cost."""

    __tablename__ = "ai_call"

    id: Mapped[str] = uuid_pk()
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipt.id", ondelete="CASCADE"), index=True)
    model: Mapped[str] = mapped_column(String(200))
    prompt_version: Mapped[str] = mapped_column(String(32))
    response_raw: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(String(1000))
    attempts: Mapped[int]
    tokens_in: Mapped[int | None]
    tokens_out: Mapped[int | None]
    cost: Mapped[float | None]  # USD, as reported by the API
    seconds: Mapped[float]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Page(Base):
    """One photo of the receipt or of a proof of payment; a proof may be a PDF. The original file never changes; corners and turn say how the page is made from it."""

    __tablename__ = "page"

    id: Mapped[str] = uuid_pk()
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipt.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default=RECEIPT)
    position: Mapped[int]  # within its kind
    original_name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    pdf_pages: Mapped[int | None]  # None = a photo
    status: Mapped[str] = mapped_column(String(16), default=PROCESSING)
    error: Mapped[str | None] = mapped_column(String(500))
    auto_corners: Mapped[list | None] = mapped_column(JSON)  # as detected
    problems: Mapped[list] = mapped_column(JSON, default=list)  # why the detected outline needs a look
    corners: Mapped[list | None] = mapped_column(JSON)  # set by hand; None = use auto_corners
    turn: Mapped[int] = mapped_column(default=0)  # 0 | 90 | 180 | 270 clockwise, after straightening
    rev: Mapped[int] = mapped_column(default=0)  # +1 whenever the page image changes

    receipt: Mapped[Receipt] = relationship(back_populates="all_pages")

    @property
    def needs_check(self) -> bool:
        return self.status == READY and self.corners is None and bool(self.problems)
