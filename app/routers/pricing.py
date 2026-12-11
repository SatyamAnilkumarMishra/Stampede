"""Pricing query and history endpoints (Feature F5)."""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.deps import get_db
from app.core.errors import StampedeException
from app.db.models import Event, PricingSnapshot
from app.redis.client import get_redis_client

router = APIRouter(prefix="/events/{event_id}/pricing", tags=["pricing"])


@router.get("")
def get_event_pricing(
    event_id: uuid.UUID,
    minutes: int = Query(30, ge=1, le=1440),
    db: Session = Depends(get_db),
    redis_client=Depends(get_redis_client),
):
    """
    Retrieve live pricing state and historical snapshots for an event's tiers.
    Enables frontends to render real-time price trend sparklines.
    """
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise StampedeException(status_code=404, code="EVENT_NOT_FOUND", message="Event not found.")

    cutoff_time = datetime.now(UTC) - timedelta(minutes=minutes)

    tiers_data = []
    for tier in event.tiers:
        # 1. Read live Redis pricing
        live_price = None
        live_multiplier = 1.0
        if redis_client:
            pricing_hash = redis_client.hgetall(f"pricing:{tier.id}")
            if pricing_hash:
                live_price = int(pricing_hash.get("price_cents", tier.base_price_cents))
                live_multiplier = float(pricing_hash.get("multiplier", 1.0))

        if live_price is None:
            live_price = tier.base_price_cents

        # 2. Query historical snapshots from Postgres
        snapshots = (
            db.query(PricingSnapshot)
            .filter(
                PricingSnapshot.tier_id == tier.id,
                PricingSnapshot.computed_at >= cutoff_time,
            )
            .order_by(PricingSnapshot.computed_at.asc())
            .all()
        )

        history = [
            {
                "t": snap.computed_at.isoformat(),
                "price_cents": snap.price_cents,
                "multiplier": float(snap.multiplier),
                "velocity": snap.velocity,
                "scarcity": float(snap.scarcity),
            }
            for snap in snapshots
        ]

        tiers_data.append(
            {
                "tier_id": str(tier.id),
                "tier_name": tier.name,
                "base_price_cents": tier.base_price_cents,
                "current_price_cents": live_price,
                "current_multiplier": live_multiplier,
                "history": history,
            }
        )

    return {"event_id": str(event.id), "tiers": tiers_data}
