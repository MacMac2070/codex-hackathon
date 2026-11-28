"""True-APR comparison: an informal daily-collection loan against a regulated loan.

Informal lenders usually quote a daily payment, which hides the real cost. Here
the daily payments are treated as instalments on a reducing balance; the daily
rate that makes them equal the amount borrowed is multiplied by 365 to give an
annual rate. This is an illustration, not advice and not an offer.
"""
from __future__ import annotations

import math

MAX_PRINCIPAL = 10_000_000

METHOD = {
    "th": (
        "เงินกู้นอกระบบ: นำยอดผ่อนรายวันมาคิดแบบลดต้นลดดอก หาอัตราดอกเบี้ยต่อวันที่ทำให้ยอดผ่อนทั้งหมด"
        "เท่ากับเงินที่กู้ แล้วคูณ 365 เป็นอัตราต่อปี เงินกู้ในระบบ: ผ่อนเท่ากันทุกเดือนตามอัตราดอกเบี้ยต่อปีที่ระบุ "
        "เป็นตัวอย่างประกอบเท่านั้น ไม่ใช่คำแนะนำหรือข้อเสนอสินเชื่อ"
    ),
    "en": (
        "Informal loan: the daily payments are treated as instalments on a reducing balance. "
        "The daily rate that makes them equal the amount borrowed is multiplied by 365. "
        "Regulated loan: equal monthly instalments at the stated annual rate. "
        "An illustration only, not advice and not a loan offer."
    ),
}

DEFAULT_INPUTS = {
    # The Bank of Thailand's own loan-shark illustration: borrow 10,000 baht and
    # repay 150 baht a day for 90 days, compared with a nano-finance loan at the
    # 33% ceiling over a similar three months.
    "principal_thb": 10_000,
    "informal": {"daily_payment_thb": 150, "days": 90},
    "regulated": {"apr_pct": 33, "months": 3},
}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _periodic_rate(principal: float, payment: float, periods: int) -> float:
    """Rate per period where `payment` over `periods` repays `principal` (bisection)."""
    if payment * periods <= principal:
        return 0.0

    def present_value(rate: float) -> float:
        return payment * (1 - (1 + rate) ** -periods) / rate

    low, high = 1e-12, 10.0
    for _ in range(200):
        mid = (low + high) / 2
        if present_value(mid) > principal:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def informal_loan(principal_thb: int, daily_payment_thb: int, days: int) -> dict:
    _require(0 < principal_thb <= MAX_PRINCIPAL, "principal_thb must be between 1 and 10,000,000")
    _require(0 < daily_payment_thb <= MAX_PRINCIPAL, "daily_payment_thb must be more than 0")
    _require(0 < days <= 3650, "days must be between 1 and 3,650")
    total = daily_payment_thb * days
    interest = total - principal_thb
    daily_rate = _periodic_rate(principal_thb, daily_payment_thb, days)
    return {
        "total_repaid_thb": int(total),
        "interest_thb": int(interest),
        "apr_pct": round(daily_rate * 365 * 100, 1),
        # The simpler "flat" figure, for reference: interest over principal, annualised.
        "flat_apr_pct": round(max(interest, 0) / principal_thb * 365 / days * 100, 1),
        "daily_rate_pct": round(daily_rate * 100, 3),
    }


def regulated_loan(principal_thb: int, apr_pct: float, months: int) -> dict:
    _require(0 < principal_thb <= MAX_PRINCIPAL, "principal_thb must be between 1 and 10,000,000")
    _require(0 <= apr_pct <= 100, "apr_pct must be between 0 and 100")
    _require(0 < months <= 120, "months must be between 1 and 120")
    monthly_rate = apr_pct / 100 / 12
    if monthly_rate == 0:
        payment = principal_thb / months
    else:
        payment = principal_thb * monthly_rate / (1 - (1 + monthly_rate) ** -months)
    monthly_payment = math.ceil(payment)
    total = monthly_payment * months
    return {
        "monthly_payment_thb": int(monthly_payment),
        "total_repaid_thb": int(total),
        "interest_thb": int(total - principal_thb),
        "apr_pct": round(float(apr_pct), 1),
    }


def compare(principal_thb: int, informal: dict, regulated: dict) -> dict:
    """Compare the two loans for the same amount borrowed. Raises ValueError on bad input."""
    try:
        informal_result = informal_loan(
            int(principal_thb), int(informal["daily_payment_thb"]), int(informal["days"])
        )
        regulated_result = regulated_loan(
            int(principal_thb), float(regulated["apr_pct"]), int(regulated["months"])
        )
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Missing or invalid field: {exc}") from exc
    return {
        "informal": informal_result,
        "regulated": regulated_result,
        "saving_thb": informal_result["total_repaid_thb"] - regulated_result["total_repaid_thb"],
        "method": METHOD,
    }


def default_comparison() -> dict:
    result = compare(**DEFAULT_INPUTS)
    result["inputs"] = DEFAULT_INPUTS
    return result
