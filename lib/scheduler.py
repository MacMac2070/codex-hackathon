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
    sent = 0
    try:
        with db.session_scope() as session:
            worker = session.get(db.Worker, DEMO_WORKER_ID)
            # Nothing proactive before the owner allows it.
            if worker is not None and worker.contact_consent_at:
                sent = nudges.tick(session, DEMO_WORKER_ID)
    except Exception:  # noqa: BLE001 - keep the scheduler alive
        logger.exception("Scheduler pass failed")
    try:
        # Keep the ledger files current for tools that read files rather than the API.
        from lib import ledger

        with db.session_scope() as session:
            ledger.export_files(session, DEMO_WORKER_ID)
    except Exception:  # noqa: BLE001
        logger.exception("Could not refresh the ledger files")
    if config.line_enabled():
        # Separate from the nudges on purpose: a failing LINE push must never undo
        # them, and replies to the owner's own uploads are delivered even when
        # proactive messages are off. No database transaction is open during the call.
        try:
            from lib import line_bot

            line_bot.push_unsent(DEMO_WORKER_ID)
        except Exception:  # noqa: BLE001
            logger.exception("LINE push failed; it will be retried on the next pass")
    return sent


def start() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone=config.TIMEZONE)
    scheduler.add_job(tick, "interval", seconds=TICK_SECONDS, id="nudge_tick", max_instances=1, coalesce=True)
    scheduler.start()
    logger.info("Scheduler started: checking for due messages every %s seconds", TICK_SECONDS)
    return scheduler
