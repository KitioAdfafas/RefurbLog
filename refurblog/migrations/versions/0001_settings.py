"""The settings table."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    op.create_table(
        "settings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("password_hash", sa.String, nullable=False),
        sa.Column("login_key", sa.String, nullable=False),
        sa.Column("home_currency", sa.String, nullable=False),
        sa.CheckConstraint("id = 1", name="one_row"),
    )
