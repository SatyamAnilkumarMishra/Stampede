"""Order Timeout Worker.
Finds orders stuck in PENDING_PAYMENT beyond ORDER_TIMEOUT_SECONDS (e.g. 300s),
transitions them to TIMED_OUT, and releases the underlying Redis hold.
"""

import logging
import signal
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Order, OrderStatus
from app.db.session import get_db_session
from app.redis.client import get_redis
from app.redis.scripts.loader import run_script

logger = logging.getLogger(__name__)


class OrderTimeoutWorker:
    def __init__(
        self,
        db_session_factory: Any = None,
        redis_client: Any = None,
        timeout_seconds: int | None = None,
        poll_interval: float = 2.0,
    ) -> None:
        self.settings = get_settings()
        self.session_factory = db_session_factory or get_db_session
        self.redis = redis_client or get_redis()
        self.timeout_seconds = timeout_seconds or self.settings.ORDER_TIMEOUT_SECONDS
        self.poll_interval = poll_interval
        self.running = False

    def sweep_timed_out_orders(self, session: Session) -> int:
        """
        Scan orders that have been in PENDING_PAYMENT longer than timeout_seconds.
        """
        cutoff = datetime.now(UTC) - timedelta(seconds=self.timeout_seconds)

        stmt = (
            select(Order)
            .where(
                Order.status == OrderStatus.PENDING_PAYMENT,
                Order.created_at <= cutoff,
            )
            .limit(50)
        )

        orders = session.execute(stmt).scalars().all()
        if not orders:
            return 0

        timed_out_count = 0
        for order in orders:
            order.status = OrderStatus.TIMED_OUT
            order.failure_reason = "Order timed out waiting for payment confirmation"
            timed_out_count += 1

            if order.hold_id:
                hold_id_str = str(order.hold_id)
                tier_id_str = str(order.tier_id)
                user_id_str = str(order.user_id)

                # Release hold in Redis
                event_id_str = str(order.event_id)
                keys = [
                    f"hold:{hold_id_str}",
                    f"stock:{tier_id_str}",
                    "holds_expiry",
                    f"user_qty:{event_id_str}:{user_id_str}",
                    f"user_active_hold:{tier_id_str}:{user_id_str}",
                ]
                args = [hold_id_str, "order_saga"]
                run_script(self.redis, "release_hold", keys, args)

        session.commit()
        logger.info(f"[OrderTimeoutWorker] Timed out {timed_out_count} stale orders")
        return timed_out_count

    def run(self, max_iterations: int | None = None) -> None:
        self.running = True
        logger.info("[OrderTimeoutWorker] Starting order timeout sweeper loop...")
        iterations = 0

        while self.running:
            if max_iterations is not None and iterations >= max_iterations:
                break

            with self.session_factory() as session:
                try:
                    self.sweep_timed_out_orders(session)
                except Exception as e:
                    logger.exception(f"[OrderTimeoutWorker] Sweep error: {e}")
                    session.rollback()

            time.sleep(self.poll_interval)
            iterations += 1

    def stop(self) -> None:
        self.running = False


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    )
    worker = OrderTimeoutWorker()

    def handle_signal(sig: int, frame: Any) -> None:
        logger.info("Shutdown signal received, stopping order timeout worker...")
        worker.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    worker.run()


if __name__ == "__main__":
    main()
