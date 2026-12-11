"""
Dynamic Pricing Worker (Feature F5):
Periodically recomputes dynamic pricing multipliers for all on_sale tiers.
Updates Redis pricing:{tier_id} hashes and writes durable historical snapshots.
"""

import logging
import time
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Event, EventStatus, PricingSnapshot, TicketTier
from app.db.session import get_session_local
from app.redis.client import get_redis_client
from app.services.pricing_service import recompute_tier_pricing

logger = logging.getLogger("pricing_worker")
settings = get_settings()


def tick_pricing(
    db: Session, redis_client: Any, record_snapshot: bool = True
) -> list[dict[str, Any]]:
    """Execute one pricing recomputation pass over active event tiers."""
    active_tiers = (
        db.query(TicketTier)
        .join(Event, TicketTier.event_id == Event.id)
        .filter(Event.status == EventStatus.ON_SALE, TicketTier.pricing_enabled == True)  # noqa: E712
        .all()
    )

    snapshots: list[dict[str, Any]] = []
    for tier in active_tiers:
        try:
            snapshot_data = recompute_tier_pricing(db, redis_client, tier)
            snapshots.append(snapshot_data)

            if record_snapshot:
                snap = PricingSnapshot(
                    tier_id=tier.id,
                    multiplier=snapshot_data["multiplier"],
                    price_cents=snapshot_data["price_cents"],
                    velocity=snapshot_data["velocity"],
                    scarcity=snapshot_data["scarcity"],
                )
                db.add(snap)
        except Exception as e:
            logger.error(f"Failed to recompute pricing for tier {tier.id}: {e}")

    if record_snapshot and snapshots:
        db.commit()

    return snapshots


def run_pricing_loop(poll_interval: float | None = None):
    """Continuous worker loop ticking every PRICING_RECOMPUTE_SECONDS."""
    if poll_interval is None:
        poll_interval = float(settings.PRICING_RECOMPUTE_SECONDS)

    session_factory = get_session_local()
    redis_client = get_redis_client()
    logger.info(f"Starting pricing worker loop (interval={poll_interval}s)...")

    last_snapshot_time = 0.0
    while True:
        db = session_factory()
        now = time.time()
        record_snapshot = (now - last_snapshot_time) >= 30.0
        try:
            tick_pricing(db, redis_client, record_snapshot=record_snapshot)
            if record_snapshot:
                last_snapshot_time = now
        except Exception as e:
            logger.error(f"Error in pricing tick: {e}")
        finally:
            db.close()
        time.sleep(poll_interval)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_pricing_loop()
