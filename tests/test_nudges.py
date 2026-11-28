"""Nudge engine: what fires, and the guardrails on sending."""
from datetime import datetime, timedelta

import pytest

from lib import clock, db, nudges, pipeline, share
from lib.types import DEMO_WORKER_ID

BKK = clock.BANGKOK
MORNING = datetime(2026, 11, 3, 10, 0, tzinfo=BKK)  # a Tuesday
NIGHT = datetime(2026, 11, 3, 22, 30, tzinfo=BKK)
SUNDAY = datetime(2026, 11, 8, 10, 0, tzinfo=BKK)

ALLOWING = {"contact_consent": True, "paused_until": None, "nudge_level": "normal"}


def line(id, tier, amount, earned_on="2026-09-30", label="Delivery app payouts", **extra):
    return {"id": id, "label": label, "amount_thb": amount, "earned_on": earned_on, "tier": tier,
            "counted": tier != "flagged", "period_end": earned_on, "flags": [], "is_cash": False, **extra}


def types(specs):
    return sorted(spec.type for spec in specs)


# --- evaluate_nudges (pure) --------------------------------------------------


def test_missing_evidence_fires_only_for_the_unmatched_line():
    state = {"lines": [line("a", "platform_reported", 7200), line("b", "bank_verified", 9800)]}
    specs = nudges.evaluate_nudges(state, MORNING)
    assert [(s.type, s.item_ref) for s in specs] == [("missing_evidence", "a")]
    assert specs[0].data["amount_thb"] == 7200
    assert specs[0].data["statement_covered"] is False
    assert [b["action"] for b in specs[0].buttons] == ["send_statement", "later"]


def test_missing_evidence_knows_when_a_statement_already_covers_the_days():
    state = {
        "lines": [line("a", "platform_reported", 7200)],
        "statements": [{"period_start": "2026-10-01", "period_end": "2026-10-31"}],
    }
    assert nudges.evaluate_nudges(state, MORNING)[0].data["statement_covered"] is True


def test_flagged_line_fires_for_a_flagged_line():
    state = {"lines": [line("c", "flagged", 6500, flags=["possible_edit", "total_mismatch"])]}
    (spec,) = nudges.evaluate_nudges(state, MORNING)
    assert (spec.type, spec.item_ref) == ("flagged_line", "c")
    assert spec.data["flags"] == ["possible_edit", "total_mismatch"]


def test_link_viewed_and_link_expiring():
    soon = clock.iso(MORNING + timedelta(days=2))
    later = clock.iso(MORNING + timedelta(days=20))
    state = {
        "grants": [
            {"id": "g1", "recipient_name": "Lender A", "expires_at": soon, "revoked_at": None},
            {"id": "g2", "recipient_name": "Lender B", "expires_at": later, "revoked_at": None},
            {"id": "g3", "recipient_name": "Lender C", "expires_at": soon, "revoked_at": clock.iso(MORNING)},
        ],
        "views": [{"id": "v1", "grant_id": "g2", "recipient_name": "Lender B", "viewed_at": clock.iso(MORNING)}],
    }
    specs = {s.type: s for s in nudges.evaluate_nudges(state, MORNING)}
    assert set(specs) == {"link_viewed", "link_expiring"}
    assert specs["link_expiring"].item_ref == "g1:2026-11-05" and specs["link_expiring"].data["days_left"] == 2
    assert specs["link_viewed"].data == {"recipient_name": "Lender B", "viewed_at_bkk": "10:00", "grant_id": "g2"}


def test_income_change_needs_a_real_drop():
    months = [{"month": "2026-08", "counted_thb": 20000}, {"month": "2026-09", "counted_thb": 20000}]
    steady = {"months": months + [{"month": "2026-10", "counted_thb": 16000}]}
    assert nudges.evaluate_nudges(steady, MORNING) == []
    dropped = {"months": months + [{"month": "2026-10", "counted_thb": 12000}, {"month": "2026-11", "counted_thb": 100, "in_progress": True}]}
    (spec,) = nudges.evaluate_nudges(dropped, MORNING)
    assert spec.type == "income_change" and spec.item_ref == "2026-10"
    assert spec.data == {"latest_month": "2026-10", "latest_thb": 12000, "average_thb": 20000, "percent_below": 40}


def test_weekly_brief_only_on_sunday():
    state = {"lines": [line("p", "payment_verified", 300, earned_on="2026-11-07", label="PromptPay sales")]}
    assert "weekly_brief" not in types(nudges.evaluate_nudges(state, MORNING))
    specs = {s.type: s for s in nudges.evaluate_nudges(state, SUNDAY)}
    assert specs["weekly_brief"].item_ref == "week:2026-11-08"
    assert specs["weekly_brief"].data["week_total_thb"] == 300
    assert specs["weekly_brief"].data["verified_share_pct"] == 100


def test_daily_checkin_in_the_evening_unless_cash_is_recorded():
    evening = datetime(2026, 11, 3, 19, 5, tzinfo=BKK)
    assert types(nudges.evaluate_nudges({}, evening)) == ["daily_checkin"]
    assert types(nudges.evaluate_nudges({}, MORNING)) == []
    recorded = {"lines": [line("x", "confirmed_estimate", 500, earned_on="2026-11-03", label="Cash sales", is_cash=True)]}
    assert "daily_checkin" not in types(nudges.evaluate_nudges(recorded, evening))


def test_missing_day_only_for_owners_who_record_cash():
    regular = {"lines": [line("x", "self_declared", 500, earned_on="2026-10-30", label="Cash sales", is_cash=True)]}
    (spec,) = nudges.evaluate_nudges(regular, MORNING)
    assert (spec.type, spec.item_ref, spec.data["date"]) == ("missing_day", "missing:2026-11-02", "2026-11-02")
    assert nudges.evaluate_nudges({}, MORNING) == []
    covered = {"lines": regular["lines"] + [line("y", "self_declared", 400, earned_on="2026-11-02", label="Cash sales", is_cash=True)]}
    assert nudges.evaluate_nudges(covered, MORNING) == []


# --- allowed (pure guardrails) ----------------------------------------------


def test_nothing_before_consent_even_when_forced():
    worker = dict(ALLOWING, contact_consent=False)
    assert nudges.allowed(worker, MORNING, "flagged_line", 0) == (False, "no_consent")
    assert nudges.allowed(worker, MORNING, "weekly_brief", 0, force=True) == (False, "no_consent")


def test_nothing_while_paused():
    worker = dict(ALLOWING, paused_until=clock.iso(MORNING + timedelta(days=1)))
    assert nudges.allowed(worker, MORNING, "flagged_line", 0) == (False, "paused")
    assert nudges.allowed(worker, MORNING, "flagged_line", 0, force=True) == (False, "paused")
    assert nudges.allowed(worker, MORNING + timedelta(days=2), "flagged_line", 0) == (True, "ok")


@pytest.mark.parametrize("hour, quiet", [(7, True), (8, False), (12, False), (20, False), (21, True), (23, True), (0, True)])
def test_quiet_hours(hour, quiet):
    moment = datetime(2026, 11, 3, hour, 30, tzinfo=BKK)
    assert nudges.allowed(ALLOWING, moment, "flagged_line", 0) == ((False, "quiet_hours") if quiet else (True, "ok"))
    assert nudges.allowed(ALLOWING, moment, "link_viewed", 0)[0] is (not quiet)  # alerts wait for morning too


def test_one_nudge_a_day_but_routines_and_alerts_still_go():
    assert nudges.allowed(ALLOWING, MORNING, "missing_evidence", 1) == (False, "daily_cap")
    assert nudges.allowed(ALLOWING, MORNING, "daily_checkin", 1) == (True, "ok")
    assert nudges.allowed(ALLOWING, MORNING, "link_viewed", 1) == (True, "ok")


def test_owner_who_asked_for_less_gets_only_the_important_ones():
    worker = dict(ALLOWING, nudge_level="less")
    assert nudges.allowed(worker, MORNING, "loan_readiness", 0) == (False, "owner_asked_for_less")
    assert nudges.allowed(worker, MORNING, "flagged_line", 0) == (True, "ok")


# --- End to end on the synthetic set -----------------------------------------


@pytest.fixture()
def loaded(session):
    clock.set_now(session, MORNING)
    pipeline.load_synthetic_set(session)
    return session


def allow(session):
    worker = session.get(db.Worker, DEMO_WORKER_ID)
    worker.consented_at = worker.contact_consent_at = clock.now_iso(session)
    session.flush()


def sent(session):
    return session.query(db.Nudge).filter(db.Nudge.sent_at.isnot(None)).all()


def test_synthetic_set_creates_the_expected_nudges(loaded):
    created = nudges.sync(loaded)
    by_type = {n.type: n for n in created}
    assert by_type["missing_evidence"].data["amount_thb"] == 7200
    assert by_type["missing_evidence"].data["statement_covered"] is True  # the October statement is uploaded
    assert by_type["flagged_line"].data["amount_thb"] == 6500
    assert sum(1 for n in created if n.type == "missing_evidence") == 1  # matched lines do not fire
    for nudge in created:
        assert nudge.text_th and nudge.text_en


def test_a_trigger_never_fires_twice_for_the_same_item(loaded):
    first = nudges.sync(loaded)
    assert first and nudges.sync(loaded) == []
    allow(loaded)
    nudges.deliver_due(loaded)
    nudges.act(loaded, next(n.id for n in first if n.type == "flagged_line"), "dismiss")
    assert nudges.sync(loaded) == []
    assert loaded.query(db.Nudge).filter_by(type="flagged_line").count() == 1


def test_nothing_is_sent_before_consent(loaded):
    assert nudges.tick(loaded) == 0
    assert sent(loaded) == []
    assert loaded.query(db.ChatMessage).count() == 0
    assert nudges.run_job(loaded, "weekly_brief") == {"ok": True, "sent": 0, "reason": "no_consent"}


def test_nothing_is_sent_in_quiet_hours(loaded):
    allow(loaded)
    clock.set_now(loaded, NIGHT)
    assert nudges.tick(loaded) == 0
    assert sent(loaded) == []
    clock.set_now(loaded, datetime(2026, 11, 4, 8, 30, tzinfo=BKK))
    assert nudges.tick(loaded) == 1


def test_one_nudge_a_day_highest_priority_first(loaded):
    allow(loaded)
    assert nudges.tick(loaded) == 1
    (first,) = sent(loaded)
    assert first.type == "flagged_line"
    assert nudges.tick(loaded) == 0  # the cap holds for the rest of the day
    message = loaded.query(db.ChatMessage).filter_by(sender="bot").order_by(db.ChatMessage.id.desc()).first()
    assert [r["action"] for r in message.payload["quick_replies"]] == [f"nudge:{first.id}:send_original", f"nudge:{first.id}:dismiss"]
    clock.advance(loaded, days=1)
    assert nudges.tick(loaded) == 1
    assert {n.type for n in sent(loaded)} == {"flagged_line", "missing_evidence"}


def test_pause_stops_everything(loaded):
    allow(loaded)
    nudges.set_contact(loaded, True, clock.iso(clock.now(loaded) + timedelta(days=3)))
    assert nudges.tick(loaded) == 0
    nudges.set_contact(loaded, False)
    clock.advance(loaded, days=5)
    assert nudges.tick(loaded) == 0


def test_later_snoozes_until_tomorrow(loaded):
    allow(loaded)
    nudges.sync(loaded)
    nudge = loaded.query(db.Nudge).filter_by(type="missing_evidence").one()
    nudges.deliver_due(loaded, force=True, only_types=("missing_evidence",))
    assert nudges.act(loaded, nudge.id, "later") == "pending"
    assert nudges.deliver_due(loaded, force=True, only_types=("missing_evidence",))[0] == 0
    clock.advance(loaded, days=1, hours=1)
    assert nudges.deliver_due(loaded, force=True, only_types=("missing_evidence",))[0] == 1


def test_extending_a_link_happens_only_after_an_explicit_act(loaded):
    allow(loaded)
    grant, _token = share.create_grant(loaded, "Lender A", 2)
    original = grant.expires_at
    nudges.tick(loaded)
    clock.advance(loaded, days=1)
    nudges.tick(loaded)
    nudges.run_job(loaded, "nudges")
    assert loaded.get(db.ShareGrant, grant.id).expires_at == original  # nothing extended by itself
    nudge = loaded.query(db.Nudge).filter_by(type="link_expiring").one()
    with pytest.raises(nudges.NudgeError):
        nudges.act(loaded, nudge.id, "send_statement")  # not one of its buttons
    assert nudges.act(loaded, nudge.id, "extend") == "acted"
    assert loaded.get(db.ShareGrant, grant.id).expires_at > original
    with pytest.raises(nudges.NudgeError):
        nudges.act(loaded, nudge.id, "extend")  # cannot be replayed


def test_owner_hears_when_a_lender_opens_the_passport(loaded):
    allow(loaded)
    grant, token = share.create_grant(loaded, "Krung Lender", 30)
    share.record_view(loaded, share.resolve(loaded, token))
    alert = loaded.query(db.Nudge).filter_by(type="link_viewed").one()
    assert alert.status == "sent"
    assert "Krung Lender" in alert.text_en
    assert loaded.query(db.ActivityLog).filter_by(kind="passport_viewed").count() == 1


def test_demo_jobs_and_unknown_job(loaded):
    allow(loaded)
    assert nudges.run_job(loaded, "evening_checkin")["sent"] == 1
    assert nudges.run_job(loaded, "weekly_brief")["sent"] == 1
    assert nudges.run_job(loaded, "morning_brief")["sent"] == 1
    cards = loaded.query(db.ChatMessage).filter_by(kind="card").all()
    assert [c.payload["title"]["en"] for c in cards][0] == "Weekly summary"
    assert "need" in cards[1].payload["title"]["en"]
    with pytest.raises(ValueError):
        nudges.run_job(loaded, "dance")


def test_list_and_dismiss(loaded):
    items = nudges.list_nudges(loaded)
    assert {item["type"] for item in items} >= {"missing_evidence", "flagged_line"}
    assert set(items[0]) >= {"id", "type", "item_ref", "text", "buttons", "status", "created_at"}
    assert nudges.dismiss(loaded, items[0]["id"]) == "dismissed"
    with pytest.raises(nudges.NudgeError):
        nudges.dismiss(loaded, "ng_missing")


# --- Regressions from code review -------------------------------------------


def test_a_pause_date_without_a_time_zone_does_not_break_the_guardrails(loaded):
    allow(loaded)
    result = nudges.set_contact(loaded, True, "2026-11-05")
    assert result["paused_until"] == "2026-11-04T17:00:00Z"  # midnight in Thailand, stored in UTC
    assert nudges.tick(loaded) == 0  # paused, and no crash
    clock.advance(loaded, days=3)
    assert nudges.tick(loaded) == 1


def test_later_does_not_free_up_the_daily_slot(loaded):
    allow(loaded)
    assert nudges.tick(loaded) == 1
    (first,) = sent(loaded)
    loaded.query(db.Nudge).filter_by(id=first.id).one().buttons = [{"label": "Later", "action": "later"}]
    assert nudges.act(loaded, first.id, "later") == "pending"
    assert nudges.tick(loaded) == 0  # the snoozed nudge still used today's slot


def test_a_nudge_is_dropped_once_its_reason_has_gone(loaded):
    allow(loaded)
    nudges.sync(loaded)
    line_row = loaded.query(db.IncomeLine).filter_by(tier="platform_reported").one()
    pending = loaded.query(db.Nudge).filter_by(type="missing_evidence").one()
    line_row.tier = "bank_verified"  # as if the missing statement had arrived and matched
    loaded.flush()
    nudges.sync(loaded)
    assert loaded.get(db.Nudge, pending.id).status == "dismissed"
    assert nudges.deliver_due(loaded, force=True, only_types=("missing_evidence",))[0] == 0


def test_an_alert_held_back_for_over_a_day_is_not_sent_late(loaded):
    grant, token = share.create_grant(loaded, "Lender A", 30)
    share.record_view(loaded, share.resolve(loaded, token))  # no contact consent yet: held back
    alert = loaded.query(db.Nudge).filter_by(type="link_viewed").one()
    assert alert.status == "pending"
    clock.advance(loaded, days=2)
    allow(loaded)
    nudges.tick(loaded)
    assert loaded.get(db.Nudge, alert.id).status == "dismissed"


def test_the_same_nudge_cannot_be_stored_twice(loaded):
    from sqlalchemy.exc import IntegrityError

    nudges.sync(loaded)
    existing = loaded.query(db.Nudge).first()
    loaded.add(db.Nudge(id="ng_dup", worker_id=existing.worker_id, type=existing.type, item_ref=existing.item_ref, created_at=existing.created_at))
    with pytest.raises(IntegrityError):
        loaded.flush()
    loaded.rollback()


def test_a_monthly_cash_entry_is_not_mistaken_for_a_usual_day(session):
    from lib import capture

    clock.set_now(session, MORNING)
    pipeline.add_self_declared(session, label="Cash sales", amount_thb=18000, month="2026-10")
    assert capture.usual_daily(session) == capture.DEFAULT_USUAL_THB
    assert all(not line["is_cash"] for line in nudges.build_state(session)["lines"])


def test_a_monthly_statement_does_not_inflate_the_weekly_figure():
    lines = [
        line("m", "bank_verified", 10200, earned_on="2026-10-31", label="Ride-hailing app payouts", covers_a_period=True),
        line("d", "payment_verified", 400, earned_on="2026-10-31", label="PromptPay sales"),
        line("c", "confirmed_estimate", 500, earned_on="2026-11-02", label="Cash sales"),
    ]
    week = nudges.week_figures(lines, "2026-11-03")
    assert week["week_total_thb"] == 900
    assert week["statements_thb"] == 10200
    assert week["verified_share_pct"] == 44
    assert [item["label"] for item in week["by_source"]] == ["Cash sales", "PromptPay sales"]


# --- Regressions from the cross-model review ----------------------------------


def test_extending_a_revoked_link_fails_cleanly_and_an_extended_link_is_reminded_again(loaded):
    allow(loaded)
    grant, _token = share.create_grant(loaded, "Lender A", 2)
    nudges.sync(loaded)
    first = loaded.query(db.Nudge).filter_by(type="link_expiring").one()
    assert nudges.act(loaded, first.id, "extend") == "acted"
    clock.advance(loaded, days=30)  # the new expiry is now two days away
    nudges.sync(loaded)
    reminders = loaded.query(db.Nudge).filter_by(type="link_expiring").order_by(db.Nudge.created_at).all()
    assert len(reminders) == 2 and reminders[1].status == "pending"

    share.revoke(loaded, grant.id)
    with pytest.raises(nudges.NudgeError) as error:
        nudges.act(loaded, reminders[1].id, "extend")
    assert error.value.status_code == 410
    assert loaded.get(db.Nudge, reminders[1].id).status == "dismissed"


def test_a_demo_job_is_not_repeated_by_the_scheduler(loaded):
    allow(loaded)
    clock.set_now(loaded, datetime(2026, 11, 3, 19, 30, tzinfo=BKK))  # inside the check-in window
    assert nudges.run_job(loaded, "evening_checkin")["sent"] == 1
    prompts = lambda: sum(  # noqa: E731
        1 for m in loaded.query(db.ChatMessage).filter_by(sender="bot", kind="text")
        if any(r["action"] == "checkin_same" for r in m.payload.get("quick_replies", []))
    )
    assert prompts() == 1
    nudges.tick(loaded)
    assert prompts() == 1  # the scheduler does not ask again


def test_a_waiting_nudge_keeps_its_facts_current(loaded):
    grant, _token = share.create_grant(loaded, "Lender A", 3)
    nudges.sync(loaded)  # no contact consent, so it waits
    waiting = loaded.query(db.Nudge).filter_by(type="link_expiring").one()
    assert waiting.data["days_left"] == 3
    clock.advance(loaded, days=1, hours=12)
    nudges.sync(loaded)
    assert loaded.get(db.Nudge, waiting.id).data["days_left"] == 2


def test_an_alert_does_not_use_up_the_forced_nudge_slot(loaded):
    allow(loaded)
    clock.set_now(loaded, NIGHT)  # quiet hours: the alert is held back
    grant, token = share.create_grant(loaded, "Lender A", 30)
    share.record_view(loaded, share.resolve(loaded, token))
    result = nudges.run_job(loaded, "nudges")
    assert result["sent"] == 2  # the alert AND one nudge
    assert {n.type for n in sent(loaded)} == {"link_viewed", "flagged_line"}
