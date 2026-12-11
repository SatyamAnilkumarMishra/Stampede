"""Unit tests for authentication and role guards (Feature F1)."""

from fastapi.testclient import TestClient


def test_register_customer_success(client: TestClient):
    """Register customer returns 201 with user details and no password."""
    response = client.post(
        "/auth/register",
        json={"email": "alice@example.com", "password": "password123"},
    )
    assert response.status_code == 201
    data = response.json()
    assert data["email"] == "alice@example.com"
    assert data["role"] == "customer"
    assert "id" in data
    assert "password" not in data
    assert "password_hash" not in data


def test_register_duplicate_email_returns_409(client: TestClient):
    """Attempting to register with an existing email returns HTTP 409 EMAIL_TAKEN."""
    client.post(
        "/auth/register",
        json={"email": "duplicate@example.com", "password": "password123"},
    )
    response = client.post(
        "/auth/register",
        json={"email": "duplicate@example.com", "password": "password123"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_TAKEN"


def test_register_short_password_returns_422(client: TestClient):
    """Passwords shorter than 8 characters are rejected by Pydantic validation."""
    response = client.post(
        "/auth/register",
        json={"email": "short@example.com", "password": "short"},
    )
    assert response.status_code == 422


def test_login_success_returns_jwt(client: TestClient):
    """Valid credentials return a signed JWT access token."""
    client.post(
        "/auth/register",
        json={"email": "bob@example.com", "password": "securepassword123"},
    )
    response = client.post(
        "/auth/login",
        json={"email": "bob@example.com", "password": "securepassword123"},
    )
    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert data["token_type"] == "bearer"
    assert data["user"]["email"] == "bob@example.com"


def test_login_invalid_password_returns_401(client: TestClient):
    """Invalid password returns 401 INVALID_CREDENTIALS."""
    client.post(
        "/auth/register",
        json={"email": "charlie@example.com", "password": "correctpassword"},
    )
    response = client.post(
        "/auth/login",
        json={"email": "charlie@example.com", "password": "wrongpassword"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_login_unknown_email_returns_uniform_401(client: TestClient):
    """Unknown email returns the exact same 401 message to prevent account enumeration."""
    response = client.post(
        "/auth/login",
        json={"email": "nobody@example.com", "password": "password123"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_me_endpoint_with_valid_token(client: TestClient):
    """GET /me extracts the authenticated user profile."""
    client.post(
        "/auth/register",
        json={"email": "dan@example.com", "password": "password123"},
    )
    login_resp = client.post(
        "/auth/login",
        json={"email": "dan@example.com", "password": "password123"},
    )
    token = login_resp.json()["access_token"]

    response = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["email"] == "dan@example.com"


def test_me_endpoint_unauthorized_without_token(client: TestClient):
    """Accessing protected endpoint without Bearer token returns 401."""
    response = client.get("/auth/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"


def test_customer_forbidden_from_organizer_endpoints(client: TestClient):
    """Role guard returns 403 when a customer attempts an organizer action."""
    client.post(
        "/auth/register",
        json={"email": "customer1@example.com", "password": "password123", "role": "customer"},
    )
    login_resp = client.post(
        "/auth/login",
        json={"email": "customer1@example.com", "password": "password123"},
    )
    token = login_resp.json()["access_token"]

    # Attempt to create an event
    response = client.post(
        "/events",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": "Concert",
            "venue": "Arena",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T10:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "tiers": [{"name": "GA", "total_quantity": 100, "base_price_cents": 5000}],
        },
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"
