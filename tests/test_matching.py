"""Flags and bank-credit matching (the pure core, plus one database round trip)."""
from __future__ import annotations

from lib import clock, db, matching
from lib.matching import CreditInput, LineInput, match_reason, verify

PLATFORM = "platform_screenshot"


def platform_line(line_id, source, amount, period_end, **extra) -> LineInput:
    defaults = dict(
        id=line_id,
        source_type=PLATFORM,
        source_name=source,
        amount_thb=amount,
        earned_on=period_end,
        period_start=period_end[:8] + "01",
        period_end=period_end,
        created_at="2026-11-28T10:00:00Z",
    )
    defaults.update(extra)
    return LineInput(**defaults)


# The bank credits of the synthetic set.
CREDITS = [
    CreditInput("c_ride_aug", "2026-09-02", 9400),
    CreditInput("c_deliv_aug", "2026-09-03", 6900),
    CreditInput("c_family", "2026-09-10", 1200),  # unrelated
    CreditInput("c_ride_sep", "2026-10-02", 9800),
    CreditInput("c_decoy", "2026-10-03", 7900),  # outside 5% of 7,200
    CreditInput("c_deliv_oct", "2026-11-01", 7480),  # within 5% of 7,500
    CreditInput("c_ride_oct", "2026-11-02", 10200),
]

LINES = [
    platform_line("ride_aug", "Ride-hailing app", 9400, "2026-08-31"),
    platform_line("deliv_aug", "Delivery app", 6900, "2026-08-31"),
    platform_line("ride_sep", "Ride-hailing app", 9800, "2026-09-30"),
    platform_line("deliv_sep", "Delivery app", 7200, "2026-09-30"),
    platform_line("ride_oct", "Ride-hailing app", 10200, "2026-10-31"),
    platform_line("deliv_oct", "Delivery app", 7500, "2026-10-31"),
]


def test_exact_match_is_bank_verified():
    result = verify(LINES, CREDITS)["ride_aug"]
    assert result.tier == "bank_verified"
    assert result.counted is True
    assert result.flags == ()
    assert result.matched_credit_id == "c_ride_aug"
    assert result.match_reason == "same amount, 2 days after period end"


def test_7500_matches_7480_within_five_percent():
    result = verify(LINES, CREDITS)["deliv_oct"]
    assert result.tier == "bank_verified"
    assert result.matched_credit_id == "c_deliv_oct"
    assert result.match_reason == "within 5% (20 baht lower), 1 day after period end"


def test_7200_does_not_match_the_7900_decoy():
    result = verify(LINES, CREDITS)["deliv_sep"]
    assert result.tier == "platform_reported"
    assert result.counted is True
    assert result.matched_credit_id is None
    assert result.match_reason is None


def test_unrelated_and_decoy_credits_match_nothing():
    matched = {r.matched_credit_id for r in verify(LINES, CREDITS).values()} - {None}
    assert "c_family" not in matched
    assert "c_decoy" not in matched
    assert matched == {"c_ride_aug", "c_deliv_aug", "c_ride_sep", "c_deliv_oct", "c_ride_oct"}


def test_a_credit_is_not_used_twice():
    lines = [
        platform_line("a", "Ride-hailing app", 5000, "2026-09-30"),
        platform_line("b", "Delivery app", 5000, "2026-09-30"),
    ]
    results = verify(lines, [CreditInput("only", "2026-10-01", 5000)])
    tiers = sorted(r.tier for r in results.values())
    assert tiers == ["bank_verified", "platform_reported"]
    assert [r.matched_credit_id for r in results.values()].count("only") == 1


def test_later_duplicate_is_flagged_and_the_first_is_not():
    first = platform_line("first", "Ride-hailing app", 9800, "2026-09-30", created_at="2026-11-01T08:00:00Z")
    copy = platform_line("copy", "Ride-hailing app", 9800, "2026-09-30", created_at="2026-11-02T08:00:00Z")
    results = verify([copy, first], CREDITS)  # input order must not matter
    assert results["first"].tier == "bank_verified"
    assert results["first"].flags == ()
    assert results["copy"].tier == "flagged"
    assert results["copy"].flags == ("duplicate",)
    assert results["copy"].counted is False
    assert results["copy"].matched_credit_id is None


def test_same_time_duplicates_fall_back_to_id_order():
    a = platform_line("ln_a", "Delivery app", 7200, "2026-09-30")
    b = platform_line("ln_b", "Delivery app", 7200, "2026-09-30")
    results = verify([b, a], [])
    assert results["ln_a"].flags == ()
    assert results["ln_b"].flags == ("duplicate",)


def test_different_source_period_or_amount_is_not_a_duplicate():
    lines = [
        platform_line("a", "Delivery app", 7200, "2026-09-30"),
        platform_line("b", "Courier app", 7200, "2026-09-30"),
        platform_line("c", "Delivery app", 7200, "2026-10-31"),
        platform_line("d", "Delivery app", 7300, "2026-09-30"),
    ]
    assert all(r.flags == () for r in verify(lines, []).values())


def test_total_mismatch_flags_when_items_do_not_add_up():
    doctored = platform_line(
        "courier",
        "Courier app",
        6500,
        "2026-09-30",
        stated_total_thb=6500,
        items=(("2026-09-07", 2150), ("2026-09-14", 1800), ("2026-09-21", 1650)),
    )
    result = verify([doctored], [CreditInput("c", "2026-10-01", 6500)])["courier"]
    assert result.tier == "flagged"
    assert result.counted is False
    assert result.flags == ("total_mismatch",)
    assert result.matched_credit_id is None  # a flagged line is never matched


def test_no_total_mismatch_when_items_add_up_or_are_missing():
    adds_up = platform_line(
        "ok", "Ride-hailing app", 9800, "2026-09-30", stated_total_thb=9800,
        items=(("2026-09-07", 4900), ("2026-09-30", 4900)),
    )
    no_items = platform_line("none", "Delivery app", 7200, "2026-09-30", stated_total_thb=7200, items=())
    no_total = platform_line(
        "sum", "Courier app", 500, "2026-09-30", stated_total_thb=None, items=(("2026-09-07", 500),)
    )
    results = verify([adds_up, no_items, no_total], [])
    assert all(r.flags == () for r in results.values())


def test_date_mismatch_for_an_item_outside_the_period():
    line = platform_line(
        "x", "Delivery app", 3000, "2026-09-30", stated_total_thb=3000,
        items=(("2026-09-07", 1500), ("2026-10-02", 1500)),
    )
    result = verify([line], [])["x"]
    assert result.tier == "flagged"
    assert result.flags == ("date_mismatch",)


def test_date_mismatch_when_earned_on_is_outside_the_period():
    line = platform_line("x", "Delivery app", 3000, "2026-09-30", earned_on="2026-10-05")
    assert verify([line], [])["x"].flags == ("date_mismatch",)


def test_dates_on_the_period_edges_are_fine():
    line = platform_line(
        "x", "Delivery app", 3000, "2026-09-30", stated_total_thb=3000,
        items=(("2026-09-01", 1500), ("2026-09-30", 1500)),
    )
    assert verify([line], [])["x"].flags == ()


def test_possible_edit_from_score_or_tamper_flag():
    by_score = platform_line("s", "A app", 1000, "2026-09-30", tamper_score=0.6)
    below = platform_line("b", "B app", 1000, "2026-09-30", tamper_score=0.59)
    by_flag = platform_line("f", "C app", 1000, "2026-09-30", tamper_score=0.1, tamper_flags=("possible_edit",))
    results = verify([by_score, below, by_flag], [])
    assert results["s"].flags == ("possible_edit",)
    assert results["s"].tier == "flagged"
    assert results["b"].flags == ()
    assert results["f"].flags == ("possible_edit",)


def test_flags_are_listed_in_contract_order():
    first = platform_line("first", "Courier app", 6500, "2026-09-30", created_at="2026-11-01T00:00:00Z")
    everything = platform_line(
        "all", "Courier app", 6500, "2026-09-30",
        created_at="2026-11-02T00:00:00Z",
        tamper_score=0.9,
        stated_total_thb=6500,
        items=(("2026-09-07", 2150), ("2026-11-14", 1800)),
    )
    result = verify([first, everything], [])["all"]
    assert result.flags == ("possible_edit", "duplicate", "date_mismatch", "total_mismatch")


def test_non_platform_lines_get_their_tier_directly():
    lines = [
        LineInput(id="sd", source_type="self_declared", source_name="Self-declared", amount_thb=3000, earned_on="2026-09-30"),
        LineInput(id="pp", source_type="promptpay", source_name="PromptPay", amount_thb=450, earned_on="2026-11-27"),
        LineInput(id="ci", source_type="checkin", source_name="Check-in", amount_thb=800, earned_on="2026-11-27"),
    ]
    # Credits with the same amounts must be ignored: these lines are never matched.
    credits = [CreditInput("c1", "2026-09-30", 3000), CreditInput("c2", "2026-11-27", 450)]
    results = verify(lines, credits)
    assert results["sd"].tier == "self_declared"
    assert results["pp"].tier == "payment_verified"
    assert results["ci"].tier == "confirmed_estimate"
    assert all(r.counted and r.matched_credit_id is None and r.flags == () for r in results.values())


def test_match_window_is_period_end_to_three_days_after():
    def tier_for(credit_date):
        line = platform_line("x", "Delivery app", 5000, "2026-09-30")
        return verify([line], [CreditInput("c", credit_date, 5000)])["x"].tier

    assert tier_for("2026-09-29") == "platform_reported"  # before the period end
    assert tier_for("2026-09-30") == "bank_verified"
    assert tier_for("2026-10-03") == "bank_verified"
    assert tier_for("2026-10-04") == "platform_reported"  # four days after


def test_tolerance_is_five_percent_of_the_line_amount():
    def tier_for(credit_amount):
        line = platform_line("x", "Delivery app", 10000, "2026-09-30")
        return verify([line], [CreditInput("c", "2026-10-01", credit_amount)])["x"].tier

    assert tier_for(9500) == "bank_verified"
    assert tier_for(10500) == "bank_verified"
    assert tier_for(9499) == "platform_reported"
    assert tier_for(10501) == "platform_reported"


def test_best_candidate_is_smallest_difference_then_earliest_date():
    line = platform_line("x", "Delivery app", 10000, "2026-09-30")
    credits = [
        CreditInput("far", "2026-09-30", 9700),
        CreditInput("near_late", "2026-10-03", 9990),
        CreditInput("near_early", "2026-10-01", 10010),
    ]
    assert verify([line], credits)["x"].matched_credit_id == "near_early"


def test_lines_are_matched_in_order_of_earned_on_then_amount():
    # The smaller line goes first and takes the credit nearest to it.
    small = platform_line("small", "A app", 10000, "2026-09-30")
    large = platform_line("large", "B app", 10200, "2026-09-30")
    results = verify([large, small], [CreditInput("c", "2026-10-01", 10100)])
    assert results["small"].matched_credit_id == "c"
    assert results["large"].tier == "platform_reported"


def test_reason_strings():
    assert match_reason(9400, 9400, 0) == "same amount, on period end"
    assert match_reason(9400, 9400, 1) == "same amount, 1 day after period end"
    assert match_reason(9400, 9400, 3) == "same amount, 3 days after period end"
    assert match_reason(7500, 7480, 1) == "within 5% (20 baht lower), 1 day after period end"
    assert match_reason(7500, 7600, 0) == "within 5% (100 baht higher), on period end"
    assert match_reason(100000, 98500, 2) == "within 5% (1,500 baht lower), 2 days after period end"


def test_credit_with_unreadable_date_is_ignored():
    line = platform_line("x", "Delivery app", 5000, "2026-09-30")
    result = verify([line], [CreditInput("bad", "not a date", 5000)])["x"]
    assert result.tier == "platform_reported"


# --- Database round trip ------------------------------------------------------


def _add_line(session, **fields) -> db.IncomeLine:
    defaults = dict(
        id=db.new_id("ln"),
        worker_id="demo-worker-1",
        tier="platform_reported",
        counted=True,
        flags=[],
        source_type=PLATFORM,
        created_at=clock.now_iso(session),
    )
    defaults.update(fields)
    line = db.IncomeLine(**defaults)
    session.add(line)
    session.flush()
    return line


def test_run_verification_rebuilds_everything_and_can_run_repeatedly(session):
    statement = db.Evidence(
        id="ev_bank", worker_id="demo-worker-1", source_type="bank_statement",
        filename="bank.pdf", status="done", uploaded_at=clock.now_iso(session),
    )
    session.add(statement)
    session.flush()
    session.add(db.Credit(id="cr_1", evidence_id="ev_bank", date="2026-10-02", amount_thb=9800, account_name="Bank acct ****1234"))
    line = _add_line(
        session, label="Ride-hailing app payouts", amount_thb=9800, earned_on="2026-09-30",
        source_name="Ride-hailing app", period_start="2026-09-01", period_end="2026-09-30",
    )
    typed = _add_line(
        session, label="Tutoring", amount_thb=3000, earned_on="2026-09-30",
        source_type="self_declared", source_name="Self-declared", tier="flagged", counted=False,
    )

    for _ in range(3):
        matching.run_verification(session)
        assert line.tier == "bank_verified"
        assert line.matched_credit_id == "cr_1"
        assert line.match_reason == "same amount, 2 days after period end"
        assert typed.tier == "self_declared"  # the wrong starting tier was rebuilt
        assert typed.counted is True

    # Changing the facts changes the result: nothing is left over from before.
    line.amount_thb = 5000
    matching.run_verification(session)
    assert line.tier == "platform_reported"
    assert line.matched_credit_id is None
    assert line.match_reason is None


# --- Regressions from the cross-model review ----------------------------------


def _platform(id, amount, *, period_end="2026-09-30", source="Courier app", created="2026-11-01T00:00:00Z", **extra):
    from lib.matching import LineInput

    return LineInput(
        id=id, source_type="platform_screenshot", source_name=source, amount_thb=amount,
        earned_on=period_end, period_start=period_end[:8] + "01", period_end=period_end,
        created_at=created, **extra,
    )


def test_a_flagged_file_does_not_block_its_clean_replacement():
    from lib.matching import verify

    doctored = _platform("a", 6500, created="2026-11-01T00:00:00Z", tamper_score=0.8)
    original = _platform("b", 6500, created="2026-11-02T00:00:00Z")
    again = _platform("c", 6500, created="2026-11-03T00:00:00Z")
    results = verify([doctored, original, again], [])
    assert results["a"].flags == ("possible_edit",) and results["a"].counted is False
    assert results["b"].flags == () and results["b"].counted is True  # the clean original counts
    assert results["c"].flags == ("duplicate",)  # a second clean copy is still a duplicate


def test_an_exact_deposit_is_not_taken_by_a_near_match():
    from lib.matching import CreditInput, verify

    smaller = _platform("small", 10000, source="Delivery app")
    larger = _platform("large", 10200, source="Ride-hailing app")
    results = verify([smaller, larger], [CreditInput(id="c1", date="2026-10-02", amount_thb=10200)])
    assert results["large"].tier == "bank_verified" and results["large"].matched_credit_id == "c1"
    assert results["small"].tier == "platform_reported"


def test_an_edited_amount_must_still_match_the_document():
    from lib.matching import verify

    items = (("2026-09-07", 3000), ("2026-09-14", 4200))
    untouched = _platform("u", 7200, stated_total_thb=7200, items=items)
    inflated = _platform("i", 9000000, source="Delivery app", stated_total_thb=7200, items=items, edited=True)
    misread = _platform("m", 7200, source="Ride-hailing app", stated_total_thb=7900, items=items, edited=True)
    results = verify([untouched, inflated, misread], [])
    assert results["u"].flags == ()
    assert results["i"].flags == ("total_mismatch",) and results["i"].counted is False
    assert results["m"].flags == ()  # corrected to what the items add up to


def test_the_same_statement_uploaded_twice_cannot_verify_two_payouts(session):
    from lib import db, matching
    from lib.types import DEMO_WORKER_ID

    def statement(eid, uploaded, *, score=0.0):
        session.add(db.Evidence(id=eid, worker_id=DEMO_WORKER_ID, source_type="bank_statement", filename=eid,
                                status="done", uploaded_at=uploaded, tamper_score=score, tamper_flags=[], tamper_notes=[]))
        session.flush()
        session.add(db.Credit(id="cr_" + eid, evidence_id=eid, date="2026-10-02", amount_thb=9400, account_name="Bank acct ****1234"))

    def payout(source):
        ev = db.Evidence(id=db.new_id("ev"), worker_id=DEMO_WORKER_ID, source_type="platform_screenshot", filename=source,
                         status="done", uploaded_at="2026-11-01T00:00:00Z", tamper_flags=[], tamper_notes=[])
        session.add(ev)
        session.flush()
        row = db.IncomeLine(id=db.new_id("ln"), worker_id=DEMO_WORKER_ID, evidence_id=ev.id, label=f"{source} payouts",
                            amount_thb=9400, earned_on="2026-09-30", tier="platform_reported", counted=True, flags=[],
                            source_type="platform_screenshot", source_name=source, period_start="2026-09-01",
                            period_end="2026-09-30", created_at="2026-11-01T00:00:00Z")
        session.add(row)
        return row

    ride, delivery = payout("Ride-hailing app"), payout("Delivery app")
    statement("st_pdf", "2026-11-01T00:00:00Z")
    statement("st_csv", "2026-11-02T00:00:00Z")  # the same statement again, as a CSV
    session.flush()
    matching.run_verification(session)
    tiers = sorted([ride.tier, delivery.tier])
    assert tiers == ["bank_verified", "platform_reported"]  # one deposit verifies one payout

    # A statement with a possible-edit signal verifies nothing.
    for evidence in session.query(db.Evidence).filter_by(source_type="bank_statement"):
        evidence.tamper_score = 0.9
    session.flush()
    matching.run_verification(session)
    assert {ride.tier, delivery.tier} == {"platform_reported"}
