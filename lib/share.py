"""Share links: create, resolve, log views, revoke, extend, list.

The raw token is shown once, when the link is created. Only its SHA-256 hash and
its last four characters (`token_hint`) are stored.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import timedelta
from typing import Callable

from sqlalchemy.orm import Session

from lib import clock, db
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("tangtua.share")

#: Called as `fn(session, grant)` after a view is logged. Failures are logged, never raised.
view_listeners: list[Callable[[Session, db.ShareGrant], None]] = []

MAX_RECIPIENT_LENGTH = 80
MIN_DAYS = 1
MAX_DAYS = 365
DEFAULT_DAYS = 30


class ShareError(ValueError):
    """Input the owner can correct. The message is safe to show."""


class ShareNotFound(Exception):
    """No link matches this token or id."""


class ShareGone(Exception):
    """The link exists but has expired or been revoked."""


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _clean_days(days: object, what: str = "expires_in_days") -> int:
    if isinstance(days, bool) or not isinstance(days, int):
        raise ShareError(f"{what} must be a whole number of days.")
    if not MIN_DAYS <= days <= MAX_DAYS:
        raise ShareError(f"{what} must be between {MIN_DAYS} and {MAX_DAYS} days.")
    return days


def status_of(session: Session, grant: db.ShareGrant) -> str:
    """`revoked`, `expired` or `active`, judged by the demo clock."""
    if grant.revoked_at:
        return "revoked"
    if clock.now(session) >= clock.parse_iso(grant.expires_at):
        return "expired"
    return "active"


def create_grant(
    session: Session,
    recipient_name: str,
    expires_in_days: int = DEFAULT_DAYS,
    worker_id: str = DEMO_WORKER_ID,
) -> tuple[db.ShareGrant, str]:
    """Create a link. Returns the grant and the raw token (which is never stored)."""
    if not isinstance(recipient_name, str):
        raise ShareError("recipient_name must be text.")
    recipient_name = recipient_name.strip()
    if not 1 <= len(recipient_name) <= MAX_RECIPIENT_LENGTH:
        raise ShareError(f"recipient_name must be 1 to {MAX_RECIPIENT_LENGTH} characters.")
    days = _clean_days(expires_in_days)

    token = secrets.token_urlsafe(32)
    now = clock.now(session)
    grant = db.ShareGrant(
        id=db.new_id("sg"),
        worker_id=worker_id,
        recipient_name=recipient_name,
        token_hash=hash_token(token),
        token_hint=token[-4:],
        expires_at=clock.iso(now + timedelta(days=days)),
        revoked_at=None,
        created_at=clock.iso(now),
    )
    session.add(grant)
    session.flush()
    return grant, token


def _find_by_token(session: Session, token: str) -> db.ShareGrant | None:
    if not isinstance(token, str) or not token:
        return None
    return session.query(db.ShareGrant).filter_by(token_hash=hash_token(token)).one_or_none()


def resolve(session: Session, token: str) -> db.ShareGrant:
    """The live grant for a token. Raises ShareNotFound or ShareGone."""
    grant = _find_by_token(session, token)
    if grant is None:
        raise ShareNotFound("This link does not exist.")
    status = status_of(session, grant)
    if status == "revoked":
        raise ShareGone("This link was revoked by its owner.")
    if status == "expired":
        raise ShareGone("This link has expired.")
    return grant


def record_view(session: Session, grant: db.ShareGrant) -> db.ShareView:
    """Log one view of a link, then tell the listeners."""
    view = db.ShareView(
        id=db.new_id("sv"), share_grant_id=grant.id, viewed_at=clock.now_iso(session)
    )
    session.add(view)
    session.flush()
    for listener in list(view_listeners):
        try:
            with session.begin_nested():  # a failing listener loses only its own writes
                listener(session, grant)
        except Exception:  # noqa: BLE001 - a listener must never break a view
            logger.exception(
                "Share view listener %s failed for link %s",
                getattr(listener, "__name__", listener),
                grant.id,
            )
    return view


def revoke(session: Session, token_or_id: str) -> db.ShareGrant:
    """Revoke a link by its id or its raw token. Revoking twice keeps the first time."""
    grant = session.get(db.ShareGrant, token_or_id) if token_or_id else None
    if grant is None:
        grant = _find_by_token(session, token_or_id)
    if grant is None:
        raise ShareNotFound("This link does not exist.")
    if not grant.revoked_at:
        grant.revoked_at = clock.now_iso(session)
        session.flush()
    return grant


def extend(session: Session, grant_id: str, days: int) -> db.ShareGrant:
    """Add days to a link. An expired link is extended from now. A revoked one cannot be."""
    days = _clean_days(days, "days")
    grant = session.get(db.ShareGrant, grant_id) if grant_id else None
    if grant is None:
        raise ShareNotFound("This link does not exist.")
    if grant.revoked_at:
        raise ShareGone("This link was revoked, so it cannot be extended.")
    start = max(clock.now(session), clock.parse_iso(grant.expires_at))
    grant.expires_at = clock.iso(start + timedelta(days=days))
    session.flush()
    return grant


def list_grants(session: Session, worker_id: str = DEMO_WORKER_ID) -> list[dict]:
    """Every link for a worker, newest first, with its status and access log."""
    grants = (
        session.query(db.ShareGrant)
        .filter(db.ShareGrant.worker_id == worker_id)
        .order_by(db.ShareGrant.created_at.desc(), db.ShareGrant.id)
        .all()
    )
    views_by_grant: dict[str, list[dict]] = {g.id: [] for g in grants}
    if grants:
        views = (
            session.query(db.ShareView)
            .filter(db.ShareView.share_grant_id.in_(list(views_by_grant)))
            .order_by(db.ShareView.viewed_at, db.ShareView.id)
        )
        for view in views:
            views_by_grant[view.share_grant_id].append({"viewed_at": view.viewed_at})
    return [
        {
            "id": g.id,
            "token_hint": g.token_hint,
            "recipient_name": g.recipient_name,
            "created_at": g.created_at,
            "expires_at": g.expires_at,
            "revoked_at": g.revoked_at,
            "status": status_of(session, g),
            "access_log": views_by_grant[g.id],
        }
        for g in grants
    ]
