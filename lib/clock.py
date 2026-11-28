"""Demo clock.

The app's idea of "now" is real time plus an offset stored in the database. That
lets a demo jump to "the next morning" and keeps quiet hours (21:00 to 08:00 in
Thailand) from blocking a daytime demo held in another time zone.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

BANGKOK = ZoneInfo("Asia/Bangkok")
_OFFSET_KEY = "clock_offset_seconds"


def real_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """ISO 8601 UTC with a trailing Z, to the second."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str, naive_as=timezone.utc) -> datetime:
    """Parse an ISO 8601 timestamp. The result is always timezone-aware: a value
    with no zone is read as `naive_as` (UTC by default), so it can always be compared."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=naive_as)


def _offset(session: Optional[Session]) -> float:
    from lib import db

    def read(s: Session) -> float:
        row = s.get(db.Setting, _OFFSET_KEY)
        return float(row.value) if row else 0.0

    if session is not None:
        return read(session)
    with db.session_scope() as s:
        return read(s)


def now(session: Optional[Session] = None) -> datetime:
    """Current demo time (UTC, timezone-aware)."""
    return real_now() + timedelta(seconds=_offset(session))


def now_iso(session: Optional[Session] = None) -> str:
    return iso(now(session))


def now_bkk(session: Optional[Session] = None) -> datetime:
    return now(session).astimezone(BANGKOK)


def today_bkk(session: Optional[Session] = None) -> date:
    return now_bkk(session).date()


def _store(session: Session, seconds: float) -> None:
    from lib import db

    row = session.get(db.Setting, _OFFSET_KEY)
    if row is None:
        session.add(db.Setting(key=_OFFSET_KEY, value=str(seconds)))
    else:
        row.value = str(seconds)
    session.flush()


def set_now(session: Session, target: datetime) -> datetime:
    """Make the demo clock read `target` (timezone-aware) from this moment on."""
    if target.tzinfo is None:
        target = target.replace(tzinfo=BANGKOK)
    _store(session, (target - real_now()).total_seconds())
    return now(session)


def advance(session: Session, days: float = 0, hours: float = 0) -> datetime:
    _store(session, _offset(session) + days * 86400 + hours * 3600)
    return now(session)


def reset(session: Session) -> None:
    _store(session, 0.0)


def in_quiet_hours(moment: datetime) -> bool:
    """True between 21:00 and 08:00 Thailand time."""
    hour = moment.astimezone(BANGKOK).hour
    return hour >= 21 or hour < 8
