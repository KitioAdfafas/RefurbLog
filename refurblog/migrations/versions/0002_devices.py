"""The devices, and the last number used on each day."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.create_table(
        "number_days",
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("last", sa.Integer, nullable=False),
    )
    op.create_table(
        "devices",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("form_key", sa.String, nullable=False),
        sa.Column("number", sa.String),
        sa.Column("got_on", sa.Date),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("type", sa.String, nullable=False),
        sa.Column("brand", sa.String, nullable=False),
        sa.Column("model", sa.String, nullable=False),
        sa.Column("serial", sa.String, nullable=False),
        sa.Column("cpu", sa.String, nullable=False),
        sa.Column("ram_gb", sa.Integer),
        sa.Column("drive_type", sa.String),
        sa.Column("drive_gb", sa.Integer),
        sa.Column("condition", sa.String, nullable=False),
        sa.Column("grade", sa.String),
        sa.Column("charger", sa.Boolean),
        sa.Column("battery_health", sa.Integer),
        sa.Column("note", sa.String, nullable=False),
        sa.UniqueConstraint("form_key"),
        sa.UniqueConstraint("number"),
        sa.CheckConstraint("type IN ('laptop', 'phone', 'tablet')", name="type"),
        # sold and for_parts are not used yet. Adding them later would mean rebuilding the table.
        sa.CheckConstraint(
            "status IN ('bought', 'on_the_way', 'arrived', 'testing', 'waiting', 'ready', "
            "'listed', 'reserved', 'kept', 'sold', 'for_parts')",
            name="status",
        ),
        sa.CheckConstraint("condition IN ('untested', 'working', 'partly', 'dead')", name="condition"),
        sa.CheckConstraint("grade IN ('A', 'B', 'C')", name="grade"),
        sa.CheckConstraint("drive_type IN ('ssd', 'hdd', 'emmc', 'none')", name="drive_type"),
        sa.CheckConstraint("ram_gb > 0", name="ram_gb"),
        sa.CheckConstraint("drive_gb > 0", name="drive_gb"),
        sa.CheckConstraint("battery_health BETWEEN 0 AND 100", name="battery_health"),
        sa.CheckConstraint("number IS NOT NULL OR status IN ('bought', 'on_the_way')", name="has_number"),
        sqlite_autoincrement=True,
    )
