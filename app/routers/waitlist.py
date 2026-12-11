"""Waitlist and simulated notifications routers (Features F10 & F12)."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, get_db
from app.db.models import Notification, User
from app.redis.client import get_redis_client
from app.schemas.waitlist import (
    NotificationItem,
    NotificationListResponse,
    WaitlistJoinRequest,
    WaitlistJoinResponse,
)
from app.services.waitlist_service import join_waitlist, leave_waitlist

router = APIRouter(tags=["waitlist"])


@router.post(
    "/events/{event_id}/waitlist",
    response_model=WaitlistJoinResponse,
    status_code=status.HTTP_201_CREATED,
)
def post_waitlist(
    event_id: uuid.UUID,
    payload: WaitlistJoinRequest,
    db: Session = Depends(get_db),
    redis_client: Any = Depends(get_redis_client),
    current_user: User = Depends(get_current_user),
):
    """Join the FIFO waitlist for a ticket tier."""
    return join_waitlist(
        db=db,
        redis_client=redis_client,
        user=current_user,
        event_id=event_id,
        tier_id=payload.tier_id,
        quantity=payload.quantity,
    )


@router.delete(
    "/events/{event_id}/waitlist",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_waitlist(
    event_id: uuid.UUID,
    tier_id: uuid.UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    redis_client: Any = Depends(get_redis_client),
    current_user: User = Depends(get_current_user),
):
    """Leave the waitlist for an event (or specific tier)."""
    leave_waitlist(
        db=db,
        redis_client=redis_client,
        user=current_user,
        event_id=event_id,
        tier_id=tier_id,
    )
    return None


@router.get("/notifications", response_model=NotificationListResponse)
def get_my_notifications(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Fetch recent simulated notifications for the authenticated user."""
    items = (
        db.execute(
            select(Notification)
            .where(Notification.user_id == current_user.id)
            .order_by(Notification.created_at.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return NotificationListResponse(items=[NotificationItem.model_validate(i) for i in items])
