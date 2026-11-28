"""Match a Passport summary against mock loan products.

The products in `app/data/loan_products.json` are illustrative: they are modelled
on regulated product categories and their published interest ceilings, carry no
brand names, and are not real offers. The result is an indicative guide for a
human lender. It is never a credit decision.
"""
from __future__ import annotations

from lib import mockdata

DISCLAIMER = {
    "th": "ผลเบื้องต้นจากข้อมูลตัวอย่าง ผลิตภัณฑ์เป็นตัวอย่างสมมติ ไม่ใช่ข้อเสนอสินเชื่อ และไม่ใช่การตัดสินใจให้สินเชื่อ",
    "en": "Indicative only, from synthetic data. The products are illustrative examples, not offers, and this is not a credit decision.",
}


def load_products() -> list[dict]:
    """The illustrative products, from the `loan_products` section of mock_data.json."""
    return mockdata.items("loan_products")


def _money(value: int) -> str:
    return f"{int(value):,}"


def _check(summary: dict, rules: dict) -> list[dict]:
    months = int(summary.get("months_covered", 0))
    average = int(summary.get("avg_monthly_income_thb", 0))
    share = float(summary.get("verified_share", 0.0))
    stable = int(summary.get("stable_months", 0))
    stable_ratio = stable / months if months else 0.0
    share_pct = round(share * 100)

    need_months = int(rules.get("min_months_history", 0))
    need_income = int(rules.get("min_avg_monthly_income_thb", 0))
    need_share = float(rules.get("min_verified_share", 0.0))
    need_stable = float(rules.get("min_stable_ratio", 0.0))

    reasons = [
        {
            "key": "history",
            "met": months >= need_months,
            "th": f"มีประวัติรายได้ {months} เดือน (ต้องการอย่างน้อย {need_months} เดือน)",
            "en": f"{months} months of income history (at least {need_months} needed)",
        },
        {
            "key": "income",
            "met": average >= need_income,
            "th": f"รายได้เฉลี่ย {_money(average)} บาทต่อเดือน (ต้องการอย่างน้อย {_money(need_income)} บาท)",
            "en": f"Average income {_money(average)} baht a month (at least {_money(need_income)} needed)",
        },
    ]
    if need_share > 0:
        reasons.append(
            {
                "key": "verified",
                "met": share >= need_share,
                "th": f"รายได้ที่ยืนยันแล้ว {share_pct}% (ต้องการอย่างน้อย {round(need_share * 100)}%)",
                "en": f"{share_pct}% of income is verified (at least {round(need_share * 100)}% needed)",
            }
        )
    if need_stable > 0:
        reasons.append(
            {
                "key": "stability",
                "met": stable_ratio >= need_stable,
                "th": f"รายได้สม่ำเสมอ {stable} จาก {months} เดือน",
                "en": f"Income was steady in {stable} of {months} months",
            }
        )
    return reasons


def match_products(summary: dict) -> dict:
    """Return every product with an indicative status and the reasons behind it."""
    average = int(summary.get("avg_monthly_income_thb", 0))
    items = []
    for product in load_products():
        rules = product.get("rules", {})
        reasons = _check(summary, rules)
        unmet = sum(1 for r in reasons if not r["met"])
        status = "likely" if unmet == 0 else "possible" if unmet == 1 else "not_yet"
        amount = 0
        if status != "not_yet":
            amount = min(int(product["max_amount_thb"]), average * int(rules.get("income_multiple", 1)))
            amount = (amount // 1000) * 1000
            if amount < int(product.get("min_amount_thb", 0)):
                amount = 0
        items.append(
            {
                "id": product["id"],
                "name": product["name"],
                "kind": product["kind"],
                "min_amount_thb": product.get("min_amount_thb", 0),
                "max_amount_thb": product["max_amount_thb"],
                "rate_ceiling_pct": product["rate_ceiling_pct"],
                "term_months": product["term_months"],
                "requirements": product["requirements"],
                "indicative": {
                    "status": status,
                    "indicative_amount_thb": int(amount),
                    "reasons": reasons,
                },
            }
        )
    order = {"likely": 0, "possible": 1, "not_yet": 2}
    items.sort(key=lambda item: (order[item["indicative"]["status"]], item["rate_ceiling_pct"]))
    return {"items": items, "disclaimer": DISCLAIMER}
