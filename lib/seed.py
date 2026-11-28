"""Load demo data: everything comes from `mock_data.json`.

That one file, at the top of the project, holds the demo owner, the demo clock,
the sample evidence, the daily income, today's payments and the expenses. This
module only reads it and records what it says, through the same code paths the
app uses for real input. Change the file, load again, and the app shows it.

All of it is synthetic: invented names, amounts and account numbers.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy.orm import Session

from lib import capture, clock, config, db, matching, messages, mockdata, pipeline
from lib.types import DEMO_WORKER_ID

_SOURCE_NAMES = {
    "promptpay": capture.PROMPTPAY_SOURCE,
    "checkin": capture.CHECKIN_SOURCE,
    "self_declared": "Self-declared",
}


class SeedError(Exception):
    """The mock data could not be loaded. The message is safe to show."""


def _day(value: object, what: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise SeedError(f"mock_data.json: {what} has a date that is not YYYY-MM-DD: {value!r}") from exc


def _amount(row: dict, what: str) -> int:
    amount = row.get("amount_thb")
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
        raise SeedError(f"mock_data.json: {what} needs amount_thb as a whole number of baht, got {amount!r}")
    return amount


def _income_row(session: Session, worker_id: str, row: dict, what: str) -> None:
    day = _day(row.get("date"), what)
    source_type = row.get("source_type")
    if source_type not in _SOURCE_NAMES:
        raise SeedError(f"mock_data.json: {what} has an unknown source_type {source_type!r}")
    try:
        line = pipeline.add_income_line(
            session,
            label=str(row.get("label") or capture.CASH_LABEL),
            amount_thb=_amount(row, what),
            earned_on=day.isoformat(),
            source_type=source_type,
            source_name=_SOURCE_NAMES[source_type],
            raw_text=row.get("note"),
            worker_id=worker_id,
            rerun=False,
        )
    except pipeline.ValidationError as exc:
        raise SeedError(f"mock_data.json: {what}: {exc}") from exc
    line.created_at = f"{day.isoformat()}T12:00:00Z"


def seed_demo(session: Session, worker_id: str = DEMO_WORKER_ID) -> dict:
    """Reset the demo worker and load everything in mock_data.json. Returns counts."""
    try:
        data = mockdata.load()
    except mockdata.MockDataError as exc:
        raise SeedError(str(exc)) from exc

    db.reset_worker(session, worker_id)
    try:
        now = datetime.fromisoformat(str(mockdata.section("demo_clock").get("now")))
    except ValueError as exc:
        raise SeedError("mock_data.json: demo_clock.now must be a time such as 2026-11-03T18:30:00+07:00") from exc
    clock.set_now(session, now)
    now_iso = clock.now_iso(session)

    worker = session.get(db.Worker, worker_id)
    worker.display_name = str(mockdata.section("owner").get("display_name") or worker.display_name)
    worker.consented_at = now_iso  # the demo persona has already agreed
    worker.contact_consent_at = now_iso
    session.flush()

    # The sample evidence goes through the real pipeline. It is read from the
    # mock data even when an AI key is set, so loading is fast, costs nothing and
    # gives the same result every time.
    saved_key, config.LLM_API_KEY = config.LLM_API_KEY, ""
    try:
        counts = pipeline.load_synthetic_set(session, worker_id=worker_id, notify=False)
    finally:
        config.LLM_API_KEY = saved_key

    daily = mockdata.items("daily_income")
    today_rows = mockdata.items("todays_payments")
    for index, row in enumerate(daily):
        _income_row(session, worker_id, row, f"daily_income row {index + 1}")
    for index, row in enumerate(today_rows):
        _income_row(session, worker_id, row, f"todays_payments row {index + 1}")

    expenses = mockdata.items("expenses")
    for index, row in enumerate(expenses):
        what = f"expenses row {index + 1}"
        day = _day(row.get("date"), what)
        session.add(
            db.Expense(
                id=db.new_id("ex"),
                worker_id=worker_id,
                label=str(row.get("label") or "Other expenses")[:80],
                amount_thb=_amount(row, what),
                spent_on=day.isoformat(),
                raw_text=row.get("note"),
                created_at=f"{day.isoformat()}T11:00:00Z",
            )
        )

    session.flush()
    matching.run_verification(session, worker_id)

    messages.status(
        session,
        "โหลดข้อมูลตัวอย่างจากไฟล์ mock_data.json แล้ว (ข้อมูลสมมติ): รายได้และรายจ่ายประมาณ 3 เดือนของร้านหมูปิ้ง",
        "Demo data loaded from mock_data.json (synthetic): about three months of income and expenses for a grilled-pork stall.",
        "done",
        worker_id,
    )
    from lib import chat  # imported here: chat registers pipeline listeners on import

    chat.passport_card(session, worker_id)
    messages.text(
        session,
        "ลองได้เลย: แตะ “รับเงิน” ด้านล่าง หรือพิมพ์ “ขายได้ 1,200” หรือ “จ่ายค่าของ 300”",
        "Try it: tap “Take payment” below, or type “sold 1,200” or “spent 300 on ingredients”.",
        chat.main_quick_replies(),
        worker_id,
    )
    messages.log(session, "demo_seeded", "โหลดข้อมูลตัวอย่างจาก mock_data.json (จำลอง)", "Loaded the demo data from mock_data.json (simulated)", worker_id)

    from lib import nudges  # work out what needs the owner now; sending still follows the guardrails

    nudges.sync(session, worker_id)

    return {
        "ok": True,
        "source": config.MOCK_DATA.name,
        "lines": session.query(db.IncomeLine).filter_by(worker_id=worker_id).count(),
        "evidence": session.query(db.Evidence).filter_by(worker_id=worker_id).count(),
        "daily_lines": len(daily) + len(today_rows),
        "expenses": len(expenses),
        "synthetic_set": counts,
        "sections": [name for name in data if isinstance(data[name], dict) and data[name].get("used_by_app")],
        "demo_now": clock.now_bkk(session).isoformat(timespec="minutes"),
    }
