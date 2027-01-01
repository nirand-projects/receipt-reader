"""how a receipt is read: as paper or as an online order

Revision ID: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("receipt", sa.Column("read_as", sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column("receipt", "read_as")
