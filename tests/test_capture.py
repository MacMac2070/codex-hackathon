"""Automatic capture: simulated PromptPay payments and the one-tap check-in."""
from datetime import date, datetime

import pytest

from lib import capture, clock, db, pipeline
from lib.types import DEMO_WORKER_ID

EVENING = datetime(2026, 11, 3, 18, 30, tzinfo=clock.BANGKOK)


@pytest.fixture()
def evening(session):
    clock.set_now(session, EVENING)
    return session


def _cash(session, day: str, amount: int, source_type: str = "self_declared"):
    return pipeline.add_income_line(
        session, label=capture.CASH_LABEL, amount_thb=amount, earned_on=day,
        source_type=source_type, source_name="Self-declared",
    )


def test_payment_is_recorded_with_no_owner_input(evening):
    line = capture.simulate_payment(evening, amount_thb=350, payer="Khun Ploy")
    assert line.tier == "payment_verified"
    assert line.counted is True
    assert line.source_type == "promptpay"
    assert line.earned_on == "2026-11-03"
    assert "simulated" in line.raw_text

    bubble = evening.query(db.ChatMessage).filter_by(kind="payment").one()
    assert bubble.sender == "bot"
    assert bubble.payload["amount_thb"] == 350
    assert bubble.payload["time"] == "18:30"
    assert bubble.payload["line_id"] == line.id
    assert "simulated" in bubble.payload["source"]["en"]
    assert evening.query(db.ActivityLog).filter_by(kind="payment_recorded").count() == 1


def test_usual_day_is_the_median_of_recent_cash_days(evening):
    assert capture.usual_daily(evening) == capture.DEFAULT_USUAL_THB  # no history yet
    for day, amount in (("2026-10-30", 400), ("2026-10-31", 520), ("2026-11-01", 600)):
        _cash(evening, day, amount)
    _cash(evening, "2026-08-01", 5000)  # older than 28 days: ignored
    _cash(evening, "2026-11-03", 9999)  # today is not part of "usual"
    assert capture.usual_daily(evening) == 520


@pytest.mark.parametrize("level, expected", [("same", 500), ("okay", 500), ("good", 650), ("slow", 300)])
def test_checkin_levels(evening, level, expected):
    result = capture.checkin(evening, level)
    assert result["outcome"] == "recorded"
    assert result["amount_thb"] == expected
    line = result["line"]
    assert line.tier == "confirmed_estimate"
    assert line.source_type == "checkin"
    assert line.label == capture.CASH_LABEL
    assert line.earned_on == "2026-11-03"


def test_second_checkin_updates_rather_than_double_counts(evening):
    first = capture.checkin(evening, "good")
    second = capture.checkin(evening, "slow")
    assert second["outcome"] == "updated"
    assert second["line"].id == first["line"].id
    lines = evening.query(db.IncomeLine).filter_by(worker_id=DEMO_WORKER_ID).all()
    assert [line.amount_thb for line in lines] == [300]


def test_checkin_never_stacks_on_a_typed_figure(evening):
    _cash(evening, "2026-11-03", 740)
    result = capture.checkin(evening, "good")
    assert result["outcome"] == "kept_typed"
    assert result["amount_thb"] == 740
    assert evening.query(db.IncomeLine).filter_by(worker_id=DEMO_WORKER_ID).count() == 1


def test_checkin_rejects_unknown_levels(evening):
    with pytest.raises(ValueError):
        capture.checkin(evening, "amazing")


def test_checkin_for_a_past_day(evening):
    result = capture.checkin(evening, "same", day=date(2026, 11, 2))
    assert result["line"].earned_on == "2026-11-02"


def test_evening_prompt_mentions_what_was_recorded_automatically(evening):
    capture.simulate_payment(evening, amount_thb=120, announce=False)
    capture.simulate_payment(evening, amount_thb=85, announce=False)
    message = capture.evening_prompt(evening)
    assert "฿205" in message.payload["text"]["en"]
    assert "฿205" in message.payload["text"]["th"]
    actions = [reply["action"] for reply in message.payload["quick_replies"]]
    assert actions == ["checkin_same", "checkin_good", "checkin_okay", "checkin_slow"]


def test_total_on_counts_only_counted_lines(evening):
    capture.simulate_payment(evening, amount_thb=100, announce=False)
    _cash(evening, "2026-11-03", 400)
    assert capture.total_on(evening, date(2026, 11, 3)) == 500
    assert capture.total_on(evening, date(2026, 11, 3), label=capture.PROMPTPAY_LABEL) == 100
