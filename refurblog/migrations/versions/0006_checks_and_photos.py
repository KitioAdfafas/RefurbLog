"""The test checklist with the checkmarks, and the photos."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    op.create_table(
        "checks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("device_id", sa.Integer, sa.ForeignKey("devices.id"), nullable=False),
        sa.Column("item", sa.String, nullable=False),
        sa.Column("result", sa.String, nullable=False),
        sa.Column("note", sa.String, nullable=False),
        sa.Column("checked_on", sa.Date),
        sa.UniqueConstraint("device_id", "item"),
        sa.CheckConstraint(
            "item IN ('powers_on', 'bios_lock', 'screen', 'keyboard', 'trackpad', 'usb', 'video', 'charging', 'wifi', "
            "'webcam', 'sound', 'battery', 'drive', 'account_lock', 'imei', 'touch', 'buttons', 'cameras', 'signal', "
            "'battery_health', 'vents', 'paste', 'wiped', 'reset')",
            name="item",
        ),
        sa.CheckConstraint("result IN ('pass', 'fail', 'not_tested', 'done')", name="result"),
        sa.CheckConstraint("(result = 'done') = (item IN ('vents', 'paste', 'wiped', 'reset'))", name="mark"),
        sa.CheckConstraint("(result = 'not_tested') = (checked_on IS NULL)", name="day"),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "photos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("form_key", sa.String, nullable=False),
        sa.Column("device_id", sa.Integer, sa.ForeignKey("devices.id"), nullable=False),
        sa.Column("file_name", sa.String, nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.UniqueConstraint("form_key"),
        sa.UniqueConstraint("file_name"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_photos_device_id", "photos", ["device_id"])
