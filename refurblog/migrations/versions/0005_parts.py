"""The parts, and every time one was taken out of a device."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"

CURRENCIES = "IN ('EUR', 'MKD', 'USD', 'GBP')"


def upgrade():
    op.create_table(
        "parts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("form_key", sa.String, nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("health", sa.String, nullable=False),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("state_on", sa.Date, nullable=False),
        sa.Column("price_cents", sa.Integer),
        sa.Column("currency", sa.String),
        sa.Column("rate", sa.Integer),
        sa.Column("shop_url", sa.String, nullable=False),
        sa.Column("device_id", sa.Integer, sa.ForeignKey("devices.id")),
        sa.Column("buyer_told", sa.Boolean, nullable=False),
        sa.Column("sold_cents", sa.Integer),
        sa.Column("sold_currency", sa.String),
        sa.Column("sold_rate", sa.Integer),
        sa.UniqueConstraint("form_key"),
        sa.CheckConstraint(
            "kind IN ('battery', 'drive', 'ram', 'screen', 'keyboard', 'charger', 'motherboard', 'camera', "
            "'cooling', 'case', 'port', 'other')",
            name="kind",
        ),
        sa.CheckConstraint("health IN ('good', 'weak', 'dead')", name="health"),
        sa.CheckConstraint(
            "state IN ('to_order', 'ordered', 'arrived', 'in_stock', 'installed', 'sold', 'thrown_away')",
            name="state",
        ),
        sa.CheckConstraint("price_cents >= 0", name="price_cents"),
        sa.CheckConstraint(f"currency {CURRENCIES}", name="currency"),
        sa.CheckConstraint("rate > 0", name="rate"),
        sa.CheckConstraint(
            "(price_cents IS NULL) = (currency IS NULL) AND (currency IS NULL) = (rate IS NULL)", name="price"
        ),
        sa.CheckConstraint("state NOT IN ('ordered', 'arrived') OR price_cents IS NOT NULL", name="bought"),
        sa.CheckConstraint(
            "CASE WHEN state IN ('installed', 'arrived') THEN device_id IS NOT NULL "
            "WHEN state IN ('in_stock', 'sold') THEN device_id IS NULL ELSE 1 END",
            name="place",
        ),
        sa.CheckConstraint("sold_cents >= 0", name="sold_cents"),
        sa.CheckConstraint(f"sold_currency {CURRENCIES}", name="sold_currency"),
        sa.CheckConstraint("sold_rate > 0", name="sold_rate"),
        sa.CheckConstraint(
            "CASE WHEN state = 'sold' "
            "THEN sold_cents IS NOT NULL AND sold_currency IS NOT NULL AND sold_rate IS NOT NULL "
            "ELSE sold_cents IS NULL AND sold_currency IS NULL AND sold_rate IS NULL END",
            name="sale",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_parts_device_id", "parts", ["device_id"])
    op.create_table(
        "part_moves",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("part_id", sa.Integer, sa.ForeignKey("parts.id"), nullable=False),
        sa.Column("device_id", sa.Integer, sa.ForeignKey("devices.id"), nullable=False),
        sa.Column("price_cents", sa.Integer, nullable=False),
        sa.Column("currency", sa.String, nullable=False),
        sa.Column("rate", sa.Integer, nullable=False),
        sa.Column("taken_on", sa.Date, nullable=False),
        sa.CheckConstraint("price_cents >= 0", name="price_cents"),
        sa.CheckConstraint(f"currency {CURRENCIES}", name="currency"),
        sa.CheckConstraint("rate > 0", name="rate"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_part_moves_part_id", "part_moves", ["part_id"])
    op.create_index("ix_part_moves_device_id", "part_moves", ["device_id"])
