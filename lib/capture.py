"""Automatic capture: income recorded with little or no effort from the owner.

- A (simulated) PromptPay payment notification creates a `payment_verified` line
  with no owner input at all.
- The evening check-in turns one tap ("good", "okay", "slow" or "same as usual")
  into a `confirmed_estimate` based on the owner's own recent average.

Every integration here is simulated and labelled as such in the UI.
"""
from __future__ import annotations

import random
import statistics
from datetime import date, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from lib import clock, db, matching, messages, pipeline
from lib.messages import B, money
from lib.types import DEMO_WORKER_ID

PROMPTPAY_LABEL = "PromptPay sales"
PROMPTPAY_SOURCE = "PromptPay QR (simulated)"
CASH_LABEL = "Cash sales"
CHECKIN_SOURCE = "Evening check-in"

DEFAULT_USUAL_THB = 500
CHECKIN_LEVELS = {"good": 1.3, "okay": 1.0, "slow": 0.6, "same": 1.0}

# Invented payer names for the simulated payment feed.
_PAYERS = ["Khun Ploy", "Khun Nat", "Khun Somsak", "Khun Mai", "Khun Arthit", "Khun Fah"]


def simulate_payment(
    session: Session,
    amount_thb: Optional[int] = None,
    payer: Optional[str] = None,
    worker_id: str = DEMO_WORKER_ID,
    announce: bool = True,
) -> db.IncomeLine:
    """A PromptPay QR payment arrives: record it with no input from the owner."""
    if amount_thb is None:
        amount_thb = random.choice([45, 60, 80, 120, 150, 180, 240, 350])
    return record_payment(session, amount_thb, payer or random.choice(_PAYERS), worker_id=worker_id, announce=announce)


def record_payment(
    session: Session,
    amount_thb: int,
    payer: Optional[str] = None,
    *,
    worker_id: str = DEMO_WORKER_ID,
    reference: Optional[str] = None,
    announce: bool = True,
    account_id: Optional[str] = None,
) -> db.IncomeLine:
    """Record one payment that payment data told us about. No owner input.

    `reference` is the payment gateway's charge id when the payment came through
    the gateway webhook; it is kept on the line as its source reference.
    `account_id` is the bank account it landed in; without one, the default.
    """
    from lib import accounts  # imported here: accounts imports messages, as this module does

    account = accounts.get(session, account_id, worker_id) or accounts.default(session, worker_id)
    payer = (payer or "customer").strip()[:40]
    now = clock.now_bkk(session)
    via_gateway = bool(reference)
    line = pipeline.add_income_line(
        session,
        label=PROMPTPAY_LABEL,
        amount_thb=amount_thb,
        earned_on=now.date().isoformat(),
        source_type="promptpay",
        source_name=PROMPTPAY_SOURCE,
        raw_text=(
            f"Paid by QR through the payment gateway (simulated), charge {reference}, payer {payer}, {now:%H:%M}"
            if via_gateway
            else f"PromptPay payment from {payer} at {now:%H:%M} (simulated)"
        ),
        worker_id=worker_id,
    )
    if via_gateway:
        line.line_ref = reference
    line.account_id = account.id if account else None
    session.flush()
    into = accounts.label(account) if account else None
    if announce:
        messages.post(
            session,
            "bot",
            "payment",
            {
                "amount_thb": line.amount_thb,
                "source": (
                    B("พร้อมเพย์ผ่านเกตเวย์ (จำลอง)", "PromptPay via gateway (simulated)")
                    if via_gateway
                    else B("พร้อมเพย์ (จำลอง)", "PromptPay (simulated)")
                ),
                "account": into,
                "time": f"{now:%H:%M}",
                "line_id": line.id,
                "tier": line.tier,
                "payer": payer,
            },
            worker_id,
        )
    messages.log(
        session,
        "payment_recorded",
        f"บันทึกเงินเข้าพร้อมเพย์ {money(line.amount_thb)} อัตโนมัติ (จำลอง)",
        f"Recorded a PromptPay payment of {money(line.amount_thb)} automatically (simulated)",
        worker_id,
        line_id=line.id,
    )
    return line


def is_daily_cash(line) -> bool:
    """A cash line for one day. A self-declared line entered for a whole month
    carries a period, and must not be mistaken for a single day's sales."""
    return (
        line.label == CASH_LABEL
        and line.source_type in ("checkin", "self_declared")
        and not line.period_start
    )


def is_statement_for_a_period(line) -> bool:
    """A line that sums up more than a week (a monthly app statement, a
    self-declared month). It belongs in monthly totals, but would distort a
    daily or weekly view because the whole amount lands on one date."""
    start, end = getattr(line, "period_start", None), getattr(line, "period_end", None)
    if not start or not end:
        return False
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days > 7
    except ValueError:
        return False


def _cash_lines(session: Session, worker_id: str):
    rows = (
        session.query(db.IncomeLine)
        .filter(
            db.IncomeLine.worker_id == worker_id,
            db.IncomeLine.label == CASH_LABEL,
            db.IncomeLine.source_type.in_(("checkin", "self_declared")),
        )
        .all()
    )
    return [row for row in rows if is_daily_cash(row)]


def usual_daily(session: Session, worker_id: str = DEMO_WORKER_ID, today: Optional[date] = None) -> int:
    """The owner's usual day of cash sales: the median of the last 28 recorded days."""
    today = today or clock.today_bkk(session)
    start = (today - timedelta(days=28)).isoformat()
    per_day: dict[str, int] = {}
    for line in _cash_lines(session, worker_id):
        if start <= line.earned_on < today.isoformat():
            per_day[line.earned_on] = per_day.get(line.earned_on, 0) + line.amount_thb
    if not per_day:
        return DEFAULT_USUAL_THB
    return max(10, int(round(statistics.median(per_day.values()) / 10.0)) * 10)


def cash_recorded_on(session: Session, day: date, worker_id: str = DEMO_WORKER_ID) -> list[db.IncomeLine]:
    return [line for line in _cash_lines(session, worker_id) if line.earned_on == day.isoformat()]


def total_on(session: Session, day: date, worker_id: str = DEMO_WORKER_ID, label: Optional[str] = None) -> int:
    query = session.query(db.IncomeLine).filter(
        db.IncomeLine.worker_id == worker_id,
        db.IncomeLine.earned_on == day.isoformat(),
        db.IncomeLine.counted.is_(True),
    )
    if label:
        query = query.filter(db.IncomeLine.label == label)
    return sum(line.amount_thb for line in query.all())


def checkin(
    session: Session,
    level: str,
    day: Optional[date] = None,
    worker_id: str = DEMO_WORKER_ID,
) -> dict:
    """One tap becomes a confirmed estimate of the day's cash sales.

    Returns `{"line", "amount_thb", "usual_thb", "outcome"}` where outcome is
    `recorded`, `updated`, or `kept_typed` (the owner already typed a figure for
    that day, so no estimate is added on top of it).
    """
    if level not in CHECKIN_LEVELS:
        raise ValueError("level must be one of: good, okay, slow, same")
    day = day or clock.today_bkk(session)
    usual = usual_daily(session, worker_id, today=day)
    amount = max(10, int(round(usual * CHECKIN_LEVELS[level] / 10.0)) * 10)

    existing = cash_recorded_on(session, day, worker_id)
    typed = [line for line in existing if line.source_type == "self_declared"]
    if typed:
        return {
            "line": typed[0],
            "amount_thb": sum(line.amount_thb for line in typed),
            "usual_thb": usual,
            "outcome": "kept_typed",
        }

    earlier = [line for line in existing if line.source_type == "checkin"]
    if earlier:
        line = earlier[0]
        line.amount_thb = amount
        line.raw_text = f"check-in: {level}"
        session.flush()
        matching.run_verification(session, worker_id)
        outcome = "updated"
    else:
        line = pipeline.add_income_line(
            session,
            label=CASH_LABEL,
            amount_thb=amount,
            earned_on=day.isoformat(),
            source_type="checkin",
            source_name=CHECKIN_SOURCE,
            raw_text=f"check-in: {level}",
            worker_id=worker_id,
        )
        outcome = "recorded"
    messages.log(
        session,
        "checkin_recorded",
        f"บันทึกยอดขายเงินสดโดยประมาณ {money(amount)} จากการยืนยันของคุณ",
        f"Recorded estimated cash sales of {money(amount)} from your one-tap check-in",
        worker_id,
        line_id=line.id,
        level=level,
    )
    return {"line": line, "amount_thb": amount, "usual_thb": usual, "outcome": outcome}


def checkin_quick_replies(usual: int) -> list[dict]:
    return [
        messages.quick(f"เหมือนเดิม ({money(usual)})", f"Same as usual ({money(usual)})", "checkin_same"),
        messages.quick("ขายดี", "Good", "checkin_good"),
        messages.quick("พอได้", "Okay", "checkin_okay"),
        messages.quick("เงียบ", "Slow", "checkin_slow"),
    ]


def evening_prompt(session: Session, worker_id: str = DEMO_WORKER_ID) -> db.ChatMessage:
    """Ask how the day went, mentioning what was already recorded automatically."""
    today = clock.today_bkk(session)
    usual = usual_daily(session, worker_id, today=today)
    auto = total_on(session, today, worker_id, label=PROMPTPAY_LABEL)
    if auto:
        th = (
            f"วันนี้บันทึกเงินเข้าพร้อมเพย์ให้แล้ว {money(auto)} โดยอัตโนมัติ "
            f"ยอดขายเงินสดวันนี้เป็นอย่างไรบ้าง ปกติประมาณ {money(usual)}"
        )
        en = (
            f"I recorded {money(auto)} of PromptPay payments today automatically. "
            f"How were cash sales? Your usual day is about {money(usual)}."
        )
    else:
        th = f"ยอดขายเงินสดวันนี้เป็นอย่างไรบ้าง ปกติประมาณ {money(usual)} แตะคำตอบเดียวก็พอ"
        en = f"How were cash sales today? Your usual day is about {money(usual)}. One tap is enough."
    return messages.text(session, th, en, checkin_quick_replies(usual), worker_id)
