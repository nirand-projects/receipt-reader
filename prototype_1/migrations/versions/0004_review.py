"""known vendors and items; the user's choices on a receipt; deleted receipts

Revision ID: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vendor",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("tax_id", sa.String(13), nullable=True),
        sa.Column("names", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vendor")),
        sa.UniqueConstraint("tax_id", name=op.f("uq_vendor_tax_id")),
    )
    op.create_table(
        "known_item",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("vendor_id", sa.String(36), nullable=False),
        sa.Column("code", sa.String(64), nullable=True),
        sa.Column("name", sa.String(500), nullable=False),
        sa.Column("names", sa.JSON(), nullable=False),
        sa.Column("category_id", sa.String(36), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["vendor_id"], ["vendor.id"], name=op.f("fk_known_item_vendor_id_vendor"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["category_id"], ["category.id"], name=op.f("fk_known_item_category_id_category")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_known_item")),
        sa.UniqueConstraint("vendor_id", "code", name=op.f("uq_known_item_vendor_id_code")),
    )
    op.create_table(
        "deleted_receipt",
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("vendor", sa.String(200), nullable=True),
        sa.Column("tax_id", sa.String(20), nullable=True),
        sa.Column("doc_no", sa.String(100), nullable=True),
        sa.Column("hashes", sa.JSON(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("number", name=op.f("pk_deleted_receipt")),
    )
    with op.batch_alter_table("receipt") as b:
        b.add_column(sa.Column("vendor_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("vendor_read", sa.String(200), nullable=True))
        b.add_column(sa.Column("discount_mode", sa.String(16), nullable=True))
        b.add_column(sa.Column("discount_category_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("vat_apply", sa.String(16), nullable=False, server_default="spread"))
        b.add_column(sa.Column("vat_category_id", sa.String(36), nullable=True))
        b.create_foreign_key(op.f("fk_receipt_vendor_id_vendor"), "vendor", ["vendor_id"], ["id"], ondelete="SET NULL")
        b.create_foreign_key(op.f("fk_receipt_discount_category_id_category"), "category", ["discount_category_id"], ["id"])
        b.create_foreign_key(op.f("fk_receipt_vat_category_id_category"), "category", ["vat_category_id"], ["id"])
    op.add_column("line", sa.Column("description_read", sa.String(500), nullable=True))
    op.add_column("line", sa.Column("source", sa.String(16), nullable=False, server_default="ai"))
    op.add_column("line", sa.Column("takes_discount", sa.Boolean(), nullable=False, server_default="0"))
    op.add_column("line", sa.Column("takes_vat", sa.Boolean(), nullable=False, server_default="0"))
    op.execute("UPDATE receipt SET vendor_read = vendor")
    op.execute("UPDATE line SET description_read = description")


def downgrade() -> None:
    with op.batch_alter_table("line") as b:
        for c in ("description_read", "source", "takes_discount", "takes_vat"):
            b.drop_column(c)
    with op.batch_alter_table("receipt") as b:
        for c in ("vendor_id", "discount_category_id", "vat_category_id"):
            b.drop_constraint(op.f(f"fk_receipt_{c}_{'vendor' if c == 'vendor_id' else 'category'}"), type_="foreignkey")
        for c in ("vendor_id", "vendor_read", "discount_mode", "discount_category_id", "vat_apply", "vat_category_id"):
            b.drop_column(c)
    op.drop_table("deleted_receipt")
    op.drop_table("known_item")
    op.drop_table("vendor")
