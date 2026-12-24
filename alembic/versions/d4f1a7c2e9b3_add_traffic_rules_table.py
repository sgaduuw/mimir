"""add traffic_rules table

Revision ID: d4f1a7c2e9b3
Revises: c91a82e07d44
Create Date: 2026-12-24

Backs `mimir admin traffic` and the web tier's request-class gate
(`mimir.web.traffic_gate`). Starts empty: no rule applies until an
operator adds one and sets TRAFFIC_RULES_ENABLED.
"""

import sqlalchemy as sa
from alembic import op

revision = "d4f1a7c2e9b3"
down_revision = "c91a82e07d44"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traffic_rules",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("slot", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("per_minute", sa.Integer(), nullable=True),
        sa.Column("ua_exact", sa.JSON(), nullable=True),
        sa.Column("ua_contains", sa.JSON(), nullable=True),
        sa.Column("accept_language", sa.String(), nullable=True),
        sa.Column("sec_fetch_site", sa.String(), nullable=True),
        sa.Column("sec_fetch_mode", sa.String(), nullable=True),
        sa.Column("sec_fetch_dest", sa.String(), nullable=True),
        sa.Column("referrer", sa.String(), nullable=True),
        sa.Column("path_prefix", sa.String(), nullable=True),
        sa.Column("path_not", sa.String(), nullable=True),
        sa.Column("disable_at", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
        sa.UniqueConstraint("slot"),
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    op.drop_table("traffic_rules")
