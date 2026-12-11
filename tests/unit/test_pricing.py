"""Unit tests for Dynamic Pricing Engine & Pure Math Formulas (Feature F5)."""

import uuid

from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.db.models import PricingSnapshot, User, UserRole
from app.services.pricing_service import calculate_dynamic_pricing
from tests.conftest import TestingSessionLocal
from workers.pricing_worker import tick_pricing


def setup_pricing_event(client: TestClient) -> tuple[str, str, str]:
    """Helper to set up an event with dynamic pricing enabled."""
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
            "name": "Electronic Beats",
            "venue": "Warehouse",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T10:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "tiers": [
                {
                    "name": "Tier 1",
                    "total_quantity": 100,
                    "base_price_cents": 5000,
                    "min_multiplier": 1.0,
                    "max_multiplier": 2.0,
                    "pricing_enabled": True,
                }
            ],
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


def test_pricing_pure_math_formula_clamping_and_smoothing():
    """Verify bounds clamping and step-smoothing in calculate_dynamic_pricing."""
    # 1. Zero velocity, 100% available -> Multiplier remains at min_multiplier (1.0)
    mult, price, scarcity, v_ratio = calculate_dynamic_pricing(
        base_price_cents=5000,
        min_multiplier=1.0,
        max_multiplier=2.0,
        velocity=0,
        target_velocity=60,
        available=100,
        total=100,
        current_multiplier=1.0,
        max_step_percent=10.0,
    )
    assert mult == 1.0
    assert price == 5000
    assert scarcity == 0.0
    assert v_ratio == 0.0

    # 2. Maximum surge: 120 holds/min, 0 tickets available
    # Raw target = 1.0 + (0.8 * 1.0) + (0.6 * 1.0) = 2.4 -> Clamped to max 2.0
    # But current_multiplier is 1.0, so smoothed step is capped at 1.0 + 10% = 1.10!
    mult_step1, price_step1, _, _ = calculate_dynamic_pricing(
        base_price_cents=5000,
        min_multiplier=1.0,
        max_multiplier=2.0,
        velocity=120,
        target_velocity=60,
        available=0,
        total=100,
        current_multiplier=1.0,
        max_step_percent=10.0,
    )
    assert mult_step1 == 1.10
    assert price_step1 == 5500

    # 3. Next step from 1.10 toward target 2.0: max step is 1.10 + (1.10 * 0.1) = 1.21
    mult_step2, _, _, _ = calculate_dynamic_pricing(
        base_price_cents=5000,
        min_multiplier=1.0,
        max_multiplier=2.0,
        velocity=120,
        target_velocity=60,
        available=0,
        total=100,
        current_multiplier=1.10,
        max_step_percent=10.0,
    )
    assert mult_step2 == 1.21


def test_pricing_worker_tick_and_endpoint(client: TestClient, redis_client):
    """Verify pricing worker updates Redis and writes snapshots queried by GET /pricing."""
    event_id, tier_id, _ = setup_pricing_event(client)
    db = TestingSessionLocal()

    # Simulate surge demand: inject 60 timestamps into demand:{tier_id}
    import time

    now_ms = int(time.time() * 1000)
    for i in range(60):
        redis_client.zadd(f"demand:{tier_id}", {f"h_{i}": now_ms})

    # Run pricing worker tick
    snapshots = tick_pricing(db, redis_client, record_snapshot=True)
    assert len(snapshots) == 1
    assert snapshots[0]["multiplier"] > 1.0

    # Check database snapshot row
    db_snaps = db.query(PricingSnapshot).filter(PricingSnapshot.tier_id == uuid.UUID(tier_id)).all()
    assert len(db_snaps) >= 1
    db.close()

    # Query GET /events/{id}/pricing
    resp = client.get(f"/events/{event_id}/pricing?minutes=30")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["tiers"]) == 1
    tier_data = data["tiers"][0]
    assert tier_data["current_price_cents"] > 5000
    assert len(tier_data["history"]) >= 1


def test_price_locked_at_hold_time(client: TestClient, redis_client):
    """A hold created at 1.0x remains 1.0x even after dynamic price surges to 1.5x."""
    event_id, tier_id, _ = setup_pricing_event(client)

    db = TestingSessionLocal()
    cust_id = uuid.uuid4()
    cust = User(
        id=cust_id, email="cust_lock@example.com", password_hash="dummy", role=UserRole.CUSTOMER
    )
    db.add(cust)
    db.commit()
    db.close()
    token = create_access_token(str(cust_id), "customer")

    # 1. Customer creates hold at initial price (5000 cents)
    hold_resp = client.post(
        f"/events/{event_id}/holds",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "price-lock-1"},
        json={"tier_id": tier_id, "quantity": 1},
    )
    assert hold_resp.status_code == 201
    hold_id = hold_resp.json()["hold_id"]
    assert hold_resp.json()["unit_price_cents"] == 5000

    # 2. Simulate price surge in Redis to 8000 cents (1.6x)
    redis_client.hset(
        f"pricing:{tier_id}",
        mapping={"multiplier": "1.6", "price_cents": "8000"},
    )

    # 3. Customer checks their hold: price must STILL be locked at 5000 cents!
    get_resp = client.get(f"/holds/{hold_id}", headers={"Authorization": f"Bearer {token}"})
    assert get_resp.status_code == 200
    assert get_resp.json()["unit_price_cents"] == 5000
    assert get_resp.json()["total_cents"] == 5000
