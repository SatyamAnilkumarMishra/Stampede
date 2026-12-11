"""Crowd Simulator Service (Feature F16).
Drives realistic concurrent bot traffic against an event so the entire Stampede
pipeline (waiting room, dynamic pricing, atomic holds, saga, invariant) can be
demonstrated in 60 seconds.
"""

import logging
import random
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func

from app.core.errors import StampedeException
from app.db.models import Event, Order, OrderStatus, TicketTier, User, UserRole
from app.db.session import get_session_local
from app.kafka.producer import get_producer
from app.redis.client import get_redis_client
from app.schemas.holds import HoldCreate
from app.services.hold_service import create_hold
from app.services.order_service import OrderService
from app.services.waiting_room_service import join_waiting_room
from workers.admitter import admit_users_for_event
from workers.order_finalizer import OrderFinalizer
from workers.outbox_publisher import OutboxPublisher
from workers.payment_consumer import PaymentConsumer

logger = logging.getLogger(__name__)


@dataclass
class SimulationState:
    simulation_id: str
    event_id: str
    bot_count: int
    join_spread_seconds: float
    payment_failure_rate: float
    status: str = "running"
    joined: int = 0
    admitted: int = 0
    held: int = 0
    confirmed: int = 0
    failed: int = 0
    abandoned: int = 0
    rejected: int = 0
    oversold: int = 0
    stock_remaining: int = 0
    total_quantity: int = 0
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    finished_at: str | None = None
    stop_requested: bool = False
    bot_user_ids: list[uuid.UUID] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "simulation_id": self.simulation_id,
                "event_id": self.event_id,
                "bot_count": self.bot_count,
                "status": self.status,
                "joined": self.joined,
                "admitted": self.admitted,
                "held": self.held,
                "confirmed": self.confirmed,
                "failed": self.failed,
                "abandoned": self.abandoned,
                "rejected": self.rejected,
                "oversold": self.oversold,
                "stock_remaining": self.stock_remaining,
                "total_quantity": self.total_quantity,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
            }


_SIMULATIONS: dict[str, SimulationState] = {}
_SIM_LOCK = threading.Lock()


def start_simulation(
    event_id: uuid.UUID,
    bot_count: int = 100,
    join_spread_seconds: float = 2.0,
    payment_failure_rate_override: float = 0.2,
    db_session_factory: Any = None,
    redis_client: Any = None,
    background: bool = True,
) -> SimulationState:
    sim_id = str(uuid.uuid4())
    state = SimulationState(
        simulation_id=sim_id,
        event_id=str(event_id),
        bot_count=bot_count,
        join_spread_seconds=join_spread_seconds,
        payment_failure_rate=payment_failure_rate_override,
    )
    with _SIM_LOCK:
        _SIMULATIONS[sim_id] = state

    session_factory = db_session_factory or get_session_local()
    r_client = redis_client or get_redis_client()

    if background:
        t = threading.Thread(
            target=_run_simulation,
            args=(state, session_factory, r_client),
            daemon=True,
        )
        t.start()
    else:
        _run_simulation(state, session_factory, r_client)

    return state


def get_simulation(simulation_id: str) -> SimulationState | None:
    with _SIM_LOCK:
        return _SIMULATIONS.get(simulation_id)


def stop_simulation(simulation_id: str, db_session_factory: Any = None) -> bool:
    with _SIM_LOCK:
        state = _SIMULATIONS.get(simulation_id)
        if not state:
            return False
        state.stop_requested = True
        state.status = "stopped"

    # Clean up synthetic bot users without orders
    session_factory = db_session_factory or get_session_local()
    with session_factory() as db:
        for uid in state.bot_user_ids:
            has_orders = db.query(Order.id).filter(Order.user_id == uid).first()
            if not has_orders:
                user = db.get(User, uid)
                if user:
                    db.delete(user)
        db.commit()
    return True


def _run_simulation(state: SimulationState, session_factory: Any, redis_client: Any) -> None:
    event_uuid = uuid.UUID(state.event_id)
    bus = get_producer()

    try:
        with session_factory() as db:
            event = db.get(Event, event_uuid)
            if not event or not event.tiers:
                state.status = "failed"
                return
            tier_ids = [t.id for t in event.tiers]
            total_qty = sum(t.total_quantity for t in event.tiers)
            waiting_room_enabled = event.waiting_room_enabled
            state.total_quantity = total_qty

            # Pre-create bot users
            bots: list[uuid.UUID] = []
            for i in range(state.bot_count):
                if state.stop_requested:
                    break
                bot = User(
                    id=uuid.uuid4(),
                    email=f"bot_{state.simulation_id[:8]}_{i}@sim.stampede.local",
                    password_hash="sim-bot",
                    role=UserRole.CUSTOMER,
                )
                db.add(bot)
                bots.append(bot.id)
            db.commit()
            state.bot_user_ids = bots

        def run_bot(bot_id: uuid.UUID) -> None:
            if state.stop_requested:
                return
            if state.join_spread_seconds > 0:
                time.sleep(random.uniform(0, state.join_spread_seconds))

            with session_factory() as bot_db:
                bot_user = bot_db.get(User, bot_id)
                if not bot_user:
                    return

                if waiting_room_enabled:
                    try:
                        join_waiting_room(bot_db, redis_client, bot_user, event_uuid)
                        with state._lock:
                            state.joined += 1
                        admit_users_for_event(
                            redis_client, event_uuid, admit_count=max(10, state.bot_count)
                        )
                        with state._lock:
                            state.admitted += 1
                    except Exception:
                        pass
                else:
                    with state._lock:
                        state.joined += 1
                        state.admitted += 1

                target_tier = random.choice(tier_ids)
                try:
                    hold = create_hold(
                        db=bot_db,
                        redis_client=redis_client,
                        user=bot_user,
                        event_id=event_uuid,
                        payload=HoldCreate(tier_id=target_tier, quantity=1),
                        idempotency_key=f"sim-{state.simulation_id}-{bot_id}",
                    )
                    with state._lock:
                        state.held += 1
                except StampedeException:
                    with state._lock:
                        state.rejected += 1
                    return

                # Abandon ~15% of holds; check out the rest
                if random.random() < 0.15:
                    with state._lock:
                        state.abandoned += 1
                    return

                try:
                    order_svc = OrderService(db=bot_db, redis_client=redis_client)
                    order_svc.start_checkout(
                        hold_id=hold.hold_id,
                        user_id=bot_id,
                        idempotency_key=f"sim-chk-{bot_id}",
                    )
                except Exception:
                    with state._lock:
                        state.rejected += 1

        max_workers = min(25, max(1, state.bot_count))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            list(pool.map(run_bot, state.bot_user_ids))

        # Drive local saga settlement for pending outbox events created by this simulation
        with session_factory() as db:
            publisher = OutboxPublisher(db_session_factory=lambda: db, producer=bus)
            publisher.publish_pending_events(db)

        payment_worker = PaymentConsumer(
            db_session_factory=session_factory,
            producer=bus,
            failure_rate=state.payment_failure_rate,
            simulate_latency=False,
        )
        finalizer = OrderFinalizer(
            db_session_factory=session_factory,
            redis_client=redis_client,
            producer=bus,
        )

        if hasattr(bus, "topics"):
            for msg in list(bus.topics.get("order.created", [])):
                payment_worker.process_message(msg)
            bus.topics.get("order.created", []).clear()

            for topic in ("payment.succeeded", "payment.failed"):
                for msg in list(bus.topics.get(topic, [])):
                    finalizer.process_message(msg)
                bus.topics.get(topic, []).clear()

        # Compute final database + Redis metrics
        with session_factory() as db:
            confirmed = int(
                db.query(func.coalesce(func.sum(Order.quantity), 0))
                .filter(Order.event_id == event_uuid, Order.status == OrderStatus.CONFIRMED)
                .scalar()
                or 0
            )
            failed = int(
                db.query(func.coalesce(func.sum(Order.quantity), 0))
                .filter(Order.event_id == event_uuid, Order.status == OrderStatus.FAILED)
                .scalar()
                or 0
            )
            tiers = db.query(TicketTier).filter(TicketTier.event_id == event_uuid).all()
            stock_rem = sum(int(redis_client.get(f"stock:{t.id}") or 0) for t in tiers)
            total_qty = sum(t.total_quantity for t in tiers)

            with state._lock:
                state.confirmed = confirmed
                state.failed = failed
                state.stock_remaining = stock_rem
                state.total_quantity = total_qty
                state.oversold = max(0, confirmed - total_qty)
                if not state.stop_requested:
                    state.status = "completed"
                state.finished_at = datetime.now(UTC).isoformat()

    except Exception as exc:
        logger.exception(f"[CrowdSimulator] Simulation {state.simulation_id} failed: {exc}")
        state.status = "failed"
        state.finished_at = datetime.now(UTC).isoformat()
