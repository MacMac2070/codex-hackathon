"""Build the Passport, in exactly the shape of `fixtures/passport.json`.

The owner view carries `source.file_url` for lines that have an original file.
The verifier view never contains `file_url` at all.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session

from lib import clock, db, metrics, pipeline, summary
from lib.types import DEMO_WORKER_ID, DEMO_WORKER_NAME, Passport

logger = logging.getLogger("tangtua.passport")

#: Display names for lines that do not come from a document.
SOURCE_NAMES: dict[str, str] = {
    "self_declared": "Self-declared",
    "promptpay": "PromptPay QR (simulated)",
    "checkin": "Evening check-in",
}

#: Used only when the summary writer fails. It adds no numbers of its own.
FALLBACK_SUMMARY_TEXT = {
    "th": "ยังสร้างข้อความสรุปไม่ได้ในขณะนี้ ตัวเลขด้านล่างครบถ้วนและเป็นปัจจุบัน",
    "en": "The written summary is not available right now. The figures below are complete and current.",
}


def source_name(line: db.IncomeLine) -> str:
    return SOURCE_NAMES.get(line.source_type, line.source_name)


def line_to_dict(session: Session, line: db.IncomeLine, *, for_verifier: bool = False) -> dict:
    """One income line in the Passport line shape."""
    evidence: Optional[db.Evidence] = (
        session.get(db.Evidence, line.evidence_id) if line.evidence_id else None
    )
    source = {
        "type": line.source_type,
        "name": source_name(line),
        "document": evidence.filename if evidence else None,
        "page_ref": line.page_ref,
        "line_ref": line.line_ref,
        "period_start": line.period_start,
        "period_end": line.period_end,
        "uploaded_at": evidence.uploaded_at if evidence else line.created_at,
    }
    if not for_verifier and evidence is not None and pipeline.evidence_path(evidence) is not None:
        source["file_url"] = f"/api/evidence/{evidence.id}/file"

    matched_deposit = None
    if line.matched_credit_id:
        credit = session.get(db.Credit, line.matched_credit_id)
        if credit is None:
            logger.error("Line %s points at a bank credit that no longer exists", line.id)
        else:
            credit_evidence = session.get(db.Evidence, credit.evidence_id)
            matched_deposit = {
                "date": credit.date,
                "amount_thb": credit.amount_thb,
                "account_name": credit.account_name,
                "document": credit_evidence.filename if credit_evidence else None,
                "page_ref": credit.page_ref,
            }

    return {
        "id": line.id,
        "label": line.label,
        "amount_thb": line.amount_thb,
        "earned_on": line.earned_on,
        "tier": line.tier,
        "counted": bool(line.counted),
        "extraction_confidence": line.extraction_confidence,
        "flags": list(line.flags or []),
        "source": source,
        "verification": {
            "matched_deposit": matched_deposit,
            "reason": line.match_reason if matched_deposit else None,
        },
    }


def _summary_text(numbers: dict, months: list[dict]) -> dict:
    try:
        text = summary.generate_summary({"summary": dict(numbers), "months": list(months)})
        th, en = text["th"], text["en"]
        if not (isinstance(th, str) and isinstance(en, str) and th.strip() and en.strip()):
            raise ValueError("the summary text is empty or not text")
        return {"th": th, "en": en}
    except Exception:  # noqa: BLE001 - the Passport must still load without the wording
        logger.exception("Summary text could not be generated; using the fixed sentence")
        return dict(FALLBACK_SUMMARY_TEXT)


def _attach_integrity(session: Session, worker_id: str, passport: dict) -> dict:
    """Sign the Passport when `lib.signing` is available; otherwise `integrity` stays null."""
    try:
        from lib import signing
    except ModuleNotFoundError as exc:
        if exc.name not in ("lib.signing", "signing"):
            logger.exception("lib.signing could not be imported; the Passport is unsigned")
        return passport
    try:
        with session.begin_nested():  # a failed signing leaves nothing half-saved
            signed = signing.attach_integrity(session, worker_id, passport)
    except Exception:  # noqa: BLE001 - an unsigned Passport is better than no Passport
        logger.exception("The Passport could not be signed; `integrity` is left empty")
        passport["integrity"] = None
        return passport
    return signed if isinstance(signed, dict) else passport


def build_passport(
    session: Session, worker_id: str = DEMO_WORKER_ID, *, for_verifier: bool = False
) -> dict:
    """The current Passport for one worker."""
    worker = session.get(db.Worker, worker_id)
    rows = session.query(db.IncomeLine).filter(db.IncomeLine.worker_id == worker_id).all()

    as_of_month = clock.today_bkk(session).strftime("%Y-%m")
    computed = metrics.compute_metrics(rows, as_of_month)

    lines = [line_to_dict(session, row, for_verifier=for_verifier) for row in rows]
    lines.sort(key=lambda row: (row["earned_on"], row["source"]["name"], row["amount_thb"], row["id"]))

    numbers = computed["summary"]
    passport = {
        "worker": {"display_name": worker.display_name if worker else DEMO_WORKER_NAME},
        "summary": {**numbers, "summary_text": _summary_text(numbers, computed["months"])},
        "months": computed["months"],
        "lines": lines,
        "generated_at": clock.now_iso(session),
        "integrity": None,
    }
    Passport.model_validate(passport)  # fail loudly if the contract is broken
    return _attach_integrity(session, worker_id, passport)
