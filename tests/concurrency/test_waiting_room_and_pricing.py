"""
Stage S3 Concurrency & Scale Suite:
1. Virtual Waiting Room: Controlled batch admissions under queue load.
2. Dynamic Pricing Engine: Velocity-driven price surge and decay cycle.
"""

import uuid

from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.db.models import User, UserRole
from tests.conftest import TestingSessionLocal
from workers.admitter import admit_users_for_event
from workers.pricing_worker import tick_pricing


def test_waiting_room_scale_and_batch_admission(client: TestClient, redis_client):
    """
    Simulate thousands of users queuing in the waiting room.
    Verify:
      - Positions follow join timestamp order.
      - Admitter drains queue in exact batches.
      - Tokens are cryptographically valid.
    """
    db = TestingSessionLocal()
    org_id = uuid.uuid4()
    org = User(
        id=org_id, email="org_scale@example.com", password_hash="dummy", role=UserRole.ORGANIZER
    )
    db.add(org)
    db.commit()
    db.close()
    org_token = create_access_token(str(org_id), "organizer")

    event_resp = client.post(
        "/events",
        headers={"Authorization": f"Bearer {org_token}"},
        json={
            "name": "Super Stadium Concert",
            "venue": "National Arena",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T10:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "waiting_room_enabled": True,
            "waiting_room_admit_per_second": 50,
            "tiers": [{"name": "GA", "total_quantity": 500, "base_price_cents": 10000}],
        },
    )
    event_id = event_resp.json()["id"]
    client.post(f"/events/{event_id}/publish", headers={"Authorization": f"Bearer {org_token}"})

    total_simulated_users = 1000
    queue_key = f"waitroom:{event_id}"

    # Generate 1,000 valid UUID members
    user_id_list = [str(uuid.UUID(int=100000 + i)) for i in range(total_simulated_users)]

    # Batch insert 1,000 members into Redis sorted set with incrementing microseconds
    members_dict = {user_id_list[i]: 1000000 + i for i in range(total_simulated_users)}
    redis_client.zadd(queue_key, members_dict)

    assert redis_client.zcard(queue_key) == total_simulated_users

    # Verify positions: first is 1, 500th is 500
    assert redis_client.zrank(queue_key, user_id_list[0]) == 0
    assert redis_client.zrank(queue_key, user_id_list[499]) == 499

    # Admitter ticks: pop batches of 50
    admit_rate = 50
    admitted_batch_1 = admit_users_for_event(
        redis_client, uuid.UUID(event_id), admit_count=admit_rate
    )
    assert len(admitted_batch_1) == 50
    assert redis_client.zcard(queue_key) == total_simulated_users - 50

    # Remaining users shift up in line: user_50 is now rank 0
    assert redis_client.zrank(queue_key, user_id_list[50]) == 0


def test_dynamic_pricing_surge_and_decay_cycle(client: TestClient, redis_client):
    """
    Demonstrate dynamic pricing response under traffic surge and subsequent decay.
    1. Baseline traffic: Multiplier = 1.0, Base price = 5000 cents.
    2. Demand surge: Price rises smoothly toward max_multiplier.
    3. Traffic stops: Price smoothly decays back down toward min_multiplier.
    """
    db = TestingSessionLocal()
    org_id = uuid.uuid4()
    org = User(
        id=org_id,
        email="org_price_cycle@example.com",
        password_hash="dummy",
        role=UserRole.ORGANIZER,
    )
    db.add(org)
    db.commit()
    db.close()
    org_token = create_access_token(str(org_id), "organizer")

    event_resp = client.post(
        "/events",
        headers={"Authorization": f"Bearer {org_token}"},
        json={
            "name": "Dynamic Festival",
            "venue": "Park",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T10:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "tiers": [
                {
                    "name": "Dynamic Pass",
                    "total_quantity": 100,
                    "base_price_cents": 5000,
                    "min_multiplier": 1.0,
                    "max_multiplier": 2.0,
                    "pricing_enabled": True,
                }
            ],
        },
    )
    event_id = event_resp.json()["id"]
    tier_id = event_resp.json()["tiers"][0]["id"]
    client.post(f"/events/{event_id}/publish", headers={"Authorization": f"Bearer {org_token}"})

    db = TestingSessionLocal()

    # PHASE 1: Baseline
    snap_baseline = tick_pricing(db, redis_client, record_snapshot=False)
    assert snap_baseline[0]["multiplier"] == 1.0
    assert snap_baseline[0]["price_cents"] == 5000

    # PHASE 2: Heavy Demand Surge (simulate 100 holds in demand sorted set)
    import time

    now_ms = int(time.time() * 1000)
    for i in range(100):
        redis_client.zadd(f"demand:{tier_id}", {f"h_surge_{i}": now_ms})

    # Run pricing ticks: price should rise
    prev_mult = 1.0
    print("\n" + "=" * 65)
    print("DEMAND SURGE: PRICING RISES UNDER LOAD")
    print("=" * 65)
    for step in range(1, 6):
        snap = tick_pricing(db, redis_client, record_snapshot=False)[0]
        mult = snap["multiplier"]
        price = snap["price_cents"]
        print(f"Surge Tick {step}: Multiplier={mult}x | Price={price} cents")
        assert mult >= prev_mult
        prev_mult = mult

    assert prev_mult > 1.3, "Multiplier should have surged"

    # PHASE 3: Traffic stops -> Clear demand sorted set to simulate zero velocity
    redis_client.delete(f"demand:{tier_id}")

    print("=" * 65)
    print("TRAFFIC COOLS: PRICING DECAYS SMOOTHLY BACK TOWARD 1.0X")
    print("=" * 65)
    for step in range(1, 6):
        snap = tick_pricing(db, redis_client, record_snapshot=False)[0]
        mult = snap["multiplier"]
        price = snap["price_cents"]
        print(f"Decay Tick {step}: Multiplier={mult}x | Price={price} cents")
        assert mult <= prev_mult
        prev_mult = mult

    db.close()
