"""Background scheduler: once a minute, send whatever the nudge guardrails allow.

The scheduler only decides when to look. What exists is decided by
`nudges.evaluate_nudges` and what may be sent by `nudges.allowed`, both on the
demo clock, so "advance one day" in the demo controls behaves like real time.
"""
from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler

from lib import config, db, nudges
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.scheduler")

TICK_SECONDS = 60


def tick() -> int:
    """One pass. Never raises: a failed pass is logged and the next one runs as normal."""
    try:
        with db.session_scope() as session:
            worker = session.get(db.Worker, DEMO_WORKER_ID)
            if worker is None or not worker.contact_consent_at:
                return 0  # nothing proactive before the owner allows it
            sent = nudges.tick(session, DEMO_WORKER_ID)
            if config.line_enabled():
                from lib import line_bot

                line_bot.push_unsent(session, DEMO_WORKER_ID)
            return sent
    except Exception:  # noqa: BLE001 - keep the scheduler alive
        logger.exception("Scheduler pass failed")
        return 0


def start() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone=config.TIMEZONE)
    scheduler.add_job(tick, "interval", seconds=TICK_SECONDS, id="nudge_tick", max_instances=1, coalesce=True)
    scheduler.start()
    logger.info("Scheduler started: checking for due messages every %s seconds", TICK_SECONDS)
    return scheduler
