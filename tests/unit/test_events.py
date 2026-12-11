"""Unit tests for event lifecycle management and state transitions (Features F2, F3)."""

from fastapi.testclient import TestClient


def create_organizer_and_login(client: TestClient) -> str:
    """Helper to register an organizer and return their JWT token."""
    client.post(
        "/auth/register",
        json={"email": "organizer@example.com", "password": "password123", "role": "organizer"},
    )
    login_resp = client.post(
        "/auth/login",
        json={"email": "organizer@example.com", "password": "password123"},
    )
    return login_resp.json()["access_token"]


def test_organizer_create_event_draft(client: TestClient):
    """Organizer successfully creates an event in draft status."""
    token = create_organizer_and_login(client)
    response = client.post(
        "/events",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": "Summer Rock Festival",
            "description": "Annual open air music event",
            "venue": "Grand Amphitheater",
            "starts_at": "2026-12-01T18:00:00Z",
            "sale_starts_at": "2026-11-01T09:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "tiers": [
                {"name": "General Admission", "total_quantity": 50, "base_price_cents": 5000},
                {"name": "VIP Pass", "total_quantity": 10, "base_price_cents": 15000},
            ],
        },
    )
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "draft"
    assert len(data["tiers"]) == 2
    assert data["tiers"][0]["available_quantity"] == 50
    assert data["tiers"][1]["available_quantity"] == 10


def test_event_lifecycle_transitions(client: TestClient):
    """Verify valid state transitions: draft -> on_sale -> paused -> on_sale -> cancelled."""
    token = create_organizer_and_login(client)

    # 1. Create Draft
    create_resp = client.post(
        "/events",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": "Jazz Night",
            "venue": "Club",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T09:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "tiers": [{"name": "Standard", "total_quantity": 20, "base_price_cents": 2500}],
        },
    )
    event_id = create_resp.json()["id"]

    # 2. Publish (draft -> on_sale)
    pub_resp = client.post(
        f"/events/{event_id}/publish", headers={"Authorization": f"Bearer {token}"}
    )
    assert pub_resp.status_code == 200
    assert pub_resp.json()["status"] == "on_sale"

    # 3. Pause (on_sale -> paused)
    pause_resp = client.post(
        f"/events/{event_id}/pause", headers={"Authorization": f"Bearer {token}"}
    )
    assert pause_resp.status_code == 200
    assert pause_resp.json()["status"] == "paused"

    # 4. Resume (paused -> on_sale)
    resume_resp = client.post(
        f"/events/{event_id}/resume", headers={"Authorization": f"Bearer {token}"}
    )
    assert resume_resp.status_code == 200
    assert resume_resp.json()["status"] == "on_sale"

    # 5. Cancel (on_sale -> cancelled)
    cancel_resp = client.post(
        f"/events/{event_id}/cancel", headers={"Authorization": f"Bearer {token}"}
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"


def test_illegal_transition_returns_409(client: TestClient):
    """
    Attempting an illegal transition (e.g. cancelled -> on_sale)
    returns HTTP 409 INVALID_TRANSITION.
    """
    token = create_organizer_and_login(client)

    create_resp = client.post(
        "/events",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": "Acoustic Solo",
            "venue": "Lounge",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T09:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "tiers": [{"name": "Standard", "total_quantity": 10, "base_price_cents": 2000}],
        },
    )
    event_id = create_resp.json()["id"]

    # Cancel directly from draft
    client.post(f"/events/{event_id}/cancel", headers={"Authorization": f"Bearer {token}"})

    # Now attempt to resume/publish from cancelled
    illegal_resp = client.post(
        f"/events/{event_id}/publish", headers={"Authorization": f"Bearer {token}"}
    )
    assert illegal_resp.status_code == 409
    assert illegal_resp.json()["error"]["code"] == "INVALID_TRANSITION"
