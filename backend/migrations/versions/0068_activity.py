"""Optional company APE code and editable logistics activity categories."""

import sqlalchemy as sa
from alembic import op

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("companies", sa.Column("naf_code", sa.String(6)))
    op.create_check_constraint(
        op.f("ck_companies_naf_format"),
        "companies",
        "naf_code ~ '^[0-9]{2}[.][0-9]{2}[A-Z]$'",
    )
    # UNIQUE slug and UNIQUE label_key(label): keep renamed or disabled values intact.
    op.execute("""
        INSERT INTO activity_categories (slug, label)
        VALUES ('transitaire', 'Transitaire'),
               ('commissionnaire-de-transport', 'Commissionnaire de transport'),
               ('transporteur', 'Transporteur'),
               ('entrepot', 'Entrepôt'),
               ('industriel', 'Industriel'),
               ('autres-activites', 'Autres activités')
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    # Category rows may already be linked, renamed or predate this migration.
    op.drop_constraint(op.f("ck_companies_naf_format"), "companies", type_="check")
    op.drop_column("companies", "naf_code")
