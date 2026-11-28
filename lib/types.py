"""Shared contracts for TangTua AI.

These mirror the Income Passport plan's `lib/types.ts`. Field names, tier names and
flag names are a contract: do not rename them. TangTua additions are marked
"addition" and are strictly additive.

Conventions: money is whole Thai baht (int) in `amount_thb`; dates are `YYYY-MM-DD`
strings; timestamps are ISO 8601 UTC strings ending in `Z`.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# --- Enumerations -----------------------------------------------------------

SourceType = Literal[
    "bank_statement",
    "platform_screenshot",
    "self_declared",
    "promptpay",  # addition: simulated PromptPay payment notification
    "checkin",  # addition: one-tap evening check-in estimate
]

Tier = Literal[
    "bank_verified",  # a bank credit matches the platform line
    "payment_verified",  # addition: came from payment data, no owner input
    "platform_reported",  # platform record, no matching bank credit
    "confirmed_estimate",  # addition: owner tapped to confirm an estimate
    "self_declared",  # typed, spoken or entered by hand
    "flagged",  # possible issue, not counted. Never an accusation.
]

Flag = Literal["possible_edit", "duplicate", "date_mismatch", "total_mismatch"]

DocumentKind = Literal["bank_statement", "platform_earnings"]
EvidenceStatus = Literal["processing", "done", "failed"]

#: Tiers that count as verified when computing `verified_share`.
VERIFIED_TIERS: tuple[str, ...] = ("bank_verified", "payment_verified")
#: Every tier except `flagged` is counted in totals.
COUNTED_TIERS: tuple[str, ...] = (
    "bank_verified",
    "payment_verified",
    "platform_reported",
    "confirmed_estimate",
    "self_declared",
)

# Verification constants (Income Passport rules).
MATCH_WINDOW_DAYS = 3  # credit dated from period end to 3 days after it
MATCH_TOLERANCE = 0.05  # credit amount within 5% of the line amount
TAMPER_THRESHOLD = 0.6  # tamper score at or above this adds `possible_edit`
STABLE_MONTH_RATIO = 0.7  # stable month: at least 70% of the median month

DEMO_WORKER_ID = "demo-worker-1"
DEMO_WORKER_NAME = "Somchai K."


# --- Extraction contracts ---------------------------------------------------


class ExtractedLine(BaseModel):
    label: str
    amount_thb: int
    date: str  # earning date, or credit date for a bank statement
    page_ref: Optional[int] = None
    line_ref: Optional[str] = None  # e.g. 'row 14' or 'total'
    confidence: float = Field(ge=0, le=1)


class ExtractedDocument(BaseModel):
    document_kind: DocumentKind
    source_name: str  # 'Bank acct ****1234' or 'Ride-hailing app'
    period_start: str
    period_end: str
    stated_total_thb: Optional[int] = None
    lines: list[ExtractedLine]  # bank statements: credits only


class TamperResult(BaseModel):
    score: float = Field(ge=0, le=1)  # higher means more suspicious
    signals: list[str] = []  # plain-language reasons
    flags: list[Flag] = []


class ExtractionError(Exception):
    """Raised by `extract_document` after one failed retry."""


# --- Passport contract ------------------------------------------------------


class Worker(BaseModel):
    display_name: str


class SummaryText(BaseModel):
    th: str
    en: str


class Summary(BaseModel):
    avg_monthly_income_thb: int
    min_month_thb: int
    max_month_thb: int
    stable_months: int
    months_covered: int
    verified_share: float
    counted_total_thb: int
    flagged_count: int
    income_streams: int = 0  # addition: distinct counted income sources
    summary_text: SummaryText


class MonthRow(BaseModel):
    month: str  # YYYY-MM
    counted_thb: int
    verified_thb: int
    in_progress: bool = False  # addition: current month, left out of averages


class LineSource(BaseModel):
    type: SourceType
    name: str
    document: Optional[str] = None
    page_ref: Optional[int] = None
    line_ref: Optional[str] = None
    period_start: Optional[str] = None
    period_end: Optional[str] = None
    uploaded_at: Optional[str] = None
    # addition: owner-only link to the original file. Never sent to a verifier,
    # and omitted from the JSON entirely when there is no file.
    file_url: Optional[str] = None


class MatchedDeposit(BaseModel):
    date: str
    amount_thb: int
    account_name: str
    document: Optional[str] = None
    page_ref: Optional[int] = None


class Verification(BaseModel):
    matched_deposit: Optional[MatchedDeposit] = None
    reason: Optional[str] = None


class PassportLine(BaseModel):
    id: str
    label: str
    amount_thb: int
    earned_on: str
    tier: Tier
    counted: bool
    extraction_confidence: Optional[float] = None
    flags: list[Flag] = []
    source: LineSource
    verification: Verification = Verification()


class Integrity(BaseModel):
    """Addition: Ed25519 signature over the canonical Passport JSON."""

    passport_id: str
    sha256: str
    signature: str  # base64
    public_key: str  # base64, raw 32 bytes
    key_id: str
    signed_at: str
    verify_url: str


class Passport(BaseModel):
    worker: Worker
    summary: Summary
    months: list[MonthRow]
    lines: list[PassportLine]
    generated_at: Optional[str] = None  # addition
    integrity: Optional[Integrity] = None  # addition


#: Keys that legitimately differ between runs. Strip them before comparing a
#: generated Passport with `data/synthetic/expected/passport.json`.
VOLATILE_PASSPORT_KEYS: tuple[str, ...] = (
    "id",
    "uploaded_at",
    "generated_at",
    "integrity",
    "summary_text",
    "file_url",
)


def strip_volatile(value):
    """Return a copy of a Passport dict without run-specific keys."""
    if isinstance(value, dict):
        return {
            k: strip_volatile(v)
            for k, v in value.items()
            if k not in VOLATILE_PASSPORT_KEYS
        }
    if isinstance(value, list):
        return [strip_volatile(v) for v in value]
    return value


# --- Nudge contract ---------------------------------------------------------

NudgeType = Literal[
    "missing_evidence",
    "flagged_line",
    "link_viewed",
    "link_expiring",
    "income_change",
    "weekly_brief",
    "daily_checkin",  # addition: evening one-tap check-in
    "missing_day",  # addition: a day with no income recorded
    "loan_readiness",  # addition: readiness checklist changed
]
NudgeStatus = Literal["pending", "sent", "acted", "dismissed"]


class NudgeButton(BaseModel):
    label: str
    action: str


class BilingualText(BaseModel):
    th: str
    en: str


class Nudge(BaseModel):
    id: str
    type: NudgeType
    item_ref: str  # the line or link it is about; never fires twice per item
    text: BilingualText
    buttons: list[NudgeButton] = []
    status: NudgeStatus = "pending"
    created_at: str
