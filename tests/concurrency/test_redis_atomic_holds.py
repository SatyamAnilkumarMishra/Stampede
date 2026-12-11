"""
Stage S2 Concurrency Suite: Atomic Inventory Reservation via Redis Lua Scripts.
Verification:
  - 20 tickets total capacity.
  - 200 concurrent requests each attempting to hold 1 ticket.
  - Zero oversell guarantee: Exactly 20 holds succeed, 180 rejected.
  - Conservation invariant verification: available (0) + held (20) + confirmed (0) == 20 (PASS).
"""

import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.db.models import TicketTier, User, UserRole
from scripts.check_invariant import check_tier_invariant
from tests.conftest import TestingSessionLocal


def run_atomic_hold_concurrency_trial(client: TestClient, redis_client) -> dict[str, int]:
    """Execute a single trial of 200 parallel requests on 20 tickets."""
    db = TestingSessionLocal()

    # 1. Setup Organizer and Event
    organizer = User(
        email=f"org_{uuid.uuid4().hex[:6]}@example.com",
        password_hash="dummy",
        role=UserRole.ORGANIZER,
    )
    db.add(organizer)
    db.commit()
    db.refresh(organizer)

    org_token = create_access_token(str(organizer.id), "organizer")

    event_resp = client.post(
        "/events",
        headers={"Authorization": f"Bearer {org_token}"},
        json={
            "name": f"Flash Drop {uuid.uuid4().hex[:4]}",
            "venue": "Metropolis Dome",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T10:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "per_user_ticket_limit": 4,
            "tiers": [
                {
                    "name": "General Admission",
                    "total_quantity": 20,  # EXACTLY 20 TICKETS
                    "base_price_cents": 5000,
                }
            ],
        },
    )
    assert event_resp.status_code == 201
    event_data = event_resp.json()
    event_id = event_data["id"]
    tier_id = event_data["tiers"][0]["id"]

    # Publish event to on_sale (loads stock:20 into Redis)
    pub_resp = client.post(
        f"/events/{event_id}/publish", headers={"Authorization": f"Bearer {org_token}"}
    )
    assert pub_resp.status_code == 200

    # 2. Pre-generate 200 distinct customer users and tokens
    total_buyers = 200
    buyer_tokens: list[str] = []
    for _ in range(total_buyers):
        cust = User(
            email=f"c_{uuid.uuid4().hex[:8]}@example.com",
            password_hash="dummy",
            role=UserRole.CUSTOMER,
        )
        db.add(cust)
        db.flush()
        token = create_access_token(str(cust.id), "customer")
        buyer_tokens.append(token)
    db.commit()

    # 3. Fire 200 concurrent hold requests
    succeeded_holds: list[dict] = []
    rejected_holds: list[dict] = []

    def make_hold_request(token: str):
        return client.post(
            f"/events/{event_id}/holds",
            headers={
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": f"key-{uuid.uuid4()}",
            },
            json={"tier_id": tier_id, "quantity": 1},
        )

    with ThreadPoolExecutor(max_workers=40) as executor:
        futures = [executor.submit(make_hold_request, token) for token in buyer_tokens]
        for f in as_completed(futures):
            res = f.result()
            if res.status_code == 201:
                succeeded_holds.append(res.json())
            else:
                rejected_holds.append(res.json())

    # 4. Verify invariant
    tier = db.query(TicketTier).filter(TicketTier.id == uuid.UUID(tier_id)).first()
    invariant_result = check_tier_invariant(db, redis_client, tier)
    db.close()

    assert invariant_result["status"] == "PASS", f"Invariant failed: {invariant_result}"
    assert len(succeeded_holds) == 20, f"Expected exactly 20 holds, but got {len(succeeded_holds)}"
    assert len(rejected_holds) == 180, f"Expected 180 rejected holds, but got {len(rejected_holds)}"
    assert int(redis_client.get(f"stock:{tier_id}")) == 0, "Stock should be 0"

    return {
        "capacity": 20,
        "buyers": total_buyers,
        "succeeded": len(succeeded_holds),
        "rejected": len(rejected_holds),
        "oversold": max(0, len(succeeded_holds) - 20),
        "invariant": invariant_result["status"],
    }


def test_200_parallel_holds_never_oversell(client: TestClient, redis_client):
    """
    Rerun the concurrency challenge with Redis Lua atomic reservation.
    Verifies across multiple iterations that:
      - Oversold is strictly 0.
      - Exactly 20 tickets held.
      - Invariant evaluates to PASS.
    """
    repeats = 5  # Demonstrates multi-run consistency
    print("\n" + "=" * 75)
    print("STAGE S2 CONCURRENCY TEST: REDIS LUA ATOMIC HOLD INVENTORY PRESERVATION")
    print("=" * 75)

    for trial in range(1, repeats + 1):
        result = run_atomic_hold_concurrency_trial(client, redis_client)
        print(
            f"Run {trial:02d}/{repeats:02d}: Capacity={result['capacity']} | "
            f"Buyers={result['buyers']} | Held={result['succeeded']} | "
            f"Rejected={result['rejected']} | Oversold={result['oversold']} | "
            f"Invariant={result['invariant']}"
        )
        assert result["oversold"] == 0
        assert result["invariant"] == "PASS"

    print("=" * 75)
    print("RESULT: ZERO OVERSELL OBSERVED ACROSS ALL CONCURRENT TRIALS. INVARIANT PASS.")
    print("=" * 75)
