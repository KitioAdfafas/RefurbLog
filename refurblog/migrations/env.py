"""Alembic runs this file for every update. The connection comes from updates.py."""

from alembic import context

from refurblog.models import Base

context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=Base.metadata,
)
with context.begin_transaction():
    context.run_migrations()
