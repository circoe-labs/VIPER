"""Normalize historical warehouse metadata and index the deletion check."""

import sqlalchemy as sa
from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE warehouses RENAME CONSTRAINT ck_warehouses_ck_warehouses_prospecting_category "
        "TO ck_warehouses_prospecting_category"
    )
    # 0040 also supported a local database with the phase check already named correctly.
    checks = sa.inspect(op.get_bind()).get_check_constraints("warehouse_drafts")
    if any(c["name"] == "ck_warehouse_drafts_ck_warehouse_drafts_phase" for c in checks):
        op.execute(
            "ALTER TABLE warehouse_drafts RENAME CONSTRAINT "
            "ck_warehouse_drafts_ck_warehouse_drafts_phase TO ck_warehouse_drafts_phase"
        )
    op.execute("ALTER TRIGGER warehouses_set_updated_at ON warehouses RENAME TO set_updated_at")
    op.create_index("ix_warehouse_drafts_warehouse_id", "warehouse_drafts", ["warehouse_id"])


def downgrade() -> None:
    op.drop_index("ix_warehouse_drafts_warehouse_id", table_name="warehouse_drafts")
    op.execute("ALTER TRIGGER set_updated_at ON warehouses RENAME TO warehouses_set_updated_at")
    op.execute(
        "ALTER TABLE warehouse_drafts RENAME CONSTRAINT ck_warehouse_drafts_phase "
        "TO ck_warehouse_drafts_ck_warehouse_drafts_phase"
    )
    op.execute(
        "ALTER TABLE warehouses RENAME CONSTRAINT ck_warehouses_prospecting_category "
        "TO ck_warehouses_ck_warehouses_prospecting_category"
    )
