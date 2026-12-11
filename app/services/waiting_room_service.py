"""Virtual Waiting Room Service: FIFO sorted set queue and HMAC admission tokens."""

import hashlib
import hmac
import math
import time
import uuid
from typing import Any

from app.config import get_settings

settings = get_settings()


def create_admission_token(
    user_id: uuid.UUID,
    event_id: uuid.UUID,
    ttl_seconds: int = 600,
) -> str:
    """Generate an HMAC-SHA256 signed admission token for hold authorization."""
    expires_at = int(time.time()) + ttl_seconds
    raw_payload = f"{user_id}:{event_id}:{expires_at}"
    signature = hmac.new(
        settings.ADMISSION_TOKEN_SECRET.encode("utf-8"),
        raw_payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{raw_payload}:{signature}"


def verify_admission_token(
    token: str,
    user_id: uuid.UUID,
    event_id: uuid.UUID,
) -> tuple[bool, str]:
    """Verify validity, expiration, and signature of an admission token."""
    try:
        parts = token.split(":")
        if len(parts) != 4:
            return False, "Invalid token format."

        token_user_id, token_event_id, expires_at_str, signature = parts
        if token_user_id != str(user_id):
            return False, "Token user mismatch."
        if token_event_id != str(event_id):
            return False, "Token event mismatch."

        expires_at = int(expires_at_str)
        if time.time() > expires_at:
            return False, "Admission token has expired."

        expected_payload = f"{token_user_id}:{token_event_id}:{expires_at_str}"
        expected_sig = hmac.new(
            settings.ADMISSION_TOKEN_SECRET.encode("utf-8"),
            expected_payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(signature, expected_sig):
            return False, "Invalid token signature."

        return True, "Valid"
    except Exception:
        return False, "Token verification failed."


def join_waiting_room(
    redis_client: Any,
    event_id: uuid.UUID,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    """
    Add user to event waiting room queue.
    ZADD with NX ensures repeat joins preserve their original position.
    """
    now_micro = int(time.time() * 1_000_000)
    queue_key = f"waitroom:{event_id}"
    user_key = str(user_id)

    # ZADD with nx=True: only add if member does not already exist
    redis_client.zadd(queue_key, {user_key: now_micro}, nx=True)

    rank = redis_client.zrank(queue_key, user_key)
    queue_length = redis_client.zcard(queue_key)
    position = (rank + 1) if rank is not None else 1

    return {
        "state": "queued",
        "position": position,
        "queue_length": queue_length,
    }


def get_waiting_room_status(
    redis_client: Any,
    event_id: uuid.UUID,
    user_id: uuid.UUID,
    admit_rate_per_sec: int = 10,
) -> dict[str, Any]:
    """Inspect user status in waiting room: admitted, queued, or not_in_queue."""
    user_key = str(user_id)
    admitted_key = f"admitted:{event_id}:{user_key}"

    # 1. Check if user is already admitted
    admitted_token = redis_client.get(admitted_key)
    if admitted_token:
        ttl = redis_client.ttl(admitted_key)
        return {
            "state": "admitted",
            "position": 0,
            "eta_seconds": 0,
            "admission_token": admitted_token,
            "admission_expires_in": max(0, ttl) if ttl > 0 else 0,
        }

    # 2. Check queue position in sorted set
    queue_key = f"waitroom:{event_id}"
    rank = redis_client.zrank(queue_key, user_key)
    if rank is not None:
        position = rank + 1
        eta = math.ceil(position / max(1, admit_rate_per_sec))
        return {
            "state": "queued",
            "position": position,
            "eta_seconds": eta,
            "admission_token": None,
            "admission_expires_in": None,
        }

    # 3. Not in queue
    return {
        "state": "not_in_queue",
        "position": None,
        "eta_seconds": None,
        "admission_token": None,
        "admission_expires_in": None,
    }
