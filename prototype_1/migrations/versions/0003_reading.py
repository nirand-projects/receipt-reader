"""what is read from a receipt: receipt fields, line, ai_call

Revision ID: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

FIELDS = [("vendor", sa.String(200)), ("tax_id", sa.String(20)), ("doc_no", sa.String(100)), ("doc_type", sa.String(100)),
          ("date", sa.Date()), ("date_printed", sa.String(100)), ("discount", sa.Integer()), ("vat", sa.Integer()),
          ("vat_mode", sa.String(16)), ("total", sa.Integer()), ("confidence", sa.Integer()), ("note", sa.Text()),
          ("read_pages", sa.String(64)), ("read_error", sa.String(1000))]


def upgrade() -> None:
    for name, type_ in FIELDS:
        op.add_column("receipt", sa.Column(name, type_, nullable=True))
    op.add_column("receipt", sa.Column("last_line", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "line",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("receipt_id", sa.String(36), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("code", sa.String(64), nullable=True),
        sa.Column("qty", sa.Double(), nullable=True),
        sa.Column("unit_price", sa.Integer(), nullable=True),
        sa.Column("discount", sa.Integer(), nullable=False),
        sa.Column("net", sa.Integer(), nullable=True),
        sa.Column("category_id", sa.String(36), nullable=True),
        sa.Column("confidence", sa.Integer(), nullable=True),
        sa.Column("category_confidence", sa.Integer(), nullable=True),
        sa.Column("page_no", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["receipt_id"], ["receipt.id"], name=op.f("fk_line_receipt_id_receipt"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["category_id"], ["category.id"], name=op.f("fk_line_category_id_category")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_line")),
    )
    op.create_index(op.f("ix_line_receipt_id"), "line", ["receipt_id"])
    op.create_table(
        "ai_call",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("receipt_id", sa.String(36), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("prompt_version", sa.String(32), nullable=False),
        sa.Column("response_raw", sa.Text(), nullable=True),
        sa.Column("error", sa.String(1000), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column("cost", sa.Double(), nullable=True),
        sa.Column("seconds", sa.Double(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["receipt_id"], ["receipt.id"], name=op.f("fk_ai_call_receipt_id_receipt"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_call")),
    )
    op.create_index(op.f("ix_ai_call_receipt_id"), "ai_call", ["receipt_id"])


def downgrade() -> None:
    op.drop_table("ai_call")
    op.drop_table("line")
    with op.batch_alter_table("receipt") as b:
        b.drop_column("last_line")
        for name, _ in FIELDS:
            b.drop_column(name)
