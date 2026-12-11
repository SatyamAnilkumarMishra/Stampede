"""Unit tests for /health and /ready endpoints and context middleware."""

from unittest.mock import patch

from fastapi.testclient import TestClient


def test_health_endpoint_returns_200(client: TestClient):
    """Verify /health returns HTTP 200 and standard payload."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "app": "stampede"}


def test_health_middleware_injects_headers(client: TestClient):
    """Verify middleware injects X-Request-Id and X-Response-Time-Ms headers."""
    response = client.get("/health")
    assert "x-request-id" in response.headers
    assert "x-response-time-ms" in response.headers


def test_ready_endpoint_healthy(client: TestClient):
    """Verify /ready returns HTTP 200 when all dependencies report ready."""
    with (
        patch("app.routers.health.check_db_ready", return_value=True),
        patch("app.routers.health.check_redis_ready", return_value=True),
    ):
        response = client.get("/ready")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ready"
        assert data["dependencies"]["postgres"] == "connected"
        assert data["dependencies"]["redis"] == "connected"


def test_ready_endpoint_degraded_when_db_down(client: TestClient):
    """Verify /ready returns HTTP 503 if Postgres fails."""
    with (
        patch("app.routers.health.check_db_ready", return_value=False),
        patch("app.routers.health.check_redis_ready", return_value=True),
    ):
        response = client.get("/ready")
        assert response.status_code == 503
        data = response.json()
        assert data["status"] == "degraded"
        assert data["dependencies"]["postgres"] == "unreachable"
        assert data["dependencies"]["redis"] == "connected"


def test_ready_endpoint_degraded_when_redis_down(client: TestClient):
    """Verify /ready returns HTTP 503 if Redis fails."""
    with (
        patch("app.routers.health.check_db_ready", return_value=True),
        patch("app.routers.health.check_redis_ready", return_value=False),
    ):
        response = client.get("/ready")
        assert response.status_code == 503
        data = response.json()
        assert data["status"] == "degraded"
        assert data["dependencies"]["postgres"] == "connected"
        assert data["dependencies"]["redis"] == "unreachable"
