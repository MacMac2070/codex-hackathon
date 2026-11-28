"""Passport numbers: monthly totals, average, stability and verified share.

`compute_metrics` is pure. It accepts income lines as database rows, Passport
line dicts or any object with `amount_thb`, `earned_on`, `tier`, `counted` and
`label`.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from lib.types import STABLE_MONTH_RATIO, VERIFIED_TIERS

_STABLE_PCT = round(STABLE_MONTH_RATIO * 100)


def _get(line: Any, name: str) -> Any:
    if isinstance(line, dict):
        return line.get(name)
    return getattr(line, name, None)


def _round_half_up(numerator: int, denominator: int) -> int:
    """Whole-number division rounded half up (for non-negative amounts)."""
    return (2 * numerator + denominator) // (2 * denominator)


def _twice_median(values: list[int]) -> int:
    """Twice the median, so the result stays a whole number."""
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return 2 * ordered[middle]
    return ordered[middle - 1] + ordered[middle]


def compute_metrics(lines: Iterable[Any], as_of_month: Optional[str] = None) -> dict:
    """Return `{"summary": {...numbers...}, "months": [...]}` in the Passport shape.

    `as_of_month` (YYYY-MM) is the month still in progress. It is marked
    `in_progress` and left out of the average, range, stable months and months
    covered, unless it is the only month there is. Totals, verified share,
    flagged count and income streams always use every line.
    """
    counted_by_month: dict[str, int] = {}
    verified_by_month: dict[str, int] = {}
    labels: set[str] = set()
    counted_total = 0
    verified_total = 0
    flagged_count = 0

    for line in lines:
        tier = _get(line, "tier")
        if tier == "flagged":
            flagged_count += 1
        if not _get(line, "counted") or tier == "flagged":
            continue
        amount = int(_get(line, "amount_thb") or 0)
        month = str(_get(line, "earned_on") or "")[:7]
        counted_total += amount
        counted_by_month[month] = counted_by_month.get(month, 0) + amount
        labels.add(str(_get(line, "label") or ""))
        if tier in VERIFIED_TIERS:
            verified_total += amount
            verified_by_month[month] = verified_by_month.get(month, 0) + amount

    months = [
        {
            "month": month,
            "counted_thb": counted_by_month[month],
            "verified_thb": verified_by_month.get(month, 0),
            "in_progress": month == as_of_month,
        }
        for month in sorted(counted_by_month)
    ]

    # Complete months drive the average. A lone in-progress month still counts,
    # so a brand-new owner does not see a row of zeros.
    complete = [row["counted_thb"] for row in months if not row["in_progress"]]
    if not complete:
        complete = [row["counted_thb"] for row in months]

    if complete:
        average = _round_half_up(sum(complete), len(complete))
        low, high = min(complete), max(complete)
        twice_median = _twice_median(complete)
        # month >= 70% of the median, in whole numbers.
        stable = sum(1 for total in complete if 200 * total >= _STABLE_PCT * twice_median)
    else:
        average = low = high = stable = 0

    verified_share = (
        _round_half_up(verified_total * 100, counted_total) / 100 if counted_total else 0.0
    )

    return {
        "summary": {
            "avg_monthly_income_thb": average,
            "min_month_thb": low,
            "max_month_thb": high,
            "stable_months": stable,
            "months_covered": len(complete),
            "verified_share": verified_share,
            "counted_total_thb": counted_total,
            "flagged_count": flagged_count,
            "income_streams": len(labels),
        },
        "months": months,
    }
