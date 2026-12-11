"""Pytest configuration and global test fixtures."""

from collections.abc import Generator
from pathlib import Path

import fakeredis
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.deps import get_db
from app.db.models import Base
from app.main import create_app
from app.redis.client import get_redis_client
from app.redis.scripts.loader import load_scripts

TEST_DB_PATH = Path(__file__).parent / "test_stampede.db"
TEST_DATABASE_URL = f"sqlite:///{TEST_DB_PATH}"

test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 30.0},
    pool_size=50,
    max_overflow=50,
)


@event.listens_for(test_engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    """Enable Write-Ahead Logging (WAL) for high concurrency in SQLite."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

# Shared thread-safe in-memory Redis mock with Lua scripting support
shared_fake_redis = fakeredis.FakeRedis(decode_responses=True)
load_scripts(shared_fake_redis)


@pytest.fixture(autouse=True)
def prepare_test_environment():
    """Create all DB tables and flush Redis state before each test."""
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    shared_fake_redis.flushall()
    load_scripts(shared_fake_redis)
    yield
    Base.metadata.drop_all(bind=test_engine)
    shared_fake_redis.flushall()


@pytest.fixture
def redis_client():
    """Fixture providing direct access to the Redis client used by the test client."""
    return shared_fake_redis


mock_redis = redis_client


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    """Provide a clean database session for direct test assertions."""
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


db = db_session


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    """Fixture providing a TestClient with database and Redis dependencies overridden."""
    app = create_app()

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    def override_get_redis_client():
        return shared_fake_redis

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_redis_client] = override_get_redis_client
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
