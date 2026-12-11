"""Event domain service: lifecycle state transitions and tier calculations."""

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.errors import StampedeException
from app.db.models import Event, EventStatus, Order, OrderStatus, TicketTier, User
from app.schemas.events import EventCreate, EventResponse, TierResponse

VALID_TRANSITIONS: dict[EventStatus, set[EventStatus]] = {
    EventStatus.DRAFT: {EventStatus.SCHEDULED, EventStatus.ON_SALE, EventStatus.CANCELLED},
    EventStatus.SCHEDULED: {EventStatus.ON_SALE, EventStatus.CANCELLED},
    EventStatus.ON_SALE: {
        EventStatus.PAUSED,
        EventStatus.SOLD_OUT,
        EventStatus.ENDED,
        EventStatus.CANCELLED,
    },
    EventStatus.PAUSED: {EventStatus.ON_SALE, EventStatus.CANCELLED},
    EventStatus.SOLD_OUT: {EventStatus.ON_SALE, EventStatus.ENDED, EventStatus.CANCELLED},
    EventStatus.ENDED: set(),
    EventStatus.CANCELLED: set(),
}


def compute_tier_available(db: Session, tier: TicketTier, redis_client: any = None) -> int:
    """Calculate remaining available tickets for a tier (preferring live Redis stock)."""
    if redis_client is not None:
        try:
            live_stock = redis_client.get(f"stock:{tier.id}")
            if live_stock is not None:
                return max(0, int(live_stock))
        except Exception:
            pass

    sold_quantity = (
        db.query(func.coalesce(func.sum(Order.quantity), 0))
        .filter(
            Order.tier_id == tier.id,
            Order.status.in_([OrderStatus.CONFIRMED, OrderStatus.PENDING_PAYMENT]),
        )
        .scalar()
    )
    return max(0, tier.total_quantity - int(sold_quantity or 0))


def format_event_response(db: Session, event: Event, redis_client: any = None) -> EventResponse:
    """Map Event ORM model to EventResponse schema with live availability."""
    tier_responses: list[TierResponse] = []
    for tier in event.tiers:
        available = compute_tier_available(db, tier, redis_client=redis_client)
        tier_responses.append(
            TierResponse(
                id=tier.id,
                event_id=tier.event_id,
                name=tier.name,
                total_quantity=tier.total_quantity,
                base_price_cents=tier.base_price_cents,
                min_multiplier=float(tier.min_multiplier),
                max_multiplier=float(tier.max_multiplier),
                pricing_enabled=tier.pricing_enabled,
                available_quantity=available,
            )
        )

    return EventResponse(
        id=event.id,
        organizer_id=event.organizer_id,
        name=event.name,
        description=event.description or "",
        venue=event.venue,
        starts_at=event.starts_at,
        sale_starts_at=event.sale_starts_at,
        sale_ends_at=event.sale_ends_at,
        status=event.status,
        waiting_room_enabled=event.waiting_room_enabled,
        waiting_room_admit_per_second=event.waiting_room_admit_per_second,
        per_user_ticket_limit=event.per_user_ticket_limit,
        hold_ttl_seconds=event.hold_ttl_seconds,
        created_at=event.created_at,
        tiers=tier_responses,
    )


def create_event(db: Session, organizer: User, payload: EventCreate) -> EventResponse:
    """Create a new event and its ticket tiers in DRAFT state."""
    event = Event(
        organizer_id=organizer.id,
        name=payload.name,
        description=payload.description,
        venue=payload.venue,
        starts_at=payload.starts_at,
        sale_starts_at=payload.sale_starts_at,
        sale_ends_at=payload.sale_ends_at,
        status=EventStatus.DRAFT,
        waiting_room_enabled=payload.waiting_room_enabled,
        waiting_room_admit_per_second=payload.waiting_room_admit_per_second,
        per_user_ticket_limit=payload.per_user_ticket_limit,
        hold_ttl_seconds=payload.hold_ttl_seconds,
    )
    db.add(event)
    db.flush()

    for tier_data in payload.tiers:
        tier = TicketTier(
            event_id=event.id,
            name=tier_data.name,
            total_quantity=tier_data.total_quantity,
            base_price_cents=tier_data.base_price_cents,
            min_multiplier=tier_data.min_multiplier,
            max_multiplier=tier_data.max_multiplier,
            pricing_enabled=tier_data.pricing_enabled,
        )
        db.add(tier)

    db.commit()
    db.refresh(event)
    return format_event_response(db, event)


def transition_event_status(
    db: Session,
    event: Event,
    target_status: EventStatus,
    user: User,
) -> EventResponse:
    """Validate and transition an event's lifecycle status."""
    if user.role != "admin" and event.organizer_id != user.id:
        raise StampedeException(
            status_code=403,
            code="FORBIDDEN",
            message="Only the organizing owner or an admin can modify event lifecycle.",
        )

    # Idempotent no-op
    if event.status == target_status:
        return format_event_response(db, event)

    allowed_targets = VALID_TRANSITIONS.get(event.status, set())
    if target_status not in allowed_targets:
        raise StampedeException(
            status_code=409,
            code="INVALID_TRANSITION",
            message=(
                f"Cannot transition event from '{event.status.value}' to '{target_status.value}'. "
                f"Allowed next states: {[s.value for s in allowed_targets]}"
            ),
        )

    event.status = target_status
    db.commit()
    db.refresh(event)
    return format_event_response(db, event)
