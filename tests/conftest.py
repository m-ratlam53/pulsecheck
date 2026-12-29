import os

# Must be set before anything imports app.config.
os.environ.setdefault("DATABASE_URL", "sqlite:///./test.db")
os.environ["WEBHOOK_URL"] = ""
os.environ["APP_PASSWORD"] = ""
os.environ["FAILURE_THRESHOLD"] = "2"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import Base, SessionLocal, engine, migrate
from app.main import app


def drop_tables():
    Base.metadata.drop_all(engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest.fixture(autouse=True)
def clean_db():
    drop_tables()
    migrate()
    yield
    drop_tables()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session
