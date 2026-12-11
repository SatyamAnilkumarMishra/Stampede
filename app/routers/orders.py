"""Order processing routers: Stage S1 naive ordering and Stage S4 saga checkout."""

import time
import uuid

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, get_db
from app.core.errors import StampedeException
from app.core.exceptions import BadRequestException
from app.db.models import Event, EventStatus, Order, OrderStatus, TicketTier, User
from app.schemas.orders import NaiveOrderCreate, OrderResponse
from app.services.order_service import OrderService

router = APIRouter(tags=["orders"])


@router.post(
    "/events/{event_id}/orders/naive",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_naive_order(
    event_id: uuid.UUID,
    payload: NaiveOrderCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Stage S1 Naive Order Endpoint.
    Demonstrates the classic Read-Modify-Write anti-pattern:
      1. SELECT sum of sold tickets
      2. Check available >= requested in Python memory
      3. INSERT order and COMMIT
    Under concurrent requests, multiple transactions read the same stale 'sold' count
    before any transaction commits, resulting in severe overselling.
    """
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event or event.status != EventStatus.ON_SALE:
        raise StampedeException(
            status_code=status.HTTP_409_CONFLICT,
            code="EVENT_NOT_ON_SALE",
            message="Event is not currently on sale.",
        )

    tier = (
        db.query(TicketTier)
        .filter(TicketTier.id == payload.tier_id, TicketTier.event_id == event_id)
        .first()
    )
    if not tier:
        raise StampedeException(
            status_code=status.HTTP_404_NOT_FOUND,
            code="TIER_NOT_FOUND",
            message="Ticket tier not found.",
        )

    # NAIVE STEP 1: Read currently committed tickets sold
    sold = (
        db.query(func.coalesce(func.sum(Order.quantity), 0))
        .filter(
            Order.tier_id == tier.id,
            Order.status.in_([OrderStatus.CONFIRMED, OrderStatus.PENDING_PAYMENT]),
        )
        .scalar()
    )
    available = tier.total_quantity - int(sold or 0)

    # NAIVE STEP 2: Check stock in Python application memory
    if available < payload.quantity:
        raise StampedeException(
            status_code=status.HTTP_409_CONFLICT,
            code="INSUFFICIENT_STOCK",
            message=f"Only {available} tickets remaining for tier '{tier.name}'.",
        )

    # I/O delay simulating network/db roundtrip that widens the concurrency window
    time.sleep(0.02)

    # NAIVE STEP 3: Insert and commit order
    unit_price = tier.base_price_cents
    order = Order(
        user_id=current_user.id,
        event_id=event.id,
        tier_id=tier.id,
        quantity=payload.quantity,
        unit_price_cents=unit_price,
        total_cents=unit_price * payload.quantity,
        status=OrderStatus.CONFIRMED,
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


@router.post(
    "/holds/{hold_id}/checkout",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def checkout_hold(
    hold_id: uuid.UUID,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Stage S4 Saga Checkout.
    Transitions an active Redis hold to 'checkout_started' and creates an Order
    along with a transactional outbox event atomically.
    Requires 'Idempotency-Key' header.
    """
    if not idempotency_key or not idempotency_key.strip():
        raise BadRequestException("Missing required 'Idempotency-Key' header")

    order_service = OrderService(db=db)
    return order_service.start_checkout(
        hold_id=hold_id,
        user_id=current_user.id,
        idempotency_key=idempotency_key.strip(),
    )


@router.get(
    "/orders",
)
def list_my_orders(
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List authenticated user's orders newest first."""
    orders = (
        db.execute(
            select(Order)
            .where(Order.user_id == current_user.id)
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return {"items": [OrderResponse.model_validate(o) for o in orders]}


@router.get(
    "/orders/{order_id}",
    response_model=OrderResponse,
)
def get_order_by_id(
    order_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Fetch order details and current settlement status."""
    order_service = OrderService(db=db)
    return order_service.get_order(order_id=order_id, user_id=current_user.id)
