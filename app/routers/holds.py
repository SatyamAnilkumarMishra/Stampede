"""Hold endpoints for Feature F6 (Atomic inventory hold)."""

import uuid

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, get_db
from app.core.errors import StampedeException
from app.core.rate_limit import check_rate_limit
from app.db.models import Event, User
from app.redis.client import get_redis_client
from app.schemas.holds import HoldCreate, HoldResponse
from app.services.hold_service import create_hold, get_hold, release_hold
from app.services.waiting_room_service import verify_admission_token

router = APIRouter(tags=["holds"])


@router.post(
    "/events/{event_id}/holds",
    response_model=HoldResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_event_hold(
    event_id: uuid.UUID,
    payload: HoldCreate,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    x_admission_token: str | None = Header(None, alias="X-Admission-Token"),
    db: Session = Depends(get_db),
    redis_client=Depends(get_redis_client),
    current_user: User = Depends(get_current_user),
):
    """
    Atomically hold inventory using reserve_hold.lua.
    Requires Idempotency-Key header to ensure safe retries.
    Requires X-Admission-Token when waiting room is enabled.
    Rate limited per user (10 requests per 10 seconds).
    """
    # Waiting Room Enforcement
    event = db.query(Event).filter(Event.id == event_id).first()
    if event and event.waiting_room_enabled:
        if not x_admission_token:
            raise StampedeException(
                status_code=403,
                code="NOT_ADMITTED",
                message="Admission token required. Please join the waiting room.",
            )
        valid, reason = verify_admission_token(x_admission_token, current_user.id, event_id)
        if not valid:
            raise StampedeException(
                status_code=403,
                code="NOT_ADMITTED",
                message=f"Invalid admission token: {reason}",
            )

    check_rate_limit(redis_client, "hold", str(current_user.id), limit=10, window_seconds=10)
    return create_hold(
        db=db,
        redis_client=redis_client,
        user=current_user,
        event_id=event_id,
        payload=payload,
        idempotency_key=idempotency_key,
    )


@router.get("/holds/{hold_id}", response_model=HoldResponse)
def get_hold_detail(
    hold_id: uuid.UUID,
    redis_client=Depends(get_redis_client),
    current_user: User = Depends(get_current_user),
):
    """Retrieve details and remaining TTL countdown for an active hold."""
    return get_hold(redis_client, current_user, hold_id)


@router.delete("/holds/{hold_id}", status_code=status.HTTP_204_NO_CONTENT)
def release_active_hold(
    hold_id: uuid.UUID,
    redis_client=Depends(get_redis_client),
    current_user: User = Depends(get_current_user),
):
    """Voluntarily release an active hold, returning stock to the pool."""
    release_hold(redis_client, current_user, hold_id, caller_scope="user")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
