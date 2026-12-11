"""Unit tests for atomic inventory holds and expiry (Features F6, F9, F11)."""

import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.db.models import User, UserRole
from tests.conftest import TestingSessionLocal
from workers.expiry_worker import process_expired_holds


def setup_event(
    client: TestClient, total_quantity: int = 10, limit: int = 4
) -> tuple[str, str, str]:
    """Helper to register organizer, create and publish an event."""
    db = TestingSessionLocal()
    organizer = User(
        email=f"org_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="dummy",
        role=UserRole.ORGANIZER,
    )
    db.add(organizer)
    db.commit()
    db.refresh(organizer)
    db.close()

    org_token = create_access_token(str(organizer.id), "organizer")

    create_resp = client.post(
        "/events",
        headers={"Authorization": f"Bearer {org_token}"},
        json={
            "name": "Live Concert",
            "venue": "Grand Hall",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T10:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "per_user_ticket_limit": limit,
            "tiers": [
                {
                    "name": "General Admission",
                    "total_quantity": total_quantity,
                    "base_price_cents": 5000,
                }
            ],
        },
    )
    assert create_resp.status_code == 201
    event_data = create_resp.json()
    event_id = event_data["id"]
    tier_id = event_data["tiers"][0]["id"]

    pub_resp = client.post(
        f"/events/{event_id}/publish", headers={"Authorization": f"Bearer {org_token}"}
    )
    assert pub_resp.status_code == 200

    return event_id, tier_id, org_token


def create_customer_token() -> str:
    """Helper to create a customer user and issue a JWT token."""
    db = TestingSessionLocal()
    customer = User(
        email=f"cust_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="dummy",
        role=UserRole.CUSTOMER,
    )
    db.add(customer)
    db.commit()
    db.refresh(customer)
    db.close()
    return create_access_token(str(customer.id), "customer")


def test_create_hold_atomic_success(client: TestClient, redis_client):
    """Customer holds 2 tickets. Stock decreases from 10 to 8 atomically."""
    event_id, tier_id, _ = setup_event(client, total_quantity=10)
    token = create_customer_token()

    response = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "test-key-1"},
        json={"tier_id": tier_id, "quantity": 2},
    )
    assert response.status_code == 201
    data = response.json()
    assert data["quantity"] == 2
    assert data["unit_price_cents"] == 5000
    assert data["total_cents"] == 10000
    assert data["state"] == "active"

    # Verify Redis stock decremented
    assert int(redis_client.get(f"stock:{tier_id}")) == 8


def test_duplicate_active_hold_on_same_tier_rejected(client: TestClient):
    """A customer cannot create a second active hold on the same tier."""
    event_id, tier_id, _ = setup_event(client, total_quantity=10)
    token = create_customer_token()

    # First hold succeeds
    r1 = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "key-1"},
        json={"tier_id": tier_id, "quantity": 1},
    )
    assert r1.status_code == 201

    # Second hold with different idempotency key returns 409 ACTIVE_HOLD_EXISTS
    r2 = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "key-2"},
        json={"tier_id": tier_id, "quantity": 1},
    )
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "ACTIVE_HOLD_EXISTS"


def test_hold_exceeding_stock_rejected(client: TestClient):
    """Attempting to hold more tickets than available returns INSUFFICIENT_STOCK."""
    event_id, tier_id, _ = setup_event(client, total_quantity=5)
    token = create_customer_token()

    response = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}"},
        json={"tier_id": tier_id, "quantity": 6},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INSUFFICIENT_STOCK"


def test_hold_exceeding_user_limit_rejected(client: TestClient):
    """Attempting to hold more tickets than per_user_ticket_limit returns USER_LIMIT_EXCEEDED."""
    event_id, tier_id, _ = setup_event(client, total_quantity=10, limit=2)
    token = create_customer_token()

    response = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}"},
        json={"tier_id": tier_id, "quantity": 3},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "USER_LIMIT_EXCEEDED"


def test_idempotency_key_returns_cached_hold_without_double_decrement(
    client: TestClient, redis_client
):
    """
    Submitting the same Idempotency-Key returns the original hold
    and does not decrease stock twice.
    """
    event_id, tier_id, _ = setup_event(client, total_quantity=10)
    token = create_customer_token()
    idem_key = "idemp-uuid-12345"

    resp1 = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": idem_key},
        json={"tier_id": tier_id, "quantity": 2},
    )
    assert resp1.status_code == 201
    hold_id_1 = resp1.json()["hold_id"]
    assert int(redis_client.get(f"stock:{tier_id}")) == 8

    # Second call with identical key
    resp2 = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": idem_key},
        json={"tier_id": tier_id, "quantity": 2},
    )
    assert resp2.status_code == 201
    assert resp2.json()["hold_id"] == hold_id_1
    # Stock must STILL be 8!
    assert int(redis_client.get(f"stock:{tier_id}")) == 8


def test_voluntary_release_returns_stock(client: TestClient, redis_client):
    """DELETE /holds/{id} releases tickets back to the available pool."""
    event_id, tier_id, _ = setup_event(client, total_quantity=10)
    token = create_customer_token()

    resp = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}"},
        json={"tier_id": tier_id, "quantity": 3},
    )
    hold_id = resp.json()["hold_id"]
    assert int(redis_client.get(f"stock:{tier_id}")) == 7

    # Release hold
    del_resp = client.delete(f"/holds/{hold_id}", headers={"Authorization": f"Bearer {token}"})
    assert del_resp.status_code == 204

    # Stock is restored to 10
    assert int(redis_client.get(f"stock:{tier_id}")) == 10
    # Hold key is deleted
    assert not redis_client.exists(f"hold:{hold_id}")


def test_expiry_worker_reclaims_expired_hold(client: TestClient, redis_client):
    """Expiry worker finds hold in holds_expiry and returns tickets to stock."""
    event_id, tier_id, _ = setup_event(client, total_quantity=10)
    token = create_customer_token()

    resp = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}"},
        json={"tier_id": tier_id, "quantity": 4},
    )
    hold_id = resp.json()["hold_id"]
    assert int(redis_client.get(f"stock:{tier_id}")) == 6

    # Simulate time passing beyond hold expiration
    future_ms = int(datetime.now(UTC).timestamp() * 1000) + (400 * 1000)
    released_ids = process_expired_holds(redis_client, now_ms=future_ms)

    assert hold_id in released_ids
    assert int(redis_client.get(f"stock:{tier_id}")) == 10
    assert not redis_client.exists(f"hold:{hold_id}")


def test_rate_limiter_blocks_request_burst(client: TestClient):
    """More than 10 hold requests in 10 seconds triggers HTTP 429 RATE_LIMITED."""
    event_id, tier_id, _ = setup_event(client, total_quantity=100)
    token = create_customer_token()

    for i in range(10):
        # Even if individual holds fail business logic or succeed, rate limiter records attempt
        client.post(
            f"/events/{event_id}/holds",
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": f"key-{i}"},
            json={"tier_id": tier_id, "quantity": 1},
        )

    # 11th request triggers rate limit
    r11 = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "key-11"},
        json={"tier_id": tier_id, "quantity": 1},
    )
    assert r11.status_code == 429
    assert r11.json()["error"]["code"] == "RATE_LIMITED"
    assert "retry_after" in r11.json()["error"]["details"]
