"""Flags and bank-credit matching. Plain code decides every tier.

`run_verification` rebuilds every tier, flag and match for one worker from
scratch, so it is safe to call after any change (upload, new line, edit).

The rules live in a pure, database-free core (`verify`) that takes dataclasses
and returns results, so they can be unit tested without a database.

Wording: a "flagged" line is a possible issue that is not counted. It is never
an accusation.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from lib import db
from lib.types import (
    DEMO_WORKER_ID,
    MATCH_TOLERANCE,
    MATCH_WINDOW_DAYS,
    TAMPER_THRESHOLD,
)

logger = logging.getLogger("tangtua.matching")

#: Flags are always listed in this order (shared contract).
FLAG_ORDER: tuple[str, ...] = (
    "possible_edit",
    "duplicate",
    "date_mismatch",
    "total_mismatch",
)

#: Lines that do not come from a platform document get their tier directly.
DIRECT_TIERS: dict[str, str] = {
    "self_declared": "self_declared",
    "promptpay": "payment_verified",
    "checkin": "confirmed_estimate",
}

# The tolerance as whole numbers so the 5% test needs no floating point.
_TOLERANCE_PCT = round(MATCH_TOLERANCE * 100)


# --- Pure core ---------------------------------------------------------------


@dataclass(frozen=True)
class LineInput:
    """One income line plus the facts about its document that the rules need."""

    id: str
    source_type: str
    source_name: str
    amount_thb: int
    earned_on: str
    period_start: Optional[str] = None
    period_end: Optional[str] = None
    created_at: str = ""
    tamper_score: Optional[float] = None
    tamper_flags: tuple[str, ...] = ()
    stated_total_thb: Optional[int] = None
    #: Extracted items as (date, amount_thb); None when there is no document.
    items: Optional[tuple[tuple[str, int], ...]] = None
    #: True when the owner corrected the amount or label by hand.
    edited: bool = False


@dataclass(frozen=True)
class CreditInput:
    id: str
    date: str
    amount_thb: int


@dataclass(frozen=True)
class LineResult:
    id: str
    tier: str
    counted: bool
    flags: tuple[str, ...] = ()
    matched_credit_id: Optional[str] = None
    match_reason: Optional[str] = None


def default_tier(source_type: str) -> str:
    """The tier a line holds before (or without) bank matching."""
    return DIRECT_TIERS.get(source_type, "platform_reported")


def is_platform(source_type: str) -> bool:
    return source_type not in DIRECT_TIERS


def ordered_flags(flags: Iterable[str]) -> tuple[str, ...]:
    """Known flags only, without repeats, in the contract order."""
    present = set(flags)
    return tuple(flag for flag in FLAG_ORDER if flag in present)


def _parse_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _outside_period(value: Optional[str], start: Optional[date], end: Optional[date]) -> bool:
    """True when a date cannot be shown to fall inside the document's period."""
    day = _parse_date(value)
    if day is None:
        return True  # an unreadable date cannot be confirmed, so it is a possible issue
    if start is not None and day < start:
        return True
    if end is not None and day > end:
        return True
    return False


def _has_date_mismatch(line: LineInput) -> bool:
    start = _parse_date(line.period_start)
    end = _parse_date(line.period_end)
    if start is None and end is None:
        return False  # no period to compare against
    if _outside_period(line.earned_on, start, end):
        return True
    return any(_outside_period(item_date, start, end) for item_date, _ in line.items or ())


def _has_total_mismatch(line: LineInput) -> bool:
    """The itemised lines must add up to the amount on the line.

    The line's own amount is checked as well as the printed total, so an amount
    the owner edits on the review page cannot drift away from the document
    without being flagged, and correcting a misread total to match the items
    clears the flag.
    """
    if not line.items:
        return False
    items_sum = sum(amount for _, amount in line.items)
    if items_sum != line.amount_thb:
        return True
    return (
        not line.edited
        and line.stated_total_thb is not None
        and items_sum != line.stated_total_thb
    )


def _has_possible_edit(line: LineInput) -> bool:
    if "possible_edit" in line.tamper_flags:
        return True
    return line.tamper_score is not None and line.tamper_score >= TAMPER_THRESHOLD


def _days_phrase(days: int) -> str:
    if days == 0:
        return "on period end"
    if days == 1:
        return "1 day after period end"
    return f"{days} days after period end"


def match_reason(line_amount: int, credit_amount: int, days_after: int) -> str:
    """Plain-language reason shown next to a bank-verified line."""
    when = _days_phrase(days_after)
    if credit_amount == line_amount:
        return f"same amount, {when}"
    difference = abs(credit_amount - line_amount)
    direction = "lower" if credit_amount < line_amount else "higher"
    return f"within {_TOLERANCE_PCT}% ({difference:,} baht {direction}), {when}"


def _within_tolerance(line_amount: int, credit_amount: int) -> bool:
    # abs(credit - line) <= 5% of the LINE amount, in whole numbers.
    return abs(credit_amount - line_amount) * 100 <= _TOLERANCE_PCT * line_amount


def verify(lines: Iterable[LineInput], credits: Iterable[CreditInput]) -> dict[str, LineResult]:
    """Decide the tier, flags and bank match of every line. Returns results by line id."""
    lines = list(lines)
    results: dict[str, LineResult] = {}

    # 1. Lines that do not come from a platform document.
    platform_lines: list[LineInput] = []
    for line in lines:
        if is_platform(line.source_type):
            platform_lines.append(line)
        else:
            results[line.id] = LineResult(
                id=line.id, tier=DIRECT_TIERS[line.source_type], counted=True
            )

    # 2. Flags. A duplicate is a LATER copy of an earlier line; the first stays.
    flags_by_id: dict[str, tuple[str, ...]] = {}
    seen: set[tuple[str, Optional[str], int]] = set()
    for line in sorted(platform_lines, key=lambda row: (row.created_at, row.id)):
        flags: list[str] = []
        if _has_possible_edit(line):
            flags.append("possible_edit")
        key = (line.source_name, line.period_end, line.amount_thb)
        if key in seen:
            flags.append("duplicate")
        if _has_date_mismatch(line):
            flags.append("date_mismatch")
        if _has_total_mismatch(line):
            flags.append("total_mismatch")
        if not flags:
            # Only a line that counts can make a later copy a duplicate. A flagged
            # file must never block the clean original the owner sends to replace it.
            seen.add(key)
        flags_by_id[line.id] = ordered_flags(flags)

    # 3. Bank matching for unflagged platform lines. A credit is used at most once.
    parsed_credits = []
    for credit in credits:
        credit_day = _parse_date(credit.date)
        if credit_day is None:
            logger.warning("Bank credit %s has an unreadable date and was not used", credit.id)
            continue
        parsed_credits.append((credit, credit_day))
    used: set[str] = set()
    ordered = sorted(
        platform_lines, key=lambda row: (row.earned_on, row.amount_thb, row.created_at, row.id)
    )
    unflagged = []
    for line in ordered:
        flags = flags_by_id[line.id]
        if flags:
            results[line.id] = LineResult(id=line.id, tier="flagged", counted=False, flags=flags)
        else:
            unflagged.append(line)

    def best_credit(line: LineInput, exact_only: bool):
        period_end = _parse_date(line.period_end) or _parse_date(line.earned_on)
        best = None
        if period_end is None or line.amount_thb <= 0:
            return None
        for credit, credit_day in parsed_credits:
            if credit.id in used:
                continue
            days_after = (credit_day - period_end).days
            if days_after < 0 or days_after > MATCH_WINDOW_DAYS:
                continue
            if exact_only and credit.amount_thb != line.amount_thb:
                continue
            if not _within_tolerance(line.amount_thb, credit.amount_thb):
                continue
            rank = (abs(credit.amount_thb - line.amount_thb), credit_day, credit.id)
            if best is None or rank < best[0]:
                best = (rank, credit, days_after)
        return best

    # Two passes over the lines, in the same order: exact amounts first, then
    # amounts within the tolerance. Otherwise a smaller line could take, as a
    # near match, the very deposit that matches a larger line exactly.
    for exact_only in (True, False):
        for line in unflagged:
            if line.id in results:
                continue
            best = best_credit(line, exact_only)
            if best is None:
                continue
            _, credit, days_after = best
            used.add(credit.id)
            results[line.id] = LineResult(
                id=line.id,
                tier="bank_verified",
                counted=True,
                matched_credit_id=credit.id,
                match_reason=match_reason(line.amount_thb, credit.amount_thb, days_after),
            )

    for line in unflagged:
        if line.id not in results:
            results[line.id] = LineResult(id=line.id, tier="platform_reported", counted=True)

    return results


# --- Database wrapper --------------------------------------------------------


def _items_of(evidence: Optional[db.Evidence]) -> Optional[tuple[tuple[str, int], ...]]:
    if evidence is None or not isinstance(evidence.extracted, dict):
        return None
    items = []
    for item in evidence.extracted.get("lines") or []:
        try:
            items.append((str(item.get("date") or ""), int(item["amount_thb"])))
        except (AttributeError, KeyError, TypeError, ValueError):
            logger.warning(
                "Evidence %s has an extracted item that could not be read: %r", evidence.id, item
            )
    return tuple(items)


def usable_credits(credit_rows: list, evidence_by_id: dict) -> list:
    """The bank credits that may be used to verify income.

    - Credits from a statement with a possible-edit signal are left out: a
      statement that may have been changed cannot verify anything.
    - The same deposit seen in two uploads of the same statement (the file sent
      twice, or as both PDF and CSV) counts once, so one real deposit can never
      verify two payouts. Two identical deposits inside ONE statement both count.
    """
    by_evidence: dict[str, list] = {}
    for credit in credit_rows:
        evidence = evidence_by_id.get(credit.evidence_id)
        if evidence is None:
            continue
        possibly_edited = "possible_edit" in (evidence.tamper_flags or ()) or (
            evidence.tamper_score is not None and evidence.tamper_score >= TAMPER_THRESHOLD
        )
        if possibly_edited:
            continue
        by_evidence.setdefault(credit.evidence_id, []).append(credit)

    def key(credit) -> tuple:
        return (credit.account_name, credit.date, credit.amount_thb)

    allowed: dict[tuple, int] = {}
    for rows in by_evidence.values():
        counts: dict[tuple, int] = {}
        for credit in rows:
            counts[key(credit)] = counts.get(key(credit), 0) + 1
        for item, count in counts.items():
            allowed[item] = max(allowed.get(item, 0), count)

    # Earliest upload first, so a line keeps the same matched credit run after run.
    upload_order = sorted(
        by_evidence, key=lambda eid: (evidence_by_id[eid].uploaded_at or "", eid)
    )
    taken: dict[tuple, int] = {}
    out = []
    for evidence_id in upload_order:
        for credit in sorted(by_evidence[evidence_id], key=lambda c: (c.date, c.id)):
            if taken.get(key(credit), 0) < allowed[key(credit)]:
                taken[key(credit)] = taken.get(key(credit), 0) + 1
                out.append(credit)
    return out


def run_verification(session: Session, worker_id: str = DEMO_WORKER_ID) -> None:
    """Rebuild every tier, flag and match for one worker from scratch."""
    session.flush()
    rows = (
        session.query(db.IncomeLine)
        .filter(db.IncomeLine.worker_id == worker_id)
        .order_by(db.IncomeLine.created_at, db.IncomeLine.id)
        .all()
    )
    evidence_by_id = {
        e.id: e for e in session.query(db.Evidence).filter(db.Evidence.worker_id == worker_id)
    }
    credit_rows = []
    if evidence_by_id:
        credit_rows = (
            session.query(db.Credit)
            .filter(db.Credit.evidence_id.in_(list(evidence_by_id)))
            .order_by(db.Credit.date, db.Credit.id)
            .all()
        )

    line_inputs = []
    for row in rows:
        evidence = evidence_by_id.get(row.evidence_id) if row.evidence_id else None
        line_inputs.append(
            LineInput(
                id=row.id,
                source_type=row.source_type,
                source_name=row.source_name,
                amount_thb=row.amount_thb,
                earned_on=row.earned_on,
                period_start=row.period_start,
                period_end=row.period_end,
                created_at=row.created_at,
                tamper_score=evidence.tamper_score if evidence else None,
                tamper_flags=tuple(evidence.tamper_flags or ()) if evidence else (),
                stated_total_thb=evidence.stated_total_thb if evidence else None,
                items=_items_of(evidence),
                edited=bool(row.edited_by_worker),
            )
        )
    credit_inputs = [
        CreditInput(id=c.id, date=c.date, amount_thb=c.amount_thb)
        for c in usable_credits(credit_rows, evidence_by_id)
    ]

    results = verify(line_inputs, credit_inputs)
    for row in rows:
        result = results[row.id]
        row.tier = result.tier
        row.counted = result.counted
        row.flags = list(result.flags)
        row.matched_credit_id = result.matched_credit_id
        row.match_reason = result.match_reason
    session.flush()
