"""Order schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import OrderStatus


class NaiveOrderCreate(BaseModel):
    tier_id: uuid.UUID
    quantity: int = Field(gt=0, description="Number of tickets requested")


class OrderResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    event_id: uuid.UUID
    tier_id: uuid.UUID
    quantity: int
    unit_price_cents: int
    total_cents: int
    status: OrderStatus
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
