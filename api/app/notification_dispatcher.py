"""Optional dispatcher process, isolated from ingestion and HTTP request workers."""

import argparse
import logging
import signal
import threading
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.notification_models import NotificationRuntime
from app.services.notification_queue import (
    dispatch_one,
    evaluate_clock,
    expand_events,
    prune_history,
    reap_exhausted_leases,
)
from app.services.notification_transport import keyring


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--healthcheck", action="store_true")
    parser.add_argument("--once", action="store_true", help="Run one bounded evaluation/delivery cycle")
    args = parser.parse_args()
    settings = get_settings()
    if args.healthcheck:
        with SessionLocal() as db:
            heartbeat = db.execute(
                select(NotificationRuntime.heartbeat_at).where(NotificationRuntime.name == "clock")
            ).scalar_one_or_none()
        return 0 if heartbeat and heartbeat > datetime.now(tz=UTC) - timedelta(seconds=180) else 1
    keyring(settings)
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    logger = logging.getLogger("notifications")
    logging.basicConfig(level=logging.INFO)
    failed = False
    while not stop.is_set():
        try:
            now = datetime.now(tz=UTC)
            with SessionLocal.begin() as db:
                evaluate_clock(db, now)
                expand_events(db, now)
                reap_exhausted_leases(db, now)
                prune_history(db, now, settings.notification_history_days)
            for _ in range(5):
                if stop.is_set() or not dispatch_one(SessionLocal, settings):
                    break
        except Exception:
            # SQL/transport exception strings may include sensitive bound values.
            logger.error("NOTIFICATION_CYCLE_FAILED")
            failed = True
        if args.once:
            break
        stop.wait(settings.notification_poll_seconds)
    return 1 if args.once and failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
