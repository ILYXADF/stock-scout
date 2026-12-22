from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.api.health import get_redis_client
from app.api.rules import get_evaluation_runner
from app.db import Base, get_db
from app.main import app
from app.services.market_data import CachedMarketDataService, MockMarketDataProvider
from app.workers.tasks import run_evaluation_cycle


class FakeRedis:
    """Minimal in-memory Redis substitute for isolated tests."""

    def __init__(self, *, healthy: bool = True) -> None:
        self.store: dict[str, bytes] = {}
        self.healthy = healthy

    def ping(self) -> bool:
        if not self.healthy:
            raise ConnectionError("Redis unavailable")
        return True

    def get(self, key: str) -> bytes | None:
        return self.store.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:  # noqa: ARG002
        self.store[key] = value.encode()
        return True

    def close(self) -> None:
        return None


@pytest.fixture
def test_engine(tmp_path: Path) -> Generator[Engine, None, None]:
    db_file = tmp_path / "test.db"
    engine = create_engine(
        f"sqlite+pysqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    try:
        yield engine
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture
def session_factory(test_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=test_engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )


@pytest.fixture
def db_session(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    with session_factory() as session:
        yield session


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def client(
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
) -> Generator[TestClient, None, None]:
    def override_get_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    def override_get_redis() -> Generator[FakeRedis, None, None]:
        yield fake_redis

    def override_runner():
        service = CachedMarketDataService(
            provider=MockMarketDataProvider(),
            redis_client=fake_redis,  # type: ignore[arg-type]
            cache_ttl_seconds=30,
        )
        return lambda price_overrides=None: run_evaluation_cycle(
            session_factory=session_factory,
            market_data_service=service,
            enqueue_email_fn=lambda _event_id: None,
            price_overrides=price_overrides,
        )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_redis_client] = override_get_redis
    app.dependency_overrides[get_evaluation_runner] = override_runner

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
