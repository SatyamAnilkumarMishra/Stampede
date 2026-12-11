"""Pydantic schemas for waitlist and notifications."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class WaitlistJoinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier_id: uuid.UUID
    quantity: int = Field(ge=1, le=20)


class WaitlistJoinResponse(BaseModel):
    entry_id: uuid.UUID
    position: int


class NotificationItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: str
    payload: dict[str, Any]
    created_at: datetime


class NotificationListResponse(BaseModel):
    items: list[NotificationItem]
