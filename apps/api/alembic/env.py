from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.db import models
from app.db.base import Base

config = context.config
config.attributes["models_module_loaded"] = bool(models.__name__)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def migration_database_url() -> str:
    if settings.alembic_database_url:
        return settings.alembic_database_url
    return settings.database_url.replace("+asyncpg", "+psycopg")


def run_migrations_offline() -> None:
    context.configure(
        url=migration_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = migration_database_url()
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    try:
        connection = connectable.connect()
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", "") == "28P01" or "password authentication failed" in str(exc.orig).lower():
            raise SystemExit(
                "PostgreSQL rejected the password. No migrations ran. If this Compose project already has data, "
                "restore its original .env and runtime secret store or start it from the original checkout. "
                "Keep the database volume. For a separate workspace use a different COMPOSE_PROJECT_NAME "
                "and free host ports. See Docs/QUICKSTART.md."
            ) from None
        raise SystemExit(
            "Could not connect to the migration database. Check that PostgreSQL is ready, the host is reachable "
            "and ALEMBIC_DATABASE_URL points to the expected database. No migrations ran."
        ) from None

    with connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
