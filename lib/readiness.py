"""Loan-readiness checklist.

A transparent, rule-based guide to how complete the owner's income record is,
measured against what lenders usually ask for. Every point is explained and comes
with one thing the owner could do next. It is not a score a lender uses, not a
credit decision and not advice to borrow.
"""
from __future__ import annotations

TARGET_MONTHS = 3
TARGET_VERIFIED_SHARE = 0.6

DISCLAIMER = {
    "th": "ตัวเลขนี้บอกว่าบันทึกรายได้ของคุณครบถ้วนแค่ไหน ไม่ใช่คะแนนเครดิต ไม่ใช่การตัดสินใจให้สินเชื่อ และไม่ใช่คำแนะนำให้กู้เงิน",
    "en": "This shows how complete your income record is. It is not a credit score, not a credit decision and not advice to borrow.",
}


def compute_readiness(passport: dict) -> dict:
    """Return `{percent, items, disclaimer, top_tip}` from a Passport dict."""
    summary = passport.get("summary", {})
    lines = passport.get("lines", [])
    months = int(summary.get("months_covered", 0))
    share = float(summary.get("verified_share", 0.0))
    stable = int(summary.get("stable_months", 0))
    flagged = int(summary.get("flagged_count", 0))
    share_pct = round(share * 100)
    stable_ratio = stable / months if months else 0.0
    has_bank_match = any(line.get("tier") == "bank_verified" for line in lines)
    unverified = sum(1 for line in lines if line.get("tier") == "platform_reported")

    items = [
        {
            "key": "history",
            "weight": 30,
            "score": min(months / TARGET_MONTHS, 1.0),
            "label": {"th": "ประวัติรายได้ 3 เดือนขึ้นไป", "en": "Three or more months of history"},
            "detail": {"th": f"มีข้อมูลแล้ว {months} เดือน", "en": f"{months} months on record"},
            "tip": {
                "th": "บันทึกรายได้ต่อเนื่องทุกวัน ผู้ให้กู้มักขอดูย้อนหลัง 3 ถึง 6 เดือน",
                "en": "Keep recording every day. Lenders usually ask for 3 to 6 months.",
            },
        },
        {
            "key": "verified",
            "weight": 30,
            "score": min(share / TARGET_VERIFIED_SHARE, 1.0),
            "label": {"th": "รายได้ส่วนใหญ่ยืนยันได้", "en": "Most income is verified"},
            "detail": {"th": f"ยืนยันแล้ว {share_pct}%", "en": f"{share_pct}% verified"},
            "tip": {
                "th": "ส่งรายการเดินบัญชีของเดือนที่ยังไม่ได้ยืนยัน หรือรับเงินผ่านพร้อมเพย์ให้มากขึ้น",
                "en": "Send the bank statement for the months not yet verified, or take more payments by PromptPay.",
            },
        },
        {
            "key": "stability",
            "weight": 20,
            "score": stable_ratio,
            "label": {"th": "รายได้สม่ำเสมอ", "en": "Steady income"},
            "detail": {
                "th": f"สม่ำเสมอ {stable} จาก {months} เดือน",
                "en": f"Steady in {stable} of {months} months",
            },
            "tip": {
                "th": "บันทึกให้ครบทุกวัน วันที่ขาดหายทำให้เดือนนั้นดูต่ำกว่าความเป็นจริง",
                "en": "Record every day. Missing days make a month look lower than it really was.",
            },
        },
        {
            "key": "payout_account",
            "weight": 10,
            "score": 1.0 if has_bank_match else 0.0,
            "label": {"th": "เห็นเงินเข้าบัญชีธนาคาร", "en": "Deposits visible in a bank account"},
            "detail": {
                "th": "มีรายได้ที่ตรงกับเงินเข้าบัญชีแล้ว" if has_bank_match else "ยังไม่มีรายได้ที่ตรงกับเงินเข้าบัญชี",
                "en": "Some income is matched to bank deposits" if has_bank_match else "No income is matched to a bank deposit yet",
            },
            "tip": {
                "th": "ส่งรายการเดินบัญชีของบัญชีที่ใช้รับเงิน",
                "en": "Send a statement for the account your payouts go to.",
            },
        },
        {
            "key": "nothing_open",
            "weight": 10,
            "score": 1.0 if flagged == 0 and unverified == 0 else 0.5 if flagged == 0 else 0.0,
            "label": {"th": "ไม่มีรายการค้างตรวจ", "en": "Nothing waiting for review"},
            "detail": {
                "th": f"มี {flagged} รายการที่อาจมีปัญหา และ {unverified} รายการที่ยังไม่ได้ยืนยัน",
                "en": f"{flagged} possible issues and {unverified} lines not yet verified",
            },
            "tip": {
                "th": "ส่งไฟล์ต้นฉบับของรายการที่อาจมีปัญหา หรือส่งรายการเดินบัญชีที่เกี่ยวข้อง",
                "en": "Send the original file for any line with a possible issue, or the statement that covers it.",
            },
        },
    ]

    percent = round(sum(item["weight"] * item["score"] for item in items))
    for item in items:
        item["met"] = item["score"] >= 0.999
    gaps = sorted(
        (item for item in items if not item["met"]),
        key=lambda item: item["weight"] * (1 - item["score"]),
        reverse=True,
    )
    top_tip = gaps[0]["tip"] if gaps else {
        "th": "บันทึกของคุณครบถ้วนดีแล้ว บันทึกต่อไปให้สม่ำเสมอ",
        "en": "Your record is complete. Keep it up to date.",
    }
    return {
        "percent": int(max(0, min(100, percent))),
        "items": [
            {k: item[k] for k in ("key", "label", "met", "detail", "tip")} for item in items
        ],
        "top_tip": top_tip,
        "disclaimer": DISCLAIMER,
    }
