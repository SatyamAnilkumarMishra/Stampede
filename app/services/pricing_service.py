"""
Dynamic Pricing Service (Feature F5):
Pure mathematical calculations for demand velocity and scarcity-driven pricing.
"""

import time
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import TicketTier

settings = get_settings()


def calculate_dynamic_pricing(
    base_price_cents: int,
    min_multiplier: float,
    max_multiplier: float,
    velocity: int,
    target_velocity: int = 60,
    available: int = 100,
    total: int = 100,
    alpha: float = 0.8,
    beta: float = 0.6,
    current_multiplier: float = 1.0,
    max_step_percent: float = 10.0,
) -> tuple[float, int, float, float]:
    """
    Pure mathematical pricing function.
    Calculates dynamic multiplier based on:
      1. Demand velocity (holds in last 60s)
      2. Scarcity (1 - available / total)
    Applies strict clamping to [min_multiplier, max_multiplier] and smooths
    changes by at most max_step_percent per cycle.
    Returns: (final_multiplier, price_cents, raw_scarcity, velocity_ratio)
    """
    # 1. Scarcity factor in [0.0, 1.0]
    total_safe = max(1, total)
    available_safe = max(0, min(available, total_safe))
    scarcity = 1.0 - (available_safe / total_safe)

    # 2. Velocity ratio capped at 1.0
    target_v_safe = max(1, target_velocity)
    v_ratio = min(1.0, max(0, velocity) / target_v_safe)

    # 3. Target multiplier
    target_multiplier = 1.0 + (alpha * v_ratio) + (beta * scarcity)
    clamped_target = max(min_multiplier, min(max_multiplier, target_multiplier))

    # 4. Smoothing: step bounded by max_step_percent
    max_step = current_multiplier * (max_step_percent / 100.0)
    low_bound = current_multiplier - max_step
    high_bound = current_multiplier + max_step

    smoothed_multiplier = max(low_bound, min(high_bound, clamped_target))
    final_multiplier = round(max(min_multiplier, min(max_multiplier, smoothed_multiplier)), 2)

    # 5. Locked unit price
    price_cents = round(base_price_cents * final_multiplier)

    return final_multiplier, price_cents, round(scarcity, 2), round(v_ratio, 2)


def get_tier_velocity(redis_client: Any, tier_id: uuid.UUID, window_seconds: int = 60) -> int:
    """Trim and count recent reservations from demand:{tier_id} sorted set."""
    if redis_client is None:
        return 0

    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - (window_seconds * 1000)
    demand_key = f"demand:{tier_id}"

    # Evict timestamps older than 60 seconds
    redis_client.zremrangebyscore(demand_key, "-inf", cutoff_ms)
    return redis_client.zcard(demand_key)


def recompute_tier_pricing(
    db: Session,
    redis_client: Any,
    tier: TicketTier,
) -> dict[str, Any]:
    """Compute and persist current pricing state to Redis and return snapshot values."""
    if not tier.pricing_enabled:
        return {
            "tier_id": tier.id,
            "multiplier": 1.0,
            "price_cents": tier.base_price_cents,
            "velocity": 0,
            "scarcity": 0.0,
        }

    # Read live stock from Redis
    raw_stock = redis_client.get(f"stock:{tier.id}")
    available = int(raw_stock) if raw_stock is not None else tier.total_quantity

    velocity = get_tier_velocity(redis_client, tier.id, window_seconds=60)

    # Read current multiplier
    cur_pricing = redis_client.hgetall(f"pricing:{tier.id}")
    current_multiplier = float(cur_pricing.get("multiplier", 1.0)) if cur_pricing else 1.0

    multiplier, price_cents, scarcity, _ = calculate_dynamic_pricing(
        base_price_cents=tier.base_price_cents,
        min_multiplier=float(tier.min_multiplier),
        max_multiplier=float(tier.max_multiplier),
        velocity=velocity,
        target_velocity=settings.PRICING_TARGET_VELOCITY,
        available=available,
        total=tier.total_quantity,
        alpha=settings.PRICING_ALPHA,
        beta=settings.PRICING_BETA,
        current_multiplier=current_multiplier,
        max_step_percent=float(settings.PRICING_MAX_STEP_PERCENT),
    )

    now_ts = int(time.time())
    redis_client.hset(
        f"pricing:{tier.id}",
        mapping={
            "multiplier": str(multiplier),
            "price_cents": str(price_cents),
            "computed_at": str(now_ts),
        },
    )

    return {
        "tier_id": tier.id,
        "multiplier": multiplier,
        "price_cents": price_cents,
        "velocity": velocity,
        "scarcity": scarcity,
    }
