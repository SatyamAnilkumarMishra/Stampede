"""Inventory reconciler service (Feature F13).
Detects and repairs drift between Redis stock counters and PostgreSQL orders/holds.
"""

import logging
import uuid
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.metrics import reconciler_corrections_total
from app.db.models import Event, EventStatus, Order, OrderStatus, TicketTier
from app.schemas.admin import ReconcileCorrection, ReconcileResponse
from scripts.check_invariant import verify_all_invariants

logger = logging.getLogger(__name__)


def reconcile_tier(db: Session, redis_client: Any, tier: TicketTier) -> ReconcileCorrection | None:
    """
    Recompute expected available stock for a tier from Postgres + active Redis holds
    under a distributed lock (lock:rebuild:{tier_id}) and repair stock:{tier_id} if drifted.
    """
    lock_key = f"lock:rebuild:{tier.id}"
    lock_token = str(uuid.uuid4())
    acquired = redis_client.set(lock_key, lock_token, nx=True, px=5000)
    if not acquired:
        logger.info(f"[Reconciler] Skipping tier {tier.id}; rebuild lock held by another worker.")
        return None

    try:
        # 1. Confirmed quantity from Postgres
        confirmed_qty = int(
            db.query(func.coalesce(func.sum(Order.quantity), 0))
            .filter(Order.tier_id == tier.id, Order.status == OrderStatus.CONFIRMED)
            .scalar()
            or 0
        )

        # 2. Pending payment orders in Postgres (and their hold IDs)
        pending_orders = (
            db.query(Order.hold_id, Order.quantity)
            .filter(Order.tier_id == tier.id, Order.status == OrderStatus.PENDING_PAYMENT)
            .all()
        )
        pending_qty = sum(int(qty) for _, qty in pending_orders)
        pending_hold_ids = {str(hid) for hid, _ in pending_orders if hid is not None}

        # 3. Active unlinked holds in Redis (holds not already counted in pending_orders)
        unlinked_holds_qty = 0
        active_hold_ids = redis_client.zrange("holds_expiry", 0, -1)
        for hold_id in active_hold_ids:
            hold_data = redis_client.hgetall(f"hold:{hold_id}")
            if not hold_data or hold_data.get("tier_id") != str(tier.id):
                continue
            if str(hold_id) not in pending_hold_ids:
                unlinked_holds_qty += int(hold_data.get("quantity", 0))

        expected_available = max(
            0, tier.total_quantity - confirmed_qty - pending_qty - unlinked_holds_qty
        )

        # 4. Compare against Redis stock:{tier_id}
        raw_stock = redis_client.get(f"stock:{tier.id}")
        old_stock = int(raw_stock) if raw_stock is not None else None

        if old_stock is None or old_stock != expected_available:
            redis_client.set(f"stock:{tier.id}", expected_available)
            reconciler_corrections_total.inc()
            reason = (
                "Rebuilt missing stock key from Postgres"
                if old_stock is None
                else f"Repaired stock drift ({old_stock} -> {expected_available})"
            )
            logger.warning(
                f"[Reconciler] Tier {tier.id} ({tier.name}): {reason} "
                f"[total={tier.total_quantity}, confirmed={confirmed_qty}, "
                f"pending={pending_qty}, unlinked_holds={unlinked_holds_qty}]"
            )
            return ReconcileCorrection(
                tier_id=str(tier.id),
                tier_name=tier.name,
                old_stock=old_stock,
                new_stock=expected_available,
                reason=reason,
            )

        return None
    finally:
        # Release lock only if we still own it
        current_val = redis_client.get(lock_key)
        if current_val == lock_token:
            redis_client.delete(lock_key)


def reconcile_all(db: Session, redis_client: Any) -> ReconcileResponse:
    """Reconcile all non-draft/non-cancelled tiers and return corrections + invariant status."""
    tiers = (
        db.query(TicketTier)
        .join(Event, TicketTier.event_id == Event.id)
        .filter(
            Event.status.in_(
                [
                    EventStatus.SCHEDULED,
                    EventStatus.ON_SALE,
                    EventStatus.PAUSED,
                    EventStatus.SOLD_OUT,
                ]
            )
        )
        .all()
    )

    corrections: list[ReconcileCorrection] = []
    for tier in tiers:
        correction = reconcile_tier(db, redis_client, tier)
        if correction is not None:
            corrections.append(correction)

    _, invariant_results = verify_all_invariants(db, redis_client)
    return ReconcileResponse(corrections=corrections, invariant=invariant_results)
