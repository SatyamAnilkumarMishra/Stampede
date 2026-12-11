"""Event and ticket tier schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.db.models import EventStatus


class TierCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    total_quantity: int = Field(gt=0)
    base_price_cents: int = Field(gt=0)
    min_multiplier: float = Field(default=1.0, ge=0.5)
    max_multiplier: float = Field(default=2.0)
    pricing_enabled: bool = True

    @model_validator(mode="after")
    def validate_multipliers(self) -> "TierCreate":
        if self.max_multiplier < self.min_multiplier:
            raise ValueError("max_multiplier must be greater than or equal to min_multiplier")
        return self


class EventCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="")
    venue: str = Field(min_length=1, max_length=255)
    starts_at: datetime
    sale_starts_at: datetime
    sale_ends_at: datetime
    waiting_room_enabled: bool = False
    waiting_room_admit_per_second: int = Field(default=10, gt=0)
    per_user_ticket_limit: int = Field(default=4, gt=0)
    hold_ttl_seconds: int = Field(default=300, gt=0)
    tiers: list[TierCreate] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_event_dates(self) -> "EventCreate":
        if self.sale_ends_at <= self.sale_starts_at:
            raise ValueError("sale_ends_at must be strictly after sale_starts_at")
        if self.starts_at <= self.sale_starts_at:
            raise ValueError("starts_at must be after sale_starts_at")
        return self


class TierResponse(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    name: str
    total_quantity: int
    base_price_cents: int
    min_multiplier: float
    max_multiplier: float
    pricing_enabled: bool
    available_quantity: int

    model_config = ConfigDict(from_attributes=True)


class EventResponse(BaseModel):
    id: uuid.UUID
    organizer_id: uuid.UUID
    name: str
    description: str
    venue: str
    starts_at: datetime
    sale_starts_at: datetime
    sale_ends_at: datetime
    status: EventStatus
    waiting_room_enabled: bool
    waiting_room_admit_per_second: int
    per_user_ticket_limit: int
    hold_ttl_seconds: int
    created_at: datetime
    tiers: list[TierResponse] = []

    model_config = ConfigDict(from_attributes=True)
