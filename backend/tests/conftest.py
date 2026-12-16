from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.seeds import load_sources


@pytest.fixture
def settings(session: Session, tmp_path) -> Settings:
    config = Settings(raw_data_path=tmp_path / "raw")
    load_sources(session, config.source_config_path)
    session.commit()
    return config


@pytest.fixture
def session_factory() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture
def session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as db_session:
        yield db_session


@pytest.fixture
def client(session_factory: sessionmaker[Session], monkeypatch) -> Iterator[TestClient]:
    monkeypatch.setattr(get_settings(), "auto_collect", False)
    def override_get_db() -> Iterator[Session]:
        with session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def public_site(monkeypatch):
    pages = {}
    requests = []

    def handler(request):
        url = str(request.url)
        requests.append(url)
        if request.url.path == "/robots.txt" and url not in pages:
            return httpx.Response(404)
        body = pages[url]
        if isinstance(body, int):
            return httpx.Response(body)
        return httpx.Response(200, content=body)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    return pages, requests
