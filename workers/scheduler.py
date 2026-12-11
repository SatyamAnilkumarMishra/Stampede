"""Event Lifecycle Scheduler Worker (Feature F3).
Transitions events scheduled -> on_sale at sale_starts_at and on_sale -> ended at sale_ends_at
using conditional UPDATE ... WHERE status = expected so multiple instances never duplicate work.
"""

import logging
import signal
import sys
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.db.models import Event, EventStatus
from app.db.session import get_db_session

logger = logging.getLogger(__name__)


class EventScheduler:
    def __init__(self, db_session_factory: Any = None, poll_interval: float = 2.0) -> None:
        self.session_factory = db_session_factory or get_db_session
        self.poll_interval = poll_interval
        self.running = False

    def tick(self, session: Session, now: datetime | None = None) -> tuple[int, int]:
        """Run one scheduler tick. Returns (opened_count, ended_count)."""
        current_time = now or datetime.now(UTC)

        open_stmt = (
            update(Event)
            .where(
                Event.status == EventStatus.SCHEDULED,
                Event.sale_starts_at <= current_time,
                Event.sale_ends_at > current_time,
            )
            .values(status=EventStatus.ON_SALE, updated_at=current_time)
            .execution_options(synchronize_session=False)
        )
        opened = session.execute(open_stmt).rowcount or 0

        end_stmt = (
            update(Event)
            .where(
                Event.status.in_([EventStatus.ON_SALE, EventStatus.PAUSED, EventStatus.SOLD_OUT]),
                Event.sale_ends_at <= current_time,
            )
            .values(status=EventStatus.ENDED, updated_at=current_time)
            .execution_options(synchronize_session=False)
        )
        ended = session.execute(end_stmt).rowcount or 0

        if opened or ended:
            session.commit()
            logger.info(f"[EventScheduler] Transitioned opened={opened}, ended={ended}")
        return opened, ended

    def run(self, max_iterations: int | None = None) -> None:
        self.running = True
        iterations = 0
        logger.info("[EventScheduler] Starting event lifecycle scheduler...")
        while self.running:
            if max_iterations is not None and iterations >= max_iterations:
                break
            with self.session_factory() as session:
                try:
                    self.tick(session)
                except Exception as exc:
                    logger.exception(f"[EventScheduler] Tick failed: {exc}")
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
    scheduler = EventScheduler()

    def handle_signal(sig: int, frame: Any) -> None:
        scheduler.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)
    scheduler.run()


if __name__ == "__main__":
    main()
