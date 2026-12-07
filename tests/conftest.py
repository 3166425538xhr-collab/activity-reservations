"""Isolated database fixtures for repeatable API tests."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend import models  # noqa: F401


@pytest.fixture
def client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    import backend.main as main_module
    monkeypatch.setattr(main_module, "engine", engine)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def booking_payload():
    return {
        "event_name": "Python Study Group",
        "room_name": "Room A",
        "organizer": "Alex Chen",
        "starts_at": "2030-04-10T10:00:00+08:00",
        "ends_at": "2030-04-10T11:00:00+08:00",
        "attendees": 12,
    }
