"""APR calculator, loan product matching and the readiness checklist."""
import copy
import json

import pytest

from lib import apr, config, loans, readiness


@pytest.fixture()
def passport():
    return json.loads(config.FIXTURE_PASSPORT.read_text(encoding="utf-8"))


# --- APR --------------------------------------------------------------------


def test_default_comparison_uses_the_daily_collection_example():
    result = apr.default_comparison()
    informal, regulated = result["informal"], result["regulated"]
    assert informal["total_repaid_thb"] == 13500
    assert informal["interest_thb"] == 3500
    assert informal["flat_apr_pct"] == pytest.approx(141.9, abs=0.1)
    # On a reducing balance the true annual rate is far higher than the flat figure.
    assert 240 < informal["apr_pct"] < 270
    assert regulated["apr_pct"] == 33.0
    assert 10500 < regulated["total_repaid_thb"] < 10600
    assert result["saving_thb"] == informal["total_repaid_thb"] - regulated["total_repaid_thb"]
    assert result["saving_thb"] > 2500
    assert set(result["method"]) == {"th", "en"}
    assert result["inputs"]["principal_thb"] == 10000


def test_regulated_instalments_repay_the_loan():
    result = apr.regulated_loan(12000, 0, 12)
    assert result == {"monthly_payment_thb": 1000, "total_repaid_thb": 12000, "interest_thb": 0, "apr_pct": 0.0}
    with_interest = apr.regulated_loan(10000, 25, 6)
    assert with_interest["monthly_payment_thb"] * 6 == with_interest["total_repaid_thb"]
    assert 0 < with_interest["interest_thb"] < 1000


def test_no_interest_informal_loan_has_zero_apr():
    assert apr.informal_loan(9000, 100, 90)["apr_pct"] == 0.0


def test_rate_solver_matches_a_known_case():
    # 1% a day on 10,000 over 30 days is a daily payment of about 387.48.
    result = apr.informal_loan(10000, 387, 30)
    assert result["daily_rate_pct"] == pytest.approx(1.0, abs=0.02)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"principal_thb": 0, "informal": {"daily_payment_thb": 150, "days": 90}, "regulated": {"apr_pct": 33, "months": 3}},
        {"principal_thb": 10000, "informal": {"daily_payment_thb": 150, "days": 0}, "regulated": {"apr_pct": 33, "months": 3}},
        {"principal_thb": 10000, "informal": {"daily_payment_thb": 150, "days": 90}, "regulated": {"apr_pct": 500, "months": 3}},
        {"principal_thb": 10000, "informal": {"days": 90}, "regulated": {"apr_pct": 33, "months": 3}},
        {"principal_thb": 10000, "informal": {"daily_payment_thb": "x", "days": 90}, "regulated": {"apr_pct": 33, "months": 3}},
    ],
)
def test_bad_input_raises_value_error(kwargs):
    with pytest.raises(ValueError):
        apr.compare(**kwargs)


# --- Loan products ----------------------------------------------------------


def test_products_file_is_well_formed():
    products = loans.load_products()
    assert 3 <= len(products) <= 4
    for product in products:
        assert set(product["name"]) == {"th", "en"}
        assert 0 < product["rate_ceiling_pct"] <= 36
        assert product["min_amount_thb"] < product["max_amount_thb"]


def test_strong_record_is_likely_for_every_product(passport):
    result = loans.match_products(passport["summary"])
    assert {item["indicative"]["status"] for item in result["items"]} == {"likely"}
    nano = next(item for item in result["items"] if item["id"] == "nano_business")
    assert nano["indicative"]["indicative_amount_thb"] == 54000  # 3 x 18,000
    digital = next(item for item in result["items"] if item["id"] == "digital_personal")
    assert digital["indicative"]["indicative_amount_thb"] == 18000
    assert all(reason["met"] for reason in nano["indicative"]["reasons"])
    assert "not a credit decision" in result["disclaimer"]["en"]


def test_thin_record_is_not_yet(passport):
    summary = dict(passport["summary"], months_covered=1, stable_months=1, verified_share=0.0, avg_monthly_income_thb=3000)
    result = loans.match_products(summary)
    statuses = {item["id"]: item["indicative"]["status"] for item in result["items"]}
    assert statuses["nano_business"] == "not_yet"
    assert statuses["digital_personal"] == "not_yet"
    assert statuses["pico_local"] == "possible"  # only the income rule is unmet
    nano = next(item for item in result["items"] if item["id"] == "nano_business")
    assert nano["indicative"]["indicative_amount_thb"] == 0
    assert result["items"][-1]["indicative"]["status"] == "not_yet"  # sorted, weakest last


def test_empty_summary_does_not_crash():
    result = loans.match_products({})
    assert all(item["indicative"]["status"] == "not_yet" for item in result["items"])


# --- Readiness --------------------------------------------------------------


def test_readiness_for_the_synthetic_set(passport):
    result = readiness.compute_readiness(passport)
    # history 30 + verified 30 + stability 20 + payout account 10 + nothing open 0 (one flagged line)
    assert result["percent"] == 90
    keys = {item["key"]: item["met"] for item in result["items"]}
    assert keys == {
        "history": True, "verified": True, "stability": True,
        "payout_account": True, "nothing_open": False,
    }
    assert result["top_tip"] == next(i["tip"] for i in result["items"] if i["key"] == "nothing_open")
    assert "not a credit decision" in result["disclaimer"]["en"]


def test_readiness_grows_with_the_record(passport):
    thin = copy.deepcopy(passport)
    thin["summary"].update(months_covered=1, stable_months=1, verified_share=0.3, flagged_count=0)
    thin["lines"] = [l for l in thin["lines"] if l["tier"] == "self_declared"]
    result = readiness.compute_readiness(thin)
    # history 10 + verified 15 + stability 20 + payout 0 + nothing open 10
    assert result["percent"] == 55
    assert result["top_tip"]["en"].startswith("Keep recording")


def test_readiness_empty_passport():
    result = readiness.compute_readiness({"summary": {}, "lines": []})
    assert result["percent"] == 10  # only "nothing waiting for review" is true
    assert len(result["items"]) == 5
