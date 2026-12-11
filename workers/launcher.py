"""Background workers launcher.
Starts the worker modules listed in the WORKERS environment variable as separate subprocesses
so individual workers can be killed and restarted during chaos tests.
"""

import logging
import os
import signal
import subprocess
import sys
import time

logger = logging.getLogger(__name__)

WORKER_MODULES = {
    "scheduler": "workers.scheduler",
    "admitter": "workers.admitter",
    "pricing": "workers.pricing_worker",
    "expiry": "workers.expiry_worker",
    "order-timeout": "workers.order_timeout_worker",
    "outbox-publisher": "workers.outbox_publisher",
}


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [launcher] %(message)s",
    )
    raw = os.getenv(
        "WORKERS",
        "scheduler,admitter,pricing,expiry,order-timeout,outbox-publisher",
    )
    requested = [w.strip() for w in raw.split(",") if w.strip()]

    procs: dict[str, subprocess.Popen[bytes]] = {}
    for name in requested:
        module = WORKER_MODULES.get(name)
        if not module:
            logger.warning(f"Unknown worker '{name}', skipping.")
            continue
        logger.info(f"Launching worker '{name}' ({module})")
        procs[name] = subprocess.Popen([sys.executable, "-m", module])

    def shutdown(sig, frame) -> None:
        logger.info("Shutting down child workers...")
        for p in procs.values():
            p.terminate()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    while True:
        for name, proc in list(procs.items()):
            code = proc.poll()
            if code is not None:
                logger.warning(f"Worker '{name}' exited with code {code}; restarting...")
                procs[name] = subprocess.Popen([sys.executable, "-m", WORKER_MODULES[name]])
        time.sleep(2.0)


if __name__ == "__main__":
    main()
