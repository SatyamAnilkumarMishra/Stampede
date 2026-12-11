"""Hold schemas for Feature F6."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class HoldCreate(BaseModel):
    tier_id: uuid.UUID
    quantity: int = Field(gt=0, description="Quantity of tickets to hold")


class HoldResponse(BaseModel):
    hold_id: uuid.UUID
    tier_id: uuid.UUID
    quantity: int
    unit_price_cents: int
    total_cents: int
    expires_at: datetime
    seconds_remaining: int | None = None
    state: str = "active"

    model_config = ConfigDict(from_attributes=True)
