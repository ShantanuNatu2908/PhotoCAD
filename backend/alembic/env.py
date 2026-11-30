"""Alembic environment. The URL always comes from PhotoCAD settings, never from a checked-in file."""

from __future__ import annotations

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import settings
from app.core.database import Base

config = context.config

# Alembic runs synchronously; translate the app's async driver URLs to their
# sync equivalents so the same DATABASE_URL works for the CLI deploy step.
url = settings.DATABASE_URL
for async_driver, sync_driver in (
    ("sqlite+aiosqlite", "sqlite"),
    ("postgresql+asyncpg", "postgresql+psycopg"),
):
    url = url.replace(async_driver, sync_driver)
config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
