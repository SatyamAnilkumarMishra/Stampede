"""
Conservation Invariant Checker (Feature F13):
Asserts that across the entire platform, no ticket is ever created or lost:
  redis_available + sum(active holds in Redis) + sum(confirmed orders in Postgres) == total_quantity
"""

import sys
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.models import Order, OrderStatus, TicketTier
from app.db.session import get_session_local
from app.redis.client import get_redis_client


def check_tier_invariant(db: Session, redis_client: Any, tier: TicketTier) -> dict[str, Any]:
    """Evaluate conservation equation for a single ticket tier."""
    # 1. Read live available stock from Redis
    raw_available = redis_client.get(f"stock:{tier.id}")
    redis_available = int(raw_available) if raw_available is not None else 0

    # 2. Sum quantity of all active holds in Redis for this tier
    redis_held_qty = 0
    active_hold_ids = redis_client.zrange("holds_expiry", 0, -1)
    for hold_id in active_hold_ids:
        hold_data = redis_client.hgetall(f"hold:{hold_id}")
        if hold_data and hold_data.get("tier_id") == str(tier.id):
            redis_held_qty += int(hold_data.get("quantity", 0))

    # 3. Sum quantity of confirmed orders in PostgreSQL
    confirmed_orders_qty = (
        db.query(func.coalesce(func.sum(Order.quantity), 0))
        .filter(Order.tier_id == tier.id, Order.status == OrderStatus.CONFIRMED)
        .scalar()
    )
    confirmed_qty = int(confirmed_orders_qty or 0)

    total_accounted = redis_available + redis_held_qty + confirmed_qty
    passed = total_accounted == tier.total_quantity

    return {
        "tier_id": str(tier.id),
        "tier_name": tier.name,
        "available": redis_available,
        "held": redis_held_qty,
        "confirmed": confirmed_qty,
        "accounted_total": total_accounted,
        "expected_total": tier.total_quantity,
        "diff": total_accounted - tier.total_quantity,
        "status": "PASS" if passed else "FAIL",
    }


def check_inventory_invariant(db: Session, redis_client: Any, tier_id: Any) -> bool:
    """Helper for test assertions."""
    tier = db.get(TicketTier, tier_id)
    if not tier:
        return False
    if (
        redis_client.get(f"stock:{tier.id}") is None
        and redis_client.get(f"tier_stock:{tier.id}") is not None
    ):
        redis_client.set(f"stock:{tier.id}", redis_client.get(f"tier_stock:{tier.id}"))
    res = check_tier_invariant(db, redis_client, tier)
    return res["status"] == "PASS"


def verify_all_invariants(db: Session, redis_client: Any) -> tuple[bool, list[dict[str, Any]]]:
    """Run invariant checks across all tiers in the database."""
    tiers = db.query(TicketTier).all()
    results = [check_tier_invariant(db, redis_client, tier) for tier in tiers]
    all_passed = all(r["status"] == "PASS" for r in results) if results else True
    return all_passed, results


def main():
    """CLI entrypoint for CI and operational check."""
    session_factory = get_session_local()
    db = session_factory()
    client = get_redis_client()

    print("=" * 75)
    print("STAMPEDE CONSERVATION INVARIANT CHECKER")
    print("Formula: redis_available + active_holds + confirmed_orders == total_quantity")
    print("=" * 75)

    all_passed, results = verify_all_invariants(db, client)

    if not results:
        print("No ticket tiers found in database.")
        db.close()
        sys.exit(0)

    for r in results:
        status_tag = f"[{r['status']}]"
        print(
            f"{status_tag:7} Tier '{r['tier_name']}' ({r['tier_id']}): "
            f"avail={r['available']} + held={r['held']} + confirmed={r['confirmed']} "
            f"== total={r['accounted_total']} (target: {r['expected_total']})"
        )
        if r["status"] == "FAIL":
            print(f"       >>> DISCREPANCY: {r['diff']} tickets drifted!")

    print("=" * 75)
    db.close()

    if all_passed:
        print("ALL TIERS PASSED INVARIANT VERIFICATION.")
        sys.exit(0)
    else:
        print("INVARIANT VIOLATION DETECTED. SYSTEM FAILING CONSERVATION LAW.")
        sys.exit(1)


if __name__ == "__main__":
    main()
