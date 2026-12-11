"""Admin and operations router (Features F13 & F14)."""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import get_db, require_role
from app.core.errors import StampedeException
from app.db.models import (
    AuditLog,
    DeadLetter,
    Event,
    EventStatus,
    Order,
    TicketTier,
    User,
    UserRole,
)
from app.kafka.producer import get_producer
from app.redis.client import get_redis_client
from app.schemas.admin import (
    DeadLetterItem,
    DeadLetterListResponse,
    IncreaseTierQuantityRequest,
    IncreaseTierQuantityResponse,
    ReconcileResponse,
)
from app.services.reconciler import reconcile_all
from scripts.check_invariant import verify_all_invariants

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/dlq", response_model=DeadLetterListResponse)
def list_dead_letters(
    db: Session = Depends(get_db),
    _: User = Depends(require_role(UserRole.ADMIN)),
):
    """List dead-lettered Kafka messages."""
    items = (
        db.execute(select(DeadLetter).order_by(DeadLetter.failed_at.desc()).limit(100))
        .scalars()
        .all()
    )
    return DeadLetterListResponse(items=[DeadLetterItem.model_validate(i) for i in items])


@router.post("/dlq/{dlq_id}/replay", response_model=DeadLetterItem)
def replay_dead_letter(
    dlq_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_role(UserRole.ADMIN)),
):
    """Republish a dead-letter message to its original Kafka topic and mark replayed_at."""
    record = db.get(DeadLetter, dlq_id)
    if not record:
        raise StampedeException(
            status_code=404,
            code="DLQ_NOT_FOUND",
            message=f"Dead letter {dlq_id} not found.",
        )

    producer = get_producer()
    producer.produce(
        topic=record.original_topic,
        key=record.message_key or "",
        value=record.payload,
        headers={k: str(v) for k, v in (record.headers or {}).items()},
    )
    producer.flush(timeout=5.0)

    record.replayed_at = datetime.now(UTC)
    db.add(
        AuditLog(
            actor_id=actor.id,
            action="dlq.replay",
            target_type="dead_letter",
            target_id=str(dlq_id),
            details={"original_topic": record.original_topic},
        )
    )
    db.commit()
    db.refresh(record)
    return DeadLetterItem.model_validate(record)


@router.post("/reconcile", response_model=ReconcileResponse)
def trigger_reconcile(
    db: Session = Depends(get_db),
    redis_client: Any = Depends(get_redis_client),
    actor: User = Depends(require_role(UserRole.ADMIN)),
):
    """Run inventory reconciliation between Postgres and Redis and verify invariant."""
    result = reconcile_all(db, redis_client)
    db.add(
        AuditLog(
            actor_id=actor.id,
            action="admin.reconcile",
            target_type="system",
            target_id="inventory",
            details={"corrections_count": len(result.corrections)},
        )
    )
    db.commit()
    return result


@router.get("/stats")
def get_admin_stats(
    db: Session = Depends(get_db),
    redis_client: Any = Depends(get_redis_client),
    _: User = Depends(require_role(UserRole.ADMIN)),
) -> dict[str, Any]:
    """Return operational stats: active holds, orders by status, queue lengths, DLQ, invariant."""
    active_holds = int(redis_client.zcard("holds_expiry") or 0) if redis_client else 0

    orders_by_status_rows = (
        db.query(Order.status, func.count(Order.id)).group_by(Order.status).all()
    )
    orders_by_status = {str(status.value): count for status, count in orders_by_status_rows}

    active_events = (
        db.query(Event).filter(Event.status.in_([EventStatus.ON_SALE, EventStatus.SCHEDULED])).all()
    )
    queue_lengths = {}
    if redis_client:
        for ev in active_events:
            queue_lengths[str(ev.id)] = int(redis_client.zcard(f"waitroom:{ev.id}") or 0)

    unresolved_dlq = int(
        db.query(func.count(DeadLetter.id)).filter(DeadLetter.replayed_at.is_(None)).scalar() or 0
    )

    all_passed, invariant_rows = verify_all_invariants(db, redis_client)
    return {
        "active_holds": active_holds,
        "orders_by_status": orders_by_status,
        "waiting_room_queue_lengths": queue_lengths,
        "unresolved_dlq_count": unresolved_dlq,
        "invariant_passed": all_passed,
        "invariant": invariant_rows,
    }


@router.post("/tiers/{tier_id}/increase-quantity", response_model=IncreaseTierQuantityResponse)
def increase_tier_quantity(
    tier_id: uuid.UUID,
    payload: IncreaseTierQuantityRequest,
    db: Session = Depends(get_db),
    redis_client: Any = Depends(get_redis_client),
    actor: User = Depends(require_role(UserRole.ADMIN)),
):
    """Increase total_quantity for a ticket tier with an immutable AuditLog entry."""
    tier = db.get(TicketTier, tier_id)
    if not tier:
        raise StampedeException(
            status_code=404,
            code="TIER_NOT_FOUND",
            message=f"Ticket tier {tier_id} not found.",
        )

    old_qty = tier.total_quantity
    tier.total_quantity += payload.additional_quantity

    new_redis_stock = int(redis_client.incrby(f"stock:{tier.id}", payload.additional_quantity))

    db.add(
        AuditLog(
            actor_id=actor.id,
            action="tier.increase_quantity",
            target_type="ticket_tier",
            target_id=str(tier.id),
            details={
                "old_quantity": old_qty,
                "additional_quantity": payload.additional_quantity,
                "new_quantity": tier.total_quantity,
            },
        )
    )
    db.commit()

    return IncreaseTierQuantityResponse(
        tier_id=tier.id,
        old_quantity=old_qty,
        new_quantity=tier.total_quantity,
        redis_stock=new_redis_stock,
    )
