"""The costs, and the expected price and the sale of a device."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"

CURRENCIES = "IN ('EUR', 'MKD', 'USD', 'GBP')"

# Added one by one, because rebuilding the table would forget which ids were already given out.
DEVICE_COLUMNS = (
    "expected_cents INTEGER CONSTRAINT ck_devices_expected_cents CHECK (expected_cents >= 0)",
    f"expected_currency VARCHAR CONSTRAINT ck_devices_expected_currency CHECK (expected_currency {CURRENCIES})",
    # A rule about several columns comes with the last one of them.
    "expected_rate INTEGER CONSTRAINT ck_devices_expected_rate CHECK (expected_rate > 0) "
    "CONSTRAINT ck_devices_expected CHECK ((expected_cents IS NULL) = (expected_currency IS NULL) "
    "AND (expected_currency IS NULL) = (expected_rate IS NULL))",
    "sold_cents INTEGER CONSTRAINT ck_devices_sold_cents CHECK (sold_cents >= 0)",
    f"sold_currency VARCHAR CONSTRAINT ck_devices_sold_currency CHECK (sold_currency {CURRENCIES})",
    "sold_rate INTEGER CONSTRAINT ck_devices_sold_rate CHECK (sold_rate > 0)",
    # No page uses a sale with for_parts yet. Allowing it later would mean rebuilding the table.
    "sold_on DATE CONSTRAINT ck_devices_sale CHECK (CASE WHEN sold_on IS NULL "
    "THEN status != 'sold' AND sold_cents IS NULL AND sold_currency IS NULL AND sold_rate IS NULL "
    "ELSE status IN ('sold', 'for_parts') AND sold_cents IS NOT NULL AND sold_currency IS NOT NULL "
    "AND sold_rate IS NOT NULL AND price_cents IS NOT NULL END)",
)


def upgrade():
    op.create_table(
        "costs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("form_key", sa.String, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("amount_cents", sa.Integer, nullable=False),
        sa.Column("currency", sa.String, nullable=False),
        sa.Column("rate", sa.Integer, nullable=False),
        sa.Column("spent_on", sa.Date, nullable=False),
        sa.Column("note", sa.String, nullable=False),
        sa.Column("device_id", sa.Integer, sa.ForeignKey("devices.id")),
        sa.Column("lot_id", sa.Integer, sa.ForeignKey("lots.id")),
        sa.UniqueConstraint("form_key"),
        sa.CheckConstraint("kind IN ('shipping', 'fuel', 'customs', 'fees', 'supplies', 'other')", name="kind"),
        sa.CheckConstraint("amount_cents > 0", name="amount_cents"),
        sa.CheckConstraint(f"currency {CURRENCIES}", name="currency"),
        sa.CheckConstraint("rate > 0", name="rate"),
        sa.CheckConstraint("device_id IS NULL OR lot_id IS NULL", name="owner"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_costs_device_id", "costs", ["device_id"])
    op.create_index("ix_costs_lot_id", "costs", ["lot_id"])
    for column in DEVICE_COLUMNS:
        op.execute(f"ALTER TABLE devices ADD COLUMN {column}")
