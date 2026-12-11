"""Unit tests for Virtual Waiting Room & Token verification (Feature F4)."""

import uuid

from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.db.models import User, UserRole
from app.services.waiting_room_service import (
    create_admission_token,
    verify_admission_token,
)
from tests.conftest import TestingSessionLocal
from workers.admitter import admit_users_for_event


def create_test_customer() -> tuple[uuid.UUID, str]:
    """Helper to create a customer user and issue a JWT token."""
    db = TestingSessionLocal()
    user_id = uuid.uuid4()
    cust = User(
        id=user_id,
        email=f"user_{user_id.hex[:6]}@example.com",
        password_hash="dummy",
        role=UserRole.CUSTOMER,
    )
    db.add(cust)
    db.commit()
    db.close()
    token = create_access_token(str(user_id), "customer")
    return user_id, token


def setup_waiting_room_event(client: TestClient) -> tuple[str, str, str]:
    """Helper to create an event with waiting room enabled."""
    db = TestingSessionLocal()
    org_id = uuid.uuid4()
    org = User(
        id=org_id,
        email=f"org_{org_id.hex[:6]}@example.com",
        password_hash="dummy",
        role=UserRole.ORGANIZER,
    )
    db.add(org)
    db.commit()
    db.close()
    org_token = create_access_token(str(org_id), "organizer")

    resp = client.post(
        "/events",
        headers={"Authorization": f"Bearer {org_token}"},
        json={
            "name": "Mega Stadium Tour",
            "venue": "Coliseum",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T10:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "waiting_room_enabled": True,
            "waiting_room_admit_per_second": 5,
            "tiers": [{"name": "Floor", "total_quantity": 50, "base_price_cents": 10000}],
        },
    )
    assert resp.status_code == 201
    event_id = resp.json()["id"]
    tier_id = resp.json()["tiers"][0]["id"]

    pub = client.post(
        f"/events/{event_id}/publish", headers={"Authorization": f"Bearer {org_token}"}
    )
    assert pub.status_code == 200

    return event_id, tier_id, org_token


def test_admission_token_hmac_verification():
    """Verify HMAC token signing, tampering resistance, and expiration."""
    user_id = uuid.uuid4()
    event_id = uuid.uuid4()

    token = create_admission_token(user_id, event_id, ttl_seconds=600)
    valid, msg = verify_admission_token(token, user_id, event_id)
    assert valid is True
    assert msg == "Valid"

    # Tamper user_id
    different_user = uuid.uuid4()
    valid, msg = verify_admission_token(token, different_user, event_id)
    assert valid is False
    assert "mismatch" in msg.lower()

    # Tamper signature
    tampered = token[:-4] + "ffff"
    valid, msg = verify_admission_token(tampered, user_id, event_id)
    assert valid is False
    assert "signature" in msg.lower()

    # Expired token
    expired_token = create_admission_token(user_id, event_id, ttl_seconds=-10)
    valid, msg = verify_admission_token(expired_token, user_id, event_id)
    assert valid is False
    assert "expired" in msg.lower()


def test_join_waiting_room_and_status(client: TestClient):
    """Users join waiting room and receive deterministic positions."""
    event_id, _, _ = setup_waiting_room_event(client)
    _, token1 = create_test_customer()
    _, token2 = create_test_customer()

    # User 1 joins
    r1 = client.post(
        f"/events/{event_id}/waiting-room/join", headers={"Authorization": f"Bearer {token1}"}
    )
    assert r1.status_code == 200
    assert r1.json()["position"] == 1
    assert r1.json()["queue_length"] == 1

    # User 2 joins
    r2 = client.post(
        f"/events/{event_id}/waiting-room/join", headers={"Authorization": f"Bearer {token2}"}
    )
    assert r2.status_code == 200
    assert r2.json()["position"] == 2
    assert r2.json()["queue_length"] == 2

    # User 1 rejoins -> position must NOT change (NX rule)
    r1_rejoin = client.post(
        f"/events/{event_id}/waiting-room/join", headers={"Authorization": f"Bearer {token1}"}
    )
    assert r1_rejoin.status_code == 200
    assert r1_rejoin.json()["position"] == 1


def test_admitter_worker_batch_admission(client: TestClient, redis_client):
    """Admitter worker pops users from sorted set and issues admission tokens."""
    event_id, tier_id, _ = setup_waiting_room_event(client)
    user_id1, token1 = create_test_customer()

    # Join queue
    client.post(
        f"/events/{event_id}/waiting-room/join", headers={"Authorization": f"Bearer {token1}"}
    )

    # Initially in queue, not admitted
    status1 = client.get(
        f"/events/{event_id}/waiting-room/status", headers={"Authorization": f"Bearer {token1}"}
    )
    assert status1.json()["state"] == "queued"
    assert status1.json()["admission_token"] is None

    # Run admitter batch (admit 5 users)
    admitted = admit_users_for_event(redis_client, uuid.UUID(event_id), admit_count=5)
    assert str(user_id1) in admitted

    # Now status reports admitted with token
    status2 = client.get(
        f"/events/{event_id}/waiting-room/status", headers={"Authorization": f"Bearer {token1}"}
    )
    assert status2.json()["state"] == "admitted"
    adm_token = status2.json()["admission_token"]
    assert adm_token is not None

    # Now user can hold ticket using the X-Admission-Token header
    hold_resp = client.post(
        f"/events/{event_id}/holds",
        headers={
            "Authorization": f"Bearer {token1}",
            "X-Admission-Token": adm_token,
            "Idempotency-Key": "hold-adm-1",
        },
        json={"tier_id": tier_id, "quantity": 1},
    )
    assert hold_resp.status_code == 201


def test_hold_blocked_without_admission_token(client: TestClient):
    """When waiting room is enabled, holds without X-Admission-Token return 403 NOT_ADMITTED."""
    event_id, tier_id, _ = setup_waiting_room_event(client)
    _, token = create_test_customer()

    resp = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}"},
        json={"tier_id": tier_id, "quantity": 1},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "NOT_ADMITTED"
