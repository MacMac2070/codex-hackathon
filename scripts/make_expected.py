"""Write the expected outputs for the synthetic evidence set.

Run from the repo root:  python scripts/make_expected.py

This is the single source of truth for the synthetic data set. It writes one
`ExtractedDocument` JSON per evidence file into `data/synthetic/expected/`, plus
`expected/passport.json` (a copy of `fixtures/passport.json`). The evidence files
themselves are rendered from these by `scripts/make_synthetic.py`.

Everything here is invented: names, amounts and account numbers are synthetic.
"""
from __future__ import annotations

import calendar
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib.types import ExtractedDocument  # noqa: E402

EXPECTED = ROOT / "data" / "synthetic" / "expected"
BANK = "Bank acct ****1234"

# (file stem, source name, year, month, weekly items, stated total, confidences)
PLATFORM = [
    ("ridehail_2026-08", "Ride-hailing app", 2026, 8, [2300, 2450, 2250, 2400], 9400, [0.99, 0.98, 0.97, 0.98]),
    ("ridehail_2026-09", "Ride-hailing app", 2026, 9, [2400, 2500, 2350, 2550], 9800, [0.99, 0.98, 0.97, 0.98]),
    ("ridehail_2026-10", "Ride-hailing app", 2026, 10, [2500, 2600, 2450, 2650], 10200, [0.99, 0.98, 0.97, 0.98]),
    ("delivery_2026-08", "Delivery app", 2026, 8, [1700, 1750, 1650, 1800], 6900, [0.96, 0.95, 0.97, 0.96]),
    ("delivery_2026-09", "Delivery app", 2026, 9, [1800, 1850, 1700, 1850], 7200, [0.96, 0.95, 0.97, 0.96]),
    ("delivery_2026-10", "Delivery app", 2026, 10, [1850, 1900, 1800, 1950], 7500, [0.96, 0.95, 0.97, 0.96]),
    # The doctored one: the printed total says 6,500 but the items add up to 5,600.
    ("courier_2026-09_doctored", "Courier app", 2026, 9, [2150, 1800, 1650], 6500, [0.93, 0.90, 0.92]),
]

# (file stem, year, month, [(date, amount, label)])
STATEMENTS = [
    (
        "bank_statement_2026-09", 2026, 9,
        [
            ("2026-09-02", 9400, "Transfer in: ride-hailing payout"),
            ("2026-09-03", 6900, "Transfer in: delivery payout"),
            ("2026-09-10", 1200, "Transfer in: family"),  # unrelated, must match nothing
        ],
    ),
    (
        # This statement is partly in Thai.
        "bank_statement_2026-10", 2026, 10,
        [
            ("2026-10-02", 9800, "เงินโอนเข้า: ride-hailing payout"),
            ("2026-10-03", 7900, "เงินโอนเข้า: อื่น ๆ"),  # decoy, outside the 5% tolerance of 7,200
        ],
    ),
    (
        "bank_statement_2026-11", 2026, 11,
        [
            ("2026-11-01", 7480, "Transfer in: delivery payout"),  # within 5% of 7,500
            ("2026-11-02", 10200, "Transfer in: ride-hailing payout"),
        ],
    ),
]


def month_bounds(year: int, month: int) -> tuple[str, str]:
    last = calendar.monthrange(year, month)[1]
    return f"{year}-{month:02d}-01", f"{year}-{month:02d}-{last:02d}"


def platform_doc(source: str, year: int, month: int, items, total, confs) -> dict:
    start, end = month_bounds(year, month)
    week_ends = [7, 14, 21, int(end[-2:])]
    lines = []
    for i, (amount, conf) in enumerate(zip(items, confs)):
        lines.append(
            {
                "label": f"Week {i + 1}",
                "amount_thb": amount,
                "date": f"{year}-{month:02d}-{week_ends[i]:02d}",
                "page_ref": 1,
                "line_ref": f"row {i + 1}",
                "confidence": conf,
            }
        )
    return {
        "document_kind": "platform_earnings",
        "source_name": source,
        "period_start": start,
        "period_end": end,
        "stated_total_thb": total,
        "lines": lines,
    }


def statement_doc(year: int, month: int, credits) -> dict:
    start, end = month_bounds(year, month)
    return {
        "document_kind": "bank_statement",
        "source_name": BANK,
        "period_start": start,
        "period_end": end,
        "stated_total_thb": None,
        "lines": [
            {
                "label": label,
                "amount_thb": amount,
                "date": day,
                "page_ref": 1,
                "line_ref": f"row {i + 1}",
                "confidence": 0.98,
            }
            for i, (day, amount, label) in enumerate(credits)
        ],
    }


def write(name: str, doc: dict) -> None:
    ExtractedDocument.model_validate(doc)  # fail loudly if the contract is broken
    path = EXPECTED / f"{name}.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path.relative_to(ROOT)}")


def main() -> None:
    EXPECTED.mkdir(parents=True, exist_ok=True)
    for stem, source, year, month, items, total, confs in PLATFORM:
        write(f"{stem}.png", platform_doc(source, year, month, items, total, confs))
    for stem, year, month, credits in STATEMENTS:
        doc = statement_doc(year, month, credits)
        write(f"{stem}.pdf", doc)
        write(f"{stem}.csv", doc)  # the same statement as a CSV export
    fixture = json.loads((ROOT / "fixtures" / "passport.json").read_text(encoding="utf-8"))
    out = EXPECTED / "passport.json"
    out.write_text(json.dumps(fixture, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
