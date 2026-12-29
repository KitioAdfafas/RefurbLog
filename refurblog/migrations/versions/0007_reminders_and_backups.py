"""The waiting times, how the last backup and email went, and the battery percentage of a device."""

from alembic import op

revision = "0007"
down_revision = "0006"

# Added one by one, because rebuilding a table would forget which ids were already given out.
SETTINGS_COLUMNS = (
    "low_wait_days INTEGER NOT NULL DEFAULT 1 "
    "CONSTRAINT ck_settings_low_wait_days CHECK (low_wait_days BETWEEN 1 AND 30)",
    "high_wait_months INTEGER NOT NULL DEFAULT 3 "
    "CONSTRAINT ck_settings_high_wait_months CHECK (high_wait_months BETWEEN 1 AND 12)",
    "backup_folder VARCHAR NOT NULL DEFAULT ''",
    "backup_tried_at DATETIME",
    "backup_ok_at DATETIME",
    "backup_problem VARCHAR NOT NULL DEFAULT ''",
    "email_tried_at DATETIME",
    "email_sent_on DATE",
    "email_problem VARCHAR NOT NULL DEFAULT ''",
)
DEVICE_COLUMNS = (
    "battery_percent INTEGER CONSTRAINT ck_devices_battery_percent CHECK (battery_percent BETWEEN 0 AND 100)",
    # This rule needs both columns, so it comes with the last one.
    "battery_on DATE CONSTRAINT ck_devices_battery CHECK ((battery_percent IS NULL) = (battery_on IS NULL))",
    "remind BOOLEAN NOT NULL DEFAULT 1",
    "emailed_on DATE",
)


def upgrade():
    for column in SETTINGS_COLUMNS:
        op.execute(f"ALTER TABLE settings ADD COLUMN {column}")
    for column in DEVICE_COLUMNS:
        op.execute(f"ALTER TABLE devices ADD COLUMN {column}")
