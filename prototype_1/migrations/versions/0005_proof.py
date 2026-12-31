"""proof of payment: a second kind of page, which may be a PDF

Revision ID: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("page", sa.Column("kind", sa.String(16), nullable=False, server_default="receipt"))
    op.add_column("page", sa.Column("pdf_pages", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM page WHERE kind = 'proof'")
    with op.batch_alter_table("page") as b:
        b.drop_column("pdf_pages")
        b.drop_column("kind")
