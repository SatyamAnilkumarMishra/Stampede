"""Hold domain service: atomic reservation and release via Redis Lua scripts."""

import json
import time
import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.errors import StampedeException
from app.core.metrics import (
    holds_created_total,
    holds_rejected_total,
    redis_script_duration_seconds,
)
from app.db.models import Event, EventStatus, TicketTier, User
from app.redis.scripts.loader import run_script
from app.schemas.holds import HoldCreate, HoldResponse


def create_hold(
    db: Session,
    redis_client: any,
    user: User,
    event_id: uuid.UUID,
    payload: HoldCreate,
    idempotency_key: str | None = None,
) -> HoldResponse:
    """
    Atomically reserve stock and create a hold using reserve_hold.lua.
    Ensures idempotency via cached response in Redis.
    """
    # 1. Check idempotency cache in Redis
    if idempotency_key:
        cache_key = f"idem:{user.id}:hold:{idempotency_key}"
        cached_data = redis_client.get(cache_key)
        if cached_data:
            data = json.loads(cached_data)
            data["expires_at"] = datetime.fromisoformat(data["expires_at"])
            return HoldResponse(**data)

    # 2. Event status check
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event or event.status != EventStatus.ON_SALE:
        raise StampedeException(
            status_code=409,
            code="EVENT_NOT_ON_SALE",
            message="Event is not currently open for ticket reservations.",
        )

    # 3. Verify tier exists
    tier = (
        db.query(TicketTier)
        .filter(TicketTier.id == payload.tier_id, TicketTier.event_id == event_id)
        .first()
    )
    if not tier:
        raise StampedeException(status_code=404, code="TIER_NOT_FOUND", message="Tier not found.")

    hold_id = uuid.uuid4()
    now_ms = int(time.time() * 1000)

    keys = [
        f"stock:{tier.id}",
        f"hold:{hold_id}",
        "holds_expiry",
        f"user_qty:{event.id}:{user.id}",
        f"user_active_hold:{tier.id}:{user.id}",
        f"demand:{tier.id}",
        f"pricing:{tier.id}",
    ]
    args = [
        str(hold_id),
        str(user.id),
        str(event.id),
        str(tier.id),
        payload.quantity,
        now_ms,
        event.hold_ttl_seconds,
        event.per_user_ticket_limit,
        tier.base_price_cents,
    ]

    t0 = time.perf_counter()
    result = run_script(redis_client, "reserve_hold", keys, args)
    redis_script_duration_seconds.labels(script_name="reserve_hold").observe(
        time.perf_counter() - t0
    )

    status_tag = result[0]
    if status_tag == "ERROR":
        error_code = result[1]
        holds_rejected_total.labels(reason=error_code).inc()
        error_messages = {
            "SOLD_OUT": f"Tier '{tier.name}' is completely sold out.",
            "INSUFFICIENT_STOCK": "Not enough tickets remain to fulfill requested quantity.",
            "USER_LIMIT_EXCEEDED": (
                f"Exceeds max allowed tickets ({event.per_user_ticket_limit}) per user."
            ),
            "ACTIVE_HOLD_EXISTS": "You already hold an active reservation for this ticket tier.",
            "STOCK_NOT_INITIALIZED": "Inventory stock has not been loaded into memory.",
        }
        raise StampedeException(
            status_code=409,
            code=error_code,
            message=error_messages.get(error_code, "Hold reservation failed."),
        )

    # Construct response
    expires_at_ms = int(result[6])
    expires_at = datetime.fromtimestamp(expires_at_ms / 1000.0, tz=UTC)
    seconds_remaining = max(0, int((expires_at_ms - now_ms) / 1000.0))

    response = HoldResponse(
        hold_id=uuid.UUID(result[1]),
        tier_id=uuid.UUID(result[2]),
        quantity=int(result[3]),
        unit_price_cents=int(result[4]),
        total_cents=int(result[5]),
        expires_at=expires_at,
        seconds_remaining=seconds_remaining,
        state="active",
    )

    # Cache for idempotency (10 minute TTL)
    if idempotency_key:
        cache_dict = response.model_dump()
        cache_dict["hold_id"] = str(cache_dict["hold_id"])
        cache_dict["tier_id"] = str(cache_dict["tier_id"])
        cache_dict["expires_at"] = cache_dict["expires_at"].isoformat()
        redis_client.set(f"idem:{user.id}:hold:{idempotency_key}", json.dumps(cache_dict), ex=600)

    holds_created_total.labels(tier_id=str(tier.id)).inc()
    return response


def get_hold(redis_client: any, user: User, hold_id: uuid.UUID) -> HoldResponse:
    """Retrieve an active hold from Redis and compute remaining TTL."""
    hold_data = redis_client.hgetall(f"hold:{hold_id}")
    if not hold_data:
        raise StampedeException(
            status_code=404,
            code="HOLD_NOT_FOUND",
            message="Hold reservation does not exist or has expired.",
        )

    # Ownership check
    if hold_data.get("user_id") != str(user.id) and user.role != "admin":
        raise StampedeException(
            status_code=403,
            code="FORBIDDEN",
            message="You do not have access to view this hold.",
        )

    expires_at_ms = int(hold_data["expires_at"])
    now_ms = int(time.time() * 1000)
    seconds_remaining = max(0, int((expires_at_ms - now_ms) / 1000.0))
    expires_at = datetime.fromtimestamp(expires_at_ms / 1000.0, tz=UTC)

    return HoldResponse(
        hold_id=uuid.UUID(hold_data["hold_id"]),
        tier_id=uuid.UUID(hold_data["tier_id"]),
        quantity=int(hold_data["quantity"]),
        unit_price_cents=int(hold_data["unit_price_cents"]),
        total_cents=int(hold_data["total_cents"]),
        expires_at=expires_at,
        seconds_remaining=seconds_remaining,
        state=hold_data.get("state", "active"),
    )


def release_hold(
    redis_client: any,
    user: User | None,
    hold_id: uuid.UUID,
    caller_scope: str = "user",
) -> bool:
    """Release a reserved hold via release_hold.lua and return stock to Redis."""
    hold_data = redis_client.hgetall(f"hold:{hold_id}")
    if not hold_data:
        return True  # Idempotent: already deleted

    # Ownership check for client-driven release
    if caller_scope == "user" and user is not None:
        if hold_data.get("user_id") != str(user.id) and user.role != "admin":
            raise StampedeException(
                status_code=403,
                code="FORBIDDEN",
                message="You do not have permission to release this hold.",
            )

    tier_id = hold_data["tier_id"]
    event_id = hold_data["event_id"]
    held_user_id = hold_data["user_id"]

    keys = [
        f"hold:{hold_id}",
        f"stock:{tier_id}",
        "holds_expiry",
        f"user_qty:{event_id}:{held_user_id}",
        f"user_active_hold:{tier_id}:{held_user_id}",
    ]
    args = [str(hold_id), caller_scope]

    result = run_script(redis_client, "release_hold", keys, args)
    return result[0] in ("OK", "NOOP")
