"""The lots, the last rates, and the price of a device."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"

CURRENCY = "currency IN ('EUR', 'MKD', 'USD', 'GBP')"

# Added one by one, because rebuilding the table would forget which ids were already given out.
DEVICE_COLUMNS = (
    "lot_id INTEGER CONSTRAINT fk_devices_lot_id REFERENCES lots (id)",
    "price_cents INTEGER CONSTRAINT ck_devices_price_cents CHECK (price_cents >= 0)",
    f"currency VARCHAR CONSTRAINT ck_devices_currency CHECK ({CURRENCY})",
    "rate INTEGER CONSTRAINT ck_devices_rate CHECK (rate > 0)",
    # This rule needs all five columns, so it comes with the last one.
    "bought_on DATE CONSTRAINT ck_devices_price CHECK (CASE WHEN lot_id IS NULL "
    "THEN (price_cents IS NULL) = (currency IS NULL) AND (currency IS NULL) = (rate IS NULL) "
    "ELSE currency IS NULL AND rate IS NULL AND bought_on IS NULL END)",
)


def upgrade():
    op.create_table(
        "last_rates",
        sa.Column("currency", sa.String, primary_key=True),
        sa.Column("rate", sa.Integer, nullable=False),
        sa.CheckConstraint(CURRENCY, name="currency"),
        sa.CheckConstraint("rate > 0", name="rate"),
    )
    op.create_table(
        "lots",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("form_key", sa.String, nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("bought_from", sa.String, nullable=False),
        sa.Column("bought_on", sa.Date, nullable=False),
        sa.Column("total_cents", sa.Integer),
        sa.Column("currency", sa.String, nullable=False),
        sa.Column("rate", sa.Integer, nullable=False),
        sa.Column("note", sa.String, nullable=False),
        sa.UniqueConstraint("form_key"),
        sa.CheckConstraint(CURRENCY, name="currency"),
        sa.CheckConstraint("rate > 0", name="rate"),
        sa.CheckConstraint("total_cents >= 0", name="total_cents"),
        sqlite_autoincrement=True,
    )
    for column in DEVICE_COLUMNS:
        op.execute(f"ALTER TABLE devices ADD COLUMN {column}")
    op.create_index("ix_devices_lot_id", "devices", ["lot_id"])
