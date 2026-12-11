"""Pydantic schemas for admin operations, DLQ, and reconciliation."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DeadLetterItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    original_topic: str
    message_key: str | None
    payload: dict[str, Any]
    headers: dict[str, Any] | None
    error_type: str
    error_message: str
    attempts: int
    failed_at: datetime
    replayed_at: datetime | None


class DeadLetterListResponse(BaseModel):
    items: list[DeadLetterItem]


class ReconcileCorrection(BaseModel):
    tier_id: str
    tier_name: str
    old_stock: int | None
    new_stock: int
    reason: str


class ReconcileResponse(BaseModel):
    corrections: list[ReconcileCorrection]
    invariant: list[dict[str, Any]]


class IncreaseTierQuantityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    additional_quantity: int = Field(gt=0, le=100000)


class IncreaseTierQuantityResponse(BaseModel):
    tier_id: uuid.UUID
    old_quantity: int
    new_quantity: int
    redis_stock: int
