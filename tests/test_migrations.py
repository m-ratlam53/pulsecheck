from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text

from app.db import Base, engine, migrate


def test_migrations_match_models():
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_upgrades_database_from_before_migrations():
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE alembic_version"))
        connection.execute(text("DROP TABLE alerts"))
        connection.execute(text("ALTER TABLE monitors DROP COLUMN failures"))
        connection.execute(
            text(
                "INSERT INTO monitors"
                " (name, url, interval_seconds, created_at, next_check_at, is_up)"
                " VALUES ('Old', 'https://old.test', 60,"
                " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, false)"
            )
        )

    migrate()

    with engine.connect() as connection:
        row = connection.execute(text("SELECT name, failures FROM monitors")).one()
    assert tuple(row) == ("Old", 2)
