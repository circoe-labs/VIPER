"""A manual contact decision is separate from the record of a send.

Revision ID: 0067
Revises: 0066
"""

import sqlalchemy as sa
from alembic import op

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("prospects", sa.Column("contact_override", sa.Boolean()))
    op.add_column("prospects", sa.Column("contact_override_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("prospects", "contact_override_at")
    op.drop_column("prospects", "contact_override")
