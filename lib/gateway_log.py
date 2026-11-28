"""The gateway's step-by-step log: what happened to each payment, in order.

Every payment leaves a short trail here so the page at /gateway can show it:
charge created, charge paid, notification sent, signature verified or rejected,
income recorded, duplicate ignored. Both sides of the fence write to it, the
simulated gateway (`lib.gateway`) and our app (`lib.payments`); with a real
provider each side would keep its own log.

It is a display log, not a source of truth. Nothing reads it to decide whether a
payment counts: that is the charge table and the income lines. For the same
reason a step that cannot be written is reported in the server log and goes no
further: it must never stop a payment from being recorded, turn a rejected
notification into a server error, or hold up a genuine one.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from lib import clock, db
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.gateway_log")

# Each kind of step, and who takes it.
ACTORS: dict[str, str] = {
    "charge_created": "gateway",
    "charge_paid": "customer",
    "webhook_sent": "gateway",
    "signature_verified": "app",
    "signature_rejected": "app",
    "income_recorded": "app",
    "duplicate_ignored": "app",
    "notification_refused": "app",  # signed correctly, but the charge is unknown, unpaid or the amounts differ
}

DEFAULT_LIMIT = 100
MAX_LIMIT = 200


def short_signature(signature: Optional[str]) -> str:
    """A signature cut down for display: `9f3ab2c1…e04d`.

    A rejected signature is whatever a stranger chose to send, so it is reduced
    to plain letters and digits before it is stored or shown.
    """
    text = "".join(ch for ch in (signature or "").strip()[:128] if ch.isascii() and ch.isalnum())
    return text if len(text) <= 12 else f"{text[:8]}…{text[-4:]}"


def _check(kind: str) -> None:
    if kind not in ACTORS:
        raise ValueError(f"Unknown gateway log step: {kind}")


def _add(
    session: Session,
    kind: str,
    *,
    charge_id: Optional[str] = None,
    amount_thb: Optional[int] = None,
    worker_id: str = DEMO_WORKER_ID,
    **detail,
) -> db.GatewayEvent:
    step = db.GatewayEvent(
        worker_id=worker_id,
        kind=kind,
        charge_id=charge_id,
        amount_thb=amount_thb,
        detail={name: value for name, value in detail.items() if value is not None},
        created_at=clock.now_iso(session),
    )
    session.add(step)
    session.flush()
    return step


def record(session: Session, kind: str, **fields) -> Optional[db.GatewayEvent]:
    """Add one step inside the caller's transaction.

    `fields` are `charge_id`, `amount_thb`, `worker_id` and any details to keep
    (those that are None are left out). The step is written inside a savepoint,
    so if it fails, the failure is reported in the server log and the caller's
    transaction carries on untouched. Returns None in that case.
    """
    _check(kind)
    try:
        with session.begin_nested():
            return _add(session, kind, **fields)
    except Exception:  # noqa: BLE001 - reported here; see the module docstring for why it is not raised
        logger.exception("Could not write the %s step to the gateway log", kind)
        return None


def record_alone(kind: str, **fields) -> None:
    """Add one step in a transaction of its own. Call with NO transaction open.

    For the moments when the caller has none: just before a notification is
    sent, and just after one was turned away (the handler's own transaction has
    been rolled back by then). A failure is reported and not raised, as in `record`.
    """
    _check(kind)
    try:
        with db.session_scope() as session:
            _add(session, kind, **fields)
    except Exception:  # noqa: BLE001 - reported here; see the module docstring for why it is not raised
        logger.exception("Could not write the %s step to the gateway log", kind)


def to_dict(step: db.GatewayEvent) -> dict:
    detail = dict(step.detail or {})
    return {
        "id": step.id,
        "kind": step.kind,
        # A forged notification is sent by an outsider, not by the gateway.
        "actor": "outsider" if detail.get("forged") else ACTORS.get(step.kind, "gateway"),
        "charge_id": step.charge_id,
        "amount_thb": step.amount_thb,
        "detail": detail,
        "created_at": step.created_at,
    }


def since(
    session: Session,
    after: Optional[int] = None,
    limit: int = DEFAULT_LIMIT,
    worker_id: str = DEMO_WORKER_ID,
) -> list[db.GatewayEvent]:
    """Steps in the order they happened (oldest first).

    With `after`, the next `limit` steps whose id is greater. Without it, the
    most recent `limit` steps, so a page that has just opened starts at the
    present instead of at the beginning of time.
    """
    limit = max(1, min(int(limit), MAX_LIMIT))
    query = session.query(db.GatewayEvent).filter_by(worker_id=worker_id)
    if after is None:
        return query.order_by(db.GatewayEvent.id.desc()).limit(limit).all()[::-1]
    return query.filter(db.GatewayEvent.id > after).order_by(db.GatewayEvent.id).limit(limit).all()


def summary(session: Session, worker_id: str = DEMO_WORKER_ID) -> dict:
    """Totals over the whole log, for the one-line tally above the timeline."""
    rows = (
        session.query(
            db.GatewayEvent.kind,
            func.count(db.GatewayEvent.id),
            func.coalesce(func.sum(db.GatewayEvent.amount_thb), 0),
        )
        .filter_by(worker_id=worker_id)
        .group_by(db.GatewayEvent.kind)
        .all()
    )
    counts = {kind: (int(count), int(total)) for kind, count, total in rows}
    return {
        "recorded": counts.get("income_recorded", (0, 0))[0],
        "recorded_thb": counts.get("income_recorded", (0, 0))[1],
        "duplicates_ignored": counts.get("duplicate_ignored", (0, 0))[0],
        "rejected": counts.get("signature_rejected", (0, 0))[0],
    }


def feed(
    session: Session,
    after: Optional[int] = None,
    limit: int = DEFAULT_LIMIT,
    worker_id: str = DEMO_WORKER_ID,
) -> dict:
    """What `GET /api/gateway/events` returns.

    `oldest_id` lets a page notice that the log was cleared (a demo reset): any
    step it is still showing with a smaller id no longer exists.
    """
    oldest, latest = (
        session.query(func.min(db.GatewayEvent.id), func.max(db.GatewayEvent.id))
        .filter_by(worker_id=worker_id)
        .one()
    )
    return {
        "items": [to_dict(step) for step in since(session, after, limit, worker_id)],
        "oldest_id": oldest,
        "latest_id": latest,
        "summary": summary(session, worker_id),
    }
