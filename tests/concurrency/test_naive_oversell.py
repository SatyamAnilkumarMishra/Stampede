"""
Stage S1 Concurrency Test: Demonstrates catastrophic overselling via Read-Modify-Write race.
Scenario:
  - 10 tickets in total capacity.
  - 100 concurrent requests each attempting to purchase 1 ticket.
  - Expected in a naive system: Significant overselling (> 10 tickets confirmed).
"""

from concurrent.futures import ThreadPoolExecutor, as_completed

from fastapi.testclient import TestClient
from sqlalchemy import func

from app.core.security import create_access_token
from app.db.models import Order, User, UserRole
from tests.conftest import TestingSessionLocal


def test_naive_read_modify_write_oversells(client: TestClient):
    """
    Fire 100 concurrent purchase requests against 10 total available tickets.
    Because the naive endpoint checks available tickets in application memory
    without transactional locks or atomic increments, concurrent requests
    interleave and oversell inventory.
    """
    db = TestingSessionLocal()

    # 1. Setup Organizer and Event
    organizer = User(
        email="organizer_concurrency@example.com",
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
            "name": "Flash Sale Concert",
            "venue": "Metropolis Arena",
            "starts_at": "2026-12-01T20:00:00Z",
            "sale_starts_at": "2026-11-01T09:00:00Z",
            "sale_ends_at": "2026-11-30T23:59:59Z",
            "tiers": [
                {
                    "name": "VIP Limited",
                    "total_quantity": 10,  # ONLY 10 TICKETS IN TOTAL
                    "base_price_cents": 10000,
                }
            ],
        },
    )
    assert event_resp.status_code == 201
    event_data = event_resp.json()
    event_id = event_data["id"]
    tier_id = event_data["tiers"][0]["id"]

    # Publish event to on_sale
    pub_resp = client.post(
        f"/events/{event_id}/publish", headers={"Authorization": f"Bearer {org_token}"}
    )
    assert pub_resp.status_code == 200

    # 2. Pre-generate 100 distinct customer users and JWT tokens
    total_buyers = 100
    buyer_tokens: list[str] = []
    for i in range(total_buyers):
        buyer = User(
            email=f"buyer_{i}@example.com",
            password_hash="dummy",
            role=UserRole.CUSTOMER,
        )
        db.add(buyer)
        db.flush()
        token = create_access_token(str(buyer.id), "customer")
        buyer_tokens.append(token)
    db.commit()
    db.close()

    # 3. Fire 100 concurrent purchase requests
    succeeded_orders: list[dict] = []
    rejected_orders: list[dict] = []

    def attempt_purchase(token: str):
        # Dedicated client call for this thread
        return client.post(
            f"/events/{event_id}/orders/naive",
            headers={"Authorization": f"Bearer {token}"},
            json={"tier_id": tier_id, "quantity": 1},
        )

    with ThreadPoolExecutor(max_workers=30) as executor:
        futures = [executor.submit(attempt_purchase, token) for token in buyer_tokens]
        for f in as_completed(futures):
            res = f.result()
            if res.status_code == 201:
                succeeded_orders.append(res.json())
            else:
                rejected_orders.append(res.json())

    # 4. Verify Database state
    verify_db = TestingSessionLocal()
    total_confirmed_orders = verify_db.query(Order).count()
    total_tickets_sold = verify_db.query(func.coalesce(func.sum(Order.quantity), 0)).scalar()
    verify_db.close()

    oversold_count = total_tickets_sold - 10

    print("\n" + "=" * 70)
    print("STAGE S1 CONCURRENCY TEST: NAIVE READ-MODIFY-WRITE OVERSELL DEMO")
    print("=" * 70)
    print("Total Tier Inventory Capacity : 10 tickets")
    print(f"Total Concurrent Buyers       : {total_buyers}")
    print(f"Confirmed Orders in Database  : {total_confirmed_orders}")
    print(f"Orders Successfully Created   : {len(succeeded_orders)}")
    print(f"Orders Rejected               : {len(rejected_orders)}")
    print(f"Total Tickets Sold in Database: {total_tickets_sold}")
    print(f"Oversold Tickets Beyond Limit : {oversold_count}")
    print("=" * 70)

    # The test passes IF AND ONLY IF overselling occurred, proving the vulnerability
    assert total_tickets_sold > 10, (
        f"Expected overselling (> 10 tickets sold), but got {total_tickets_sold}."
    )
    assert len(succeeded_orders) > 10, (
        f"Expected > 10 successful requests, but got {len(succeeded_orders)}."
    )
