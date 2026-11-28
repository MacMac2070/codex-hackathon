"""Passport numbers on the synthetic set and the edge cases."""
from __future__ import annotations

from types import SimpleNamespace

from lib.metrics import compute_metrics


def line(label, amount, earned_on, tier):
    return {
        "label": label,
        "amount_thb": amount,
        "earned_on": earned_on,
        "tier": tier,
        "counted": tier != "flagged",
    }


SYNTHETIC = [
    line("Delivery app payouts", 6900, "2026-08-31", "bank_verified"),
    line("Ride-hailing app payouts", 9400, "2026-08-31", "bank_verified"),
    line("Courier app payouts", 6500, "2026-09-30", "flagged"),
    line("Delivery app payouts", 7200, "2026-09-30", "platform_reported"),
    line("Ride-hailing app payouts", 9800, "2026-09-30", "bank_verified"),
    line("Tutoring", 3000, "2026-09-30", "self_declared"),
    line("Delivery app payouts", 7500, "2026-10-31", "bank_verified"),
    line("Ride-hailing app payouts", 10200, "2026-10-31", "bank_verified"),
]


def test_synthetic_numbers():
    result = compute_metrics(SYNTHETIC, "2026-11")
    assert result["summary"] == {
        "avg_monthly_income_thb": 18000,
        "min_month_thb": 16300,
        "max_month_thb": 20000,
        "stable_months": 3,
        "months_covered": 3,
        "verified_share": 0.81,
        "counted_total_thb": 54000,
        "flagged_count": 1,
        "income_streams": 3,
    }
    assert result["months"] == [
        {"month": "2026-08", "counted_thb": 16300, "verified_thb": 16300, "in_progress": False},
        {"month": "2026-09", "counted_thb": 20000, "verified_thb": 9800, "in_progress": False},
        {"month": "2026-10", "counted_thb": 17700, "verified_thb": 17700, "in_progress": False},
    ]


def test_accepts_objects_as_well_as_dicts():
    objects = [SimpleNamespace(**row) for row in SYNTHETIC]
    assert compute_metrics(objects, "2026-11") == compute_metrics(SYNTHETIC, "2026-11")


def test_in_progress_month_is_marked_and_left_out_of_the_averages():
    lines = SYNTHETIC + [
        line("PromptPay sale", 450, "2026-11-27", "payment_verified"),
        line("Evening check-in", 800, "2026-11-27", "confirmed_estimate"),
    ]
    result = compute_metrics(lines, "2026-11")
    summary = result["summary"]
    # The average, range and stability ignore the month still in progress.
    assert summary["avg_monthly_income_thb"] == 18000
    assert summary["min_month_thb"] == 16300
    assert summary["max_month_thb"] == 20000
    assert summary["stable_months"] == 3
    assert summary["months_covered"] == 3
    # Totals, verified share and streams use every line.
    assert summary["counted_total_thb"] == 55250
    assert summary["verified_share"] == 0.80  # 44,250 of 55,250
    assert summary["income_streams"] == 5
    assert summary["flagged_count"] == 1
    assert result["months"][-1] == {
        "month": "2026-11", "counted_thb": 1250, "verified_thb": 450, "in_progress": True,
    }
    assert [m["in_progress"] for m in result["months"]] == [False, False, False, True]


def test_in_progress_month_counts_when_it_is_the_only_month():
    result = compute_metrics([line("PromptPay sale", 450, "2026-11-27", "payment_verified")], "2026-11")
    assert result["summary"]["avg_monthly_income_thb"] == 450
    assert result["summary"]["min_month_thb"] == 450
    assert result["summary"]["max_month_thb"] == 450
    assert result["summary"]["months_covered"] == 1
    assert result["summary"]["stable_months"] == 1
    assert result["summary"]["verified_share"] == 1.0
    assert result["months"] == [
        {"month": "2026-11", "counted_thb": 450, "verified_thb": 450, "in_progress": True}
    ]


def test_without_as_of_month_nothing_is_in_progress():
    result = compute_metrics(SYNTHETIC)
    assert all(m["in_progress"] is False for m in result["months"])
    assert result["summary"]["months_covered"] == 3


def test_empty_input_is_all_zeros():
    result = compute_metrics([], "2026-11")
    assert result == {
        "summary": {
            "avg_monthly_income_thb": 0,
            "min_month_thb": 0,
            "max_month_thb": 0,
            "stable_months": 0,
            "months_covered": 0,
            "verified_share": 0.0,
            "counted_total_thb": 0,
            "flagged_count": 0,
            "income_streams": 0,
        },
        "months": [],
    }


def test_only_flagged_lines_means_no_months_and_zero_share():
    result = compute_metrics([line("Courier app payouts", 6500, "2026-09-30", "flagged")])
    assert result["months"] == []
    assert result["summary"]["flagged_count"] == 1
    assert result["summary"]["counted_total_thb"] == 0
    assert result["summary"]["verified_share"] == 0.0


def test_stable_month_is_at_least_seventy_percent_of_the_median():
    lines = [
        line("Shop", 10000, "2026-07-31", "self_declared"),
        line("Shop", 7000, "2026-08-31", "self_declared"),  # exactly 70% of the median
        line("Shop", 6999, "2026-09-30", "self_declared"),  # just under
        line("Shop", 10000, "2026-10-31", "self_declared"),
        line("Shop", 12000, "2026-11-30", "self_declared"),
    ]
    assert compute_metrics(lines)["summary"]["stable_months"] == 4


def test_average_rounds_half_up_and_even_median_is_the_midpoint():
    lines = [
        line("Shop", 1000, "2026-08-31", "self_declared"),
        line("Shop", 1001, "2026-09-30", "self_declared"),
    ]
    summary = compute_metrics(lines)["summary"]
    assert summary["avg_monthly_income_thb"] == 1001  # 1000.5 rounds up
    assert summary["stable_months"] == 2


def test_verified_share_counts_bank_and_payment_verified_only():
    lines = [
        line("A", 100, "2026-09-30", "bank_verified"),
        line("B", 100, "2026-09-30", "payment_verified"),
        line("C", 100, "2026-09-30", "platform_reported"),
        line("D", 100, "2026-09-30", "confirmed_estimate"),
    ]
    result = compute_metrics(lines)
    assert result["summary"]["verified_share"] == 0.5
    assert result["months"][0]["verified_thb"] == 200


def test_a_month_with_no_income_counts_as_zero():
    from lib.metrics import compute_metrics

    lines = [
        {"tier": "self_declared", "counted": True, "amount_thb": 20000, "earned_on": "2026-08-31", "label": "Cash sales"},
        {"tier": "flagged", "counted": False, "amount_thb": 6500, "earned_on": "2026-09-30", "label": "Courier app payouts"},
        {"tier": "self_declared", "counted": True, "amount_thb": 20000, "earned_on": "2026-10-31", "label": "Cash sales"},
    ]
    result = compute_metrics(lines)
    assert [m["month"] for m in result["months"]] == ["2026-08", "2026-09", "2026-10"]
    assert result["months"][1] == {"month": "2026-09", "counted_thb": 0, "verified_thb": 0, "in_progress": False}
    summary = result["summary"]
    assert summary["avg_monthly_income_thb"] == 13333
    assert summary["min_month_thb"] == 0 and summary["months_covered"] == 3
    assert summary["stable_months"] == 2
