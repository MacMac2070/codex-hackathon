"""Demo data: a synthetic vendor with about three months of income.

Somchai K. runs a grilled-pork stall in Bangkok. He sells for cash and by
PromptPay QR, and takes orders through delivery and ride-hailing apps. Every
name, amount and account number here is invented.

What the seed produces (1 August to 3 November 2026, on the demo clock):
- the ten synthetic evidence files, run through the real pipeline;
- one PromptPay line a day (recorded automatically, payment-verified);
- one cash line most days (a one-tap estimate or a typed figure), with a few
  days the owner forgot, and a slow last week of October;
- two PromptPay payments "today", and no cash figure yet for today or yesterday,
  so the evening check-in and the missing-day nudge have something to do.
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from lib import capture, clock, config, db, matching, messages, pipeline
from lib.messages import B
from lib.types import DEMO_WORKER_ID

FIRST_DAY = date(2026, 8, 1)
DEMO_NOW = datetime(2026, 11, 3, 18, 30, tzinfo=clock.BANGKOK)  # a Tuesday evening
FORGOTTEN_CASH_DAYS = {date(2026, 8, 17), date(2026, 9, 8), date(2026, 9, 21), date(2026, 10, 13), date(2026, 11, 2)}
SLOW_WEEK = (date(2026, 10, 24), date(2026, 10, 30))  # a rainy week late in the month


def _round(value: float, step: int) -> int:
    return max(step, int(round(value / step)) * step)


def _add(session: Session, worker_id: str, day: date, **fields) -> db.IncomeLine:
    line = pipeline.add_income_line(session, earned_on=day.isoformat(), worker_id=worker_id, rerun=False, **fields)
    line.created_at = f"{day.isoformat()}T12:00:00Z"
    return line


def _spend(session: Session, worker_id: str, day: date, label: str, amount: int, text: str) -> None:
    session.add(
        db.Expense(
            id=db.new_id("ex"),
            worker_id=worker_id,
            label=label,
            amount_thb=amount,
            spent_on=day.isoformat(),
            raw_text=f"{text} {amount:,}",
            created_at=f"{day.isoformat()}T11:00:00Z",
        )
    )


def seed_demo(session: Session, worker_id: str = DEMO_WORKER_ID) -> dict:
    """Reset the demo worker and load the full demo data set. Returns counts."""
    db.reset_worker(session, worker_id)
    clock.set_now(session, DEMO_NOW)
    now_iso = clock.now_iso(session)
    today = clock.today_bkk(session)

    worker = session.get(db.Worker, worker_id)
    worker.consented_at = now_iso  # the demo persona has already agreed
    worker.contact_consent_at = now_iso
    session.flush()

    # The demo set is always read from its sample outputs, even when an AI key is
    # set, so loading it is fast, costs nothing and gives the same result every time.
    saved_key, config.LLM_API_KEY = config.LLM_API_KEY, ""
    try:
        counts = pipeline.load_synthetic_set(session, worker_id=worker_id, notify=False)
    finally:
        config.LLM_API_KEY = saved_key

    rng = random.Random(2026)
    day = FIRST_DAY
    daily_lines = 0
    while day < today:
        factor = 1.25 if day.weekday() >= 5 else 1.0
        if SLOW_WEEK[0] <= day <= SLOW_WEEK[1]:
            factor *= 0.5
        payments = rng.randint(3, 8)
        _add(
            session, worker_id, day,
            label=capture.PROMPTPAY_LABEL,
            amount_thb=_round(rng.uniform(300, 460) * factor, 5),
            source_type="promptpay",
            source_name=capture.PROMPTPAY_SOURCE,
            raw_text=f"{payments} PromptPay payments (simulated)",
        )
        daily_lines += 1
        # Money out, as the owner would report it: ingredients most days, fuel
        # once a week and the stall rent on the first of the month.
        _spend(session, worker_id, day, "Ingredients", _round(rng.uniform(380, 520) * factor, 10), "จ่ายค่าของ")
        if day.weekday() == 2:
            _spend(session, worker_id, day, "Fuel", _round(rng.uniform(280, 360), 10), "เติมน้ำมัน")
        if day.day == 1:
            _spend(session, worker_id, day, "Stall rent", 3000, "จ่ายค่าเช่าที่")
        if day not in FORGOTTEN_CASH_DAYS:
            cash = _round(rng.uniform(430, 610) * factor, 10)
            if rng.random() < 0.6:
                _add(
                    session, worker_id, day,
                    label=capture.CASH_LABEL, amount_thb=cash,
                    source_type="checkin", source_name=capture.CHECKIN_SOURCE,
                    raw_text="check-in: same",
                )
            else:
                _add(
                    session, worker_id, day,
                    label=capture.CASH_LABEL, amount_thb=cash,
                    source_type="self_declared", source_name="Self-declared",
                    raw_text=f"ขายได้ {cash:,}",
                )
            daily_lines += 1
        day += timedelta(days=1)

    for amount, at in ((120, "11:42"), (85, "13:05")):
        _add(
            session, worker_id, today,
            label=capture.PROMPTPAY_LABEL, amount_thb=amount,
            source_type="promptpay", source_name=capture.PROMPTPAY_SOURCE,
            raw_text=f"PromptPay payment at {at} (simulated)",
        )
        daily_lines += 1

    session.flush()
    matching.run_verification(session, worker_id)

    messages.status(
        session,
        "โหลดข้อมูลตัวอย่างแล้ว (ข้อมูลสมมติ): รายได้ประมาณ 3 เดือนของคุณสมชาย ร้านหมูปิ้ง",
        "Demo data loaded (synthetic): about three months of income for Somchai K., a grilled-pork stall.",
        "done",
        worker_id,
    )
    from lib import chat  # imported here: chat registers pipeline listeners on import

    chat.passport_card(session, worker_id)
    messages.text(
        session,
        "ลองได้เลย: เปิด “Demo controls” แล้วกด “จำลองเงินเข้าพร้อมเพย์” หรือพิมพ์ “ขายได้ 1,200”",
        "Try it: open “Demo controls” and tap “Simulate a PromptPay payment”, or type “sold 1,200”.",
        chat.main_quick_replies(),
        worker_id,
    )
    messages.log(session, "demo_seeded", "โหลดข้อมูลตัวอย่าง (จำลอง)", "Loaded the demo data (simulated)", worker_id)

    from lib import nudges  # work out what needs the owner now; sending still follows the guardrails

    nudges.sync(session, worker_id)

    return {
        "ok": True,
        "lines": session.query(db.IncomeLine).filter_by(worker_id=worker_id).count(),
        "evidence": session.query(db.Evidence).filter_by(worker_id=worker_id).count(),
        "daily_lines": daily_lines,
        "expenses": session.query(db.Expense).filter_by(worker_id=worker_id).count(),
        "synthetic_set": counts,
        "demo_now": clock.now_bkk(session).isoformat(timespec="minutes"),
    }
