from alembic import context

from app.config import Settings
from app.db import make_engine
from app.models import Base

config = context.config
target_metadata = Base.metadata


def db_url() -> str:
    return config.get_main_option("sqlalchemy.url") or Settings.from_env().prepare().db_url


def run_migrations_offline() -> None:
    context.configure(url=db_url(), target_metadata=target_metadata, render_as_batch=True,
                      literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = make_engine(db_url())
    try:
        with engine.connect() as connection:
            # Batch mode rebuilds a table by DROP + RENAME; with foreign keys on, the DROP would
            # cascade-delete every child row. Off for the migration, checked after.
            connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
            connection.commit()
            # render_as_batch: SQLite cannot ALTER most things; batch mode rebuilds the table.
            context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
            with context.begin_transaction():
                context.run_migrations()
            broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if broken:
                raise RuntimeError(f"foreign keys broken after migration: {broken[:5]}")
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
