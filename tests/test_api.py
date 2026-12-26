"""Pytest suite covering the MiniOps API and worker check logic.

All tests run against an isolated temporary SQLite database and mock DNS/HTTP
network calls so they never touch PostgreSQL or external websites.
"""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
import os
import socket

# Ensure importing app modules never requires a live PostgreSQL server or .env file.
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.main as api_main
from app.database import get_session
from app.models import CheckResult, MonitoredService
import worker.main as worker_main
from worker.main import check_service


@pytest.fixture()
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mock DNS lookups so SSRF checks behave deterministically offline."""
    dns_map = {
        "example.com": "93.184.216.34",
        "example.org": "93.184.216.34",
        "api.example.com": "93.184.216.34",
        "internal.example": "10.0.0.5",
        "metadata.example": "169.254.169.254",
    }

    def _mock_getaddrinfo(
        host: str,
        port: int,
        type: int = 0,  # noqa: A002
    ) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        ip = dns_map.get(host.lower())
        if ip is None:
            raise socket.gaierror(socket.EAI_NONAME, f"Unmapped test host: {host}")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", _mock_getaddrinfo)


@pytest.fixture()
def test_engine():
    """Provide a fresh in-memory SQLite engine with foreign-key cascades enabled."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    SQLModel.metadata.create_all(engine)
    try:
        yield engine
    finally:
        SQLModel.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture()
def client(
    test_engine,
    fake_dns: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None, None]:
    """Yield a FastAPI TestClient wired to the isolated in-memory test database."""

    def _override_get_session() -> Generator[Session, None, None]:
        with Session(test_engine) as session:
            yield session

    monkeypatch.setattr(api_main, "init_db", lambda: None)
    monkeypatch.setattr(api_main, "dispose_engine", lambda: None)
    monkeypatch.setattr(api_main, "check_database_connection", lambda: True)
    api_main.app.dependency_overrides[get_session] = _override_get_session

    try:
        with TestClient(api_main.app) as test_client:
            yield test_client
    finally:
        api_main.app.dependency_overrides.clear()


def test_health_endpoint(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_endpoint_ok_and_failure(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ok_response = client.get("/ready")
    assert ok_response.status_code == 200
    assert ok_response.json() == {"status": "ready", "database": "reachable"}

    monkeypatch.setattr(api_main, "check_database_connection", lambda: False)
    fail_response = client.get("/ready")
    assert fail_response.status_code == 503
    assert fail_response.json()["detail"] == "Database is unavailable."


def test_create_and_retrieve_service(client: TestClient) -> None:
    create_resp = client.post(
        "/api/v1/services",
        json={"name": "Example Site", "url": "https://example.com"},
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["name"] == "Example Site"
    assert created["url"] == "https://example.com/"
    assert created["enabled"] is True
    assert "created_at" in created

    get_resp = client.get(f"/api/v1/services/{created['id']}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == created["id"]


def test_list_services(client: TestClient) -> None:
    assert client.get("/api/v1/services").json() == []

    client.post("/api/v1/services", json={"name": "One", "url": "https://example.com"})
    client.post("/api/v1/services", json={"name": "Two", "url": "https://example.org"})

    response = client.get("/api/v1/services")
    assert response.status_code == 200
    items = response.json()
    assert [item["name"] for item in items] == ["One", "Two"]


def test_update_service_and_toggle_enabled(client: TestClient) -> None:
    created = client.post(
        "/api/v1/services",
        json={"name": "Initial", "url": "https://example.com"},
    ).json()

    patch_resp = client.patch(
        f"/api/v1/services/{created['id']}",
        json={"name": "Renamed", "url": "https://api.example.com/health", "enabled": False},
    )
    assert patch_resp.status_code == 200
    updated = patch_resp.json()
    assert updated["name"] == "Renamed"
    assert updated["url"] == "https://api.example.com/health"
    assert updated["enabled"] is False

    # Explicit null on a non-nullable field must be rejected.
    null_resp = client.patch(
        f"/api/v1/services/{created['id']}",
        json={"enabled": None},
    )
    assert null_resp.status_code == 422


def test_delete_service_cascades_checks(client: TestClient, test_engine) -> None:
    created = client.post(
        "/api/v1/services",
        json={"name": "Temp", "url": "https://example.com"},
    ).json()
    service_id = created["id"]

    with Session(test_engine) as session:
        session.add(
            CheckResult(
                service_id=service_id,
                is_up=True,
                status_code=200,
                response_time_ms=42.5,
            )
        )
        session.commit()

    delete_resp = client.delete(f"/api/v1/services/{service_id}")
    assert delete_resp.status_code == 204
    assert client.get(f"/api/v1/services/{service_id}").status_code == 404
    assert client.get(f"/api/v1/services/{service_id}/checks").status_code == 404

    with Session(test_engine) as session:
        assert session.get(CheckResult, 1) is None


def test_service_not_found_responses(client: TestClient) -> None:
    assert client.get("/api/v1/services/999").status_code == 404
    assert client.patch("/api/v1/services/999", json={"enabled": False}).status_code == 404
    assert client.delete("/api/v1/services/999").status_code == 404
    assert client.get("/api/v1/services/999/checks").status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "   ", "url": "https://example.com"},
        {"name": "Bad Scheme", "url": "ftp://example.com/file"},
        {"name": "Localhost", "url": "http://localhost:8000/health"},
        {"name": "Loopback IP", "url": "http://127.0.0.1:8080"},
        {"name": "IPv6 Loopback", "url": "http://[::1]:8000"},
        {"name": "IPv4-mapped Loopback", "url": "http://[::ffff:127.0.0.1]/"},
        {"name": "Link-Local Metadata", "url": "http://169.254.169.254/latest/meta-data/"},
        {"name": "Private DNS Target", "url": "http://internal.example/admin"},
        {"name": "Credentials in URL", "url": "https://user:pass@example.com"},
        {"name": "Internal Suffix", "url": "http://service.internal/status"},
    ],
)
def test_invalid_service_input_rejected(client: TestClient, payload: dict[str, str]) -> None:
    response = client.post("/api/v1/services", json=payload)
    assert response.status_code == 422


def test_monitoring_history_order_and_limit(client: TestClient, test_engine) -> None:
    created = client.post(
        "/api/v1/services",
        json={"name": "History Target", "url": "https://example.com"},
    ).json()
    service_id = created["id"]

    base_time = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    with Session(test_engine) as session:
        for offset in range(3):
            session.add(
                CheckResult(
                    service_id=service_id,
                    is_up=(offset != 1),
                    status_code=200 if offset != 1 else 503,
                    response_time_ms=10.0 + offset,
                    error_message=None if offset != 1 else "Unexpected HTTP status 503",
                    checked_at=base_time + timedelta(seconds=offset * 30),
                )
            )
        session.commit()

    resp = client.get(f"/api/v1/services/{service_id}/checks?limit=2")
    assert resp.status_code == 200
    checks = resp.json()
    assert len(checks) == 2
    assert checks[0]["response_time_ms"] == 12.0
    assert checks[0]["is_up"] is True
    assert checks[1]["response_time_ms"] == 11.0
    assert checks[1]["is_up"] is False


def test_worker_check_service_mocked_http(fake_dns: None) -> None:  # noqa: ARG001
    service = MonitoredService(id=1, name="Example", url="https://example.com/")
    body_read = False
    stream_closed = False

    class _TrackingStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal body_read
            body_read = True
            yield b"large response body"

        def close(self) -> None:
            nonlocal stream_closed
            stream_closed = True

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://example.com/"
        return httpx.Response(200, stream=_TrackingStream())

    with httpx.Client(
        transport=httpx.MockTransport(_ok_handler),
        follow_redirects=False,
    ) as client:
        result = check_service(service, client)
    assert result.is_up is True
    assert result.status_code == 200
    assert result.error_message is None
    assert result.response_time_ms is not None
    assert body_read is False
    assert stream_closed is True

    def _redirect_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"Location": "http://127.0.0.1/secret"})

    with httpx.Client(
        transport=httpx.MockTransport(_redirect_handler),
        follow_redirects=False,
    ) as client:
        redirect_result = check_service(service, client)
    assert redirect_result.is_up is False
    assert redirect_result.status_code == 301
    assert "not followed" in (redirect_result.error_message or "")

    def _timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    with httpx.Client(
        transport=httpx.MockTransport(_timeout_handler),
        follow_redirects=False,
    ) as client:
        timeout_result = check_service(service, client)
    assert timeout_result.is_up is False
    assert timeout_result.status_code is None
    assert timeout_result.error_message == "Request timed out"


def test_worker_blocks_private_dns_before_request(fake_dns: None) -> None:  # noqa: ARG001
    service = MonitoredService(id=2, name="Rebound", url="http://internal.example/")
    called = False

    def _should_not_run(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    with httpx.Client(
        transport=httpx.MockTransport(_should_not_run),
        follow_redirects=False,
    ) as client:
        result = check_service(service, client)

    assert called is False
    assert result.is_up is False
    assert result.status_code is None
    assert "blocked" in (result.error_message or "").lower()


def test_worker_waits_for_required_tables_without_initializing_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    waited_intervals: list[float] = []

    monkeypatch.setattr(worker_main, "get_engine", lambda: empty_engine)
    worker_main._stop_event.clear()

    def _fake_wait(timeout: float = 0) -> bool:
        waited_intervals.append(timeout)
        # Create tables after the first retry delay to simulate API startup finishing.
        SQLModel.metadata.create_all(empty_engine)
        return False

    monkeypatch.setattr(worker_main._stop_event, "wait", _fake_wait)
    try:
        assert worker_main._wait_for_database_tables() is True
        assert waited_intervals == [worker_main.STARTUP_RETRY_SECONDS]
    finally:
        SQLModel.metadata.drop_all(empty_engine)
        empty_engine.dispose()


def test_worker_save_handles_missing_service_without_detached_error(
    test_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reproduces rollback/session-close path; must not raise DetachedInstanceError."""
    monkeypatch.setattr(worker_main, "get_engine", lambda: test_engine)
    outcome = worker_main.CheckOutcome(
        service_id=999,
        is_up=False,
        status_code=503,
        response_time_ms=12.5,
        error_message="Unexpected HTTP status 503",
        checked_at=datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
    )

    saved = worker_main._save_check_result(outcome)
    assert saved is False
    assert outcome.service_id == 999
    assert outcome.is_up is False


def test_worker_run_check_cycle_persists_200_and_404_without_detached_error(
    test_engine,
    fake_dns: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runs the full cycle against a real SQLAlchemy Session (expire_on_commit=True)."""
    with Session(test_engine) as session:
        ok_service = MonitoredService(name="Healthy", url="https://example.com/")
        missing_service = MonitoredService(name="Missing", url="https://example.org/missing")
        session.add(ok_service)
        session.add(missing_service)
        session.commit()
        session.refresh(ok_service)
        session.refresh(missing_service)
        ok_id = ok_service.id
        missing_id = missing_service.id

    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://example.com/":
            return httpx.Response(200, text="ok")
        if str(request.url) == "https://example.org/missing":
            return httpx.Response(404, text="not found")
        raise AssertionError(f"Unexpected URL: {request.url}")

    real_client = httpx.Client

    def _mock_client_factory(**kwargs):
        assert kwargs.get("follow_redirects") is False
        return real_client(transport=httpx.MockTransport(_handler), **kwargs)

    monkeypatch.setattr(worker_main, "get_engine", lambda: test_engine)
    monkeypatch.setattr(worker_main.httpx, "Client", _mock_client_factory)
    worker_main._stop_event.clear()

    # Before the fix, reading result.is_up after session.commit() raised DetachedInstanceError.
    worker_main.run_check_cycle(timeout_seconds=5.0)

    with Session(test_engine) as session:
        results = list(
            session.exec(select(CheckResult).order_by(CheckResult.service_id.asc())).all()
        )

    assert len(results) == 2

    ok_result, missing_result = results
    assert ok_result.service_id == ok_id
    assert ok_result.is_up is True
    assert ok_result.status_code == 200
    assert ok_result.error_message is None
    assert ok_result.response_time_ms is not None

    assert missing_result.service_id == missing_id
    assert missing_result.is_up is False
    assert missing_result.status_code == 404
    assert missing_result.error_message == "Unexpected HTTP status 404"
    assert missing_result.response_time_ms is not None
