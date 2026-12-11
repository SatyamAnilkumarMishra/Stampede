"""Virtual Waiting Room API endpoints (Feature F4)."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, get_db
from app.core.errors import StampedeException
from app.db.models import Event, User
from app.redis.client import get_redis_client
from app.services.waiting_room_service import (
    get_waiting_room_status,
    join_waiting_room,
)

router = APIRouter(prefix="/events/{event_id}/waiting-room", tags=["waiting_room"])


@router.post("/join", status_code=status.HTTP_200_OK)
def join_event_waiting_room(
    event_id: uuid.UUID,
    db: Session = Depends(get_db),
    redis_client=Depends(get_redis_client),
    current_user: User = Depends(get_current_user),
):
    """Join the waiting room queue for an event."""
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise StampedeException(status_code=404, code="EVENT_NOT_FOUND", message="Event not found.")

    if not event.waiting_room_enabled:
        return {
            "state": "admitted",
            "position": 0,
            "queue_length": 0,
            "message": "Waiting room is disabled for this event. Direct booking permitted.",
        }

    return join_waiting_room(
        redis_client=redis_client,
        event_id=event_id,
        user_id=current_user.id,
    )


@router.get("/status", status_code=status.HTTP_200_OK)
def check_event_waiting_room_status(
    event_id: uuid.UUID,
    db: Session = Depends(get_db),
    redis_client=Depends(get_redis_client),
    current_user: User = Depends(get_current_user),
):
    """Retrieve queue position, estimated wait time, or admission token."""
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise StampedeException(status_code=404, code="EVENT_NOT_FOUND", message="Event not found.")

    return get_waiting_room_status(
        redis_client=redis_client,
        event_id=event_id,
        user_id=current_user.id,
        admit_rate_per_sec=event.waiting_room_admit_per_second,
    )
