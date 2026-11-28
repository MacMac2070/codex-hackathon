"""The five-step evidence pipeline.

1. Read the file into a structured document (`lib.extraction`), with a fixture
   fallback for the synthetic set when it cannot be read.
2. Save bank credits, or one income line for a platform document.
3. Run the tamper support check (`lib.tamper`).
4. Rebuild every tier and match (`lib.matching`).
5. Mark the evidence `done`, or `failed` with a clear message. A row is never
   left `processing`.

Also holds `add_income_line` (self-declared, PromptPay and check-in lines) and
`load_synthetic_set` (the ten demo files).
"""
from __future__ import annotations

import calendar
import json
import logging
import re
import threading
from datetime import date
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy.orm import Session

from lib import clock, config, db, extraction, matching, tamper
from lib.types import DEMO_WORKER_ID, ExtractedDocument, ExtractionError, TamperResult

logger = logging.getLogger("tangtua.pipeline")

#: Called as `fn(session, evidence)` after an evidence row is done or failed.
#: A failing listener is logged and never breaks the pipeline.
listeners: list[Callable[[Session, db.Evidence], None]] = []

MAX_LABEL_LENGTH = 80
MIN_AMOUNT_THB = 1
MAX_AMOUNT_THB = 10_000_000

PLATFORM_SOURCE_TYPE = "platform_screenshot"
BANK_SOURCE_TYPE = "bank_statement"
SELF_DECLARED_NAME = "Self-declared"

#: The ten synthetic evidence files, in upload order (never the .csv copies).
SYNTHETIC_FILES: tuple[str, ...] = (
    "bank_statement_2026-09.pdf",
    "bank_statement_2026-10.pdf",
    "bank_statement_2026-11.pdf",
    "ridehail_2026-08.png",
    "ridehail_2026-09.png",
    "ridehail_2026-10.png",
    "delivery_2026-08.png",
    "delivery_2026-09.png",
    "delivery_2026-10.png",
    "courier_2026-09_doctored.png",
)
SYNTHETIC_SELF_DECLARED = {"label": "Tutoring", "amount_thb": 3000, "month": "2026-09"}

MSG_UNREADABLE = "We could not read this file. Please try a clearer copy or a different file."
MSG_UNEXPECTED = "Something went wrong while reading this file. Please try uploading it again."

# One pipeline write at a time, so two uploads never fight over the database.
_write_lock = threading.Lock()


class ValidationError(ValueError):
    """Input that the owner (or a caller) can correct. The message is safe to show."""


class EvidenceError(Exception):
    """A file that cannot be turned into evidence. The message is safe to show."""


# --- Validation helpers (shared with the API routes) --------------------------


def clean_label(label: object) -> str:
    if not isinstance(label, str):
        raise ValidationError("The label must be text.")
    label = label.strip()
    if not 1 <= len(label) <= MAX_LABEL_LENGTH:
        raise ValidationError(f"The label must be 1 to {MAX_LABEL_LENGTH} characters.")
    return label


def clean_amount(amount: object) -> int:
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValidationError("The amount must be a whole number of baht.")
    if not MIN_AMOUNT_THB <= amount <= MAX_AMOUNT_THB:
        raise ValidationError(
            f"The amount must be between {MIN_AMOUNT_THB:,} and {MAX_AMOUNT_THB:,} baht."
        )
    return amount


def clean_date(value: object, what: str = "date") -> str:
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise ValidationError(f"The {what} must be a real date written as YYYY-MM-DD.")


def month_bounds(month: object) -> tuple[str, str]:
    """First and last day of a `YYYY-MM` month. Raises ValidationError if it is not real."""
    if isinstance(month, str) and re.fullmatch(r"\d{4}-\d{2}", month):
        year, number = int(month[:4]), int(month[5:])
        if year >= 1 and 1 <= number <= 12:
            last = calendar.monthrange(year, number)[1]
            return f"{month}-01", f"{month}-{last:02d}"
    raise ValidationError("The month must be a real month written as YYYY-MM.")


# --- Files -------------------------------------------------------------------


def display_filename(filename: Optional[str]) -> str:
    """The file's own name without any folder part or control characters."""
    name = (filename or "").replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    return name[:120] or "upload"


def storage_filename(filename: Optional[str]) -> str:
    """A name that is safe to use on disk."""
    name = re.sub(r"[^A-Za-z0-9._-]", "_", display_filename(filename)).lstrip(".")
    return name[:100] or "upload"


def sniff_mime(filename: str, data: bytes) -> str:
    """Work out the content type from the first bytes, then from the name."""
    head = data[:16]
    if head.startswith(b"%PDF"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    lower = filename.lower()
    for suffix, mime in (
        (".pdf", "application/pdf"),
        (".png", "image/png"),
        (".jpg", "image/jpeg"),
        (".jpeg", "image/jpeg"),
        (".webp", "image/webp"),
        (".csv", "text/csv"),
        (".txt", "text/plain"),
    ):
        if lower.endswith(suffix):
            return mime
    return "application/octet-stream"


def evidence_path(evidence: db.Evidence) -> Optional[Path]:
    """Where the original file lives, or None. Never resolves outside the uploads folder."""
    if not evidence.file_ref:
        return None
    root = config.UPLOAD_DIR.resolve()
    path = (root / evidence.file_ref).resolve()
    if not path.is_relative_to(root):
        logger.error("Evidence %s points outside the uploads folder: %r", evidence.id, evidence.file_ref)
        return None
    return path if path.is_file() else None


def _file_dict(evidence: db.Evidence) -> dict:
    path = evidence_path(evidence)
    data = path.read_bytes() if path is not None else b""
    return {
        "bytes": data,
        "mime": sniff_mime(evidence.filename, data),
        "filename": evidence.filename,
    }


# --- Step 0: create the evidence row -----------------------------------------


def create_evidence(
    session: Session,
    *,
    filename: str,
    data: bytes,
    mime: str,
    source_type: Optional[str] = None,
    worker_id: str = DEMO_WORKER_ID,
) -> db.Evidence:
    """Save the file and create the evidence row with status `processing`."""
    shown_name = display_filename(filename)
    if source_type is None:
        source_type = extraction.detect_source_type(
            {"bytes": data, "mime": mime, "filename": shown_name}
        )
    if source_type not in (BANK_SOURCE_TYPE, PLATFORM_SOURCE_TYPE):
        raise ValidationError(
            f"source_type must be '{BANK_SOURCE_TYPE}' or '{PLATFORM_SOURCE_TYPE}'."
        )

    evidence_id = db.new_id("ev")
    file_ref = None
    if data:
        folder = config.UPLOAD_DIR / evidence_id
        folder.mkdir(parents=True, exist_ok=True)
        stored_name = storage_filename(shown_name)
        (folder / stored_name).write_bytes(data)
        file_ref = f"{evidence_id}/{stored_name}"

    evidence = db.Evidence(
        id=evidence_id,
        worker_id=worker_id,
        source_type=source_type,
        filename=shown_name,
        file_ref=file_ref,
        status="processing",
        tamper_notes=[],
        tamper_flags=[],
        used_fallback=False,
        uploaded_at=clock.now_iso(session),
    )
    session.add(evidence)
    session.flush()
    return evidence


# --- Steps 1 and 3: read the file (no database work) --------------------------


def _load_fallback(filename: str) -> Optional[ExtractedDocument]:
    """The expected output for a synthetic file, if there is one with this name.

    Demo mode only: the fallback is keyed on the file name, so outside a demo it
    would let any file named like a sample stand in for that sample's data.
    """
    if not config.ALLOW_DEV_ENDPOINTS:
        return None
    # The sample files' contents live in mock_data.json, the one mock data file.
    from lib import mockdata

    stored = mockdata.extracted_for(display_filename(filename))
    if stored is not None:
        try:
            return ExtractedDocument.model_validate(stored)
        except ValueError as exc:
            logger.error("The mock data for %s could not be used: %s", filename, exc)
            return None
    root = config.EXPECTED_DIR.resolve()
    path = (root / f"{display_filename(filename)}.json").resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    try:
        return ExtractedDocument.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        logger.error("Fixture fallback %s could not be loaded: %s", path.name, exc)
        return None


def _check_document(doc: ExtractedDocument) -> None:
    try:
        start = date.fromisoformat(doc.period_start)
        end = date.fromisoformat(doc.period_end)
    except (TypeError, ValueError) as exc:
        raise EvidenceError(
            "The dates on this document could not be read. Please try a clearer copy."
        ) from exc
    if start > end:
        raise EvidenceError(
            "The dates on this document do not make sense (it ends before it starts)."
        )


def _read(file: dict, hint: Optional[str]) -> tuple[ExtractedDocument, TamperResult, bool]:
    """Extract (with fixture fallback) and run the tamper support check."""
    used_fallback = False
    try:
        doc = extraction.extract_document(file, hint)
    except ExtractionError as exc:
        doc = _load_fallback(file["filename"])
        if doc is None:
            logger.warning("Extraction failed for %s and there is no fallback: %s", file["filename"], exc)
            raise EvidenceError(MSG_UNREADABLE) from exc
        used_fallback = True
        logger.info(
            "Extraction failed for %s (%s); the fixture fallback was used", file["filename"], exc
        )
    if not isinstance(doc, ExtractedDocument):
        doc = ExtractedDocument.model_validate(doc)
    _check_document(doc)
    result = tamper.check_tamper(file, hint, doc)
    if not isinstance(result, TamperResult):
        result = TamperResult.model_validate(result)
    return doc, result, used_fallback


# --- Step 2: save what was read ----------------------------------------------


def _store(
    session: Session,
    evidence: db.Evidence,
    doc: ExtractedDocument,
    tamper_result: TamperResult,
    used_fallback: bool,
) -> None:
    """Save credits or the income line, the extracted document and the tamper result."""
    evidence.document_kind = doc.document_kind
    evidence.source_name = doc.source_name
    evidence.period_start = doc.period_start
    evidence.period_end = doc.period_end
    evidence.stated_total_thb = doc.stated_total_thb
    evidence.extracted = doc.model_dump()
    evidence.used_fallback = used_fallback
    evidence.tamper_score = tamper_result.score
    evidence.tamper_notes = list(tamper_result.signals)
    evidence.tamper_flags = list(matching.ordered_flags(tamper_result.flags))

    if doc.document_kind == "bank_statement":
        evidence.source_type = BANK_SOURCE_TYPE
        for item in doc.lines:
            try:
                credit_date = date.fromisoformat(item.date).isoformat()
            except (TypeError, ValueError):
                logger.warning(
                    "Evidence %s: bank credit %r has an unreadable date and was skipped",
                    evidence.id,
                    item.line_ref or item.label,
                )
                continue
            if item.amount_thb <= 0:
                logger.warning(
                    "Evidence %s: bank line %r is not a credit and was skipped",
                    evidence.id,
                    item.line_ref or item.label,
                )
                continue
            session.add(
                db.Credit(
                    id=db.new_id("cr"),
                    evidence_id=evidence.id,
                    date=credit_date,
                    amount_thb=item.amount_thb,
                    account_name=doc.source_name,
                    page_ref=item.page_ref,
                    line_ref=item.line_ref,
                    description=item.label,
                )
            )
    else:
        evidence.source_type = PLATFORM_SOURCE_TYPE
        amount = doc.stated_total_thb
        if amount is None:
            amount = sum(item.amount_thb for item in doc.lines)
        if amount <= 0:
            raise EvidenceError("No earnings total could be read from this file.")
        confidence = min((item.confidence for item in doc.lines), default=None)
        session.add(
            db.IncomeLine(
                id=db.new_id("ln"),
                worker_id=evidence.worker_id,
                evidence_id=evidence.id,
                label=f"{doc.source_name} payouts",
                amount_thb=amount,
                earned_on=doc.period_end,
                page_ref=1,
                line_ref="total",
                extraction_confidence=confidence,
                tier=matching.default_tier(PLATFORM_SOURCE_TYPE),
                counted=True,
                flags=[],
                edited_by_worker=False,
                source_type=PLATFORM_SOURCE_TYPE,
                source_name=doc.source_name,
                period_start=doc.period_start,
                period_end=doc.period_end,
                created_at=clock.now_iso(session),
            )
        )
    session.flush()


# --- The background task ------------------------------------------------------


def _mark_failed(evidence_id: str, message: str) -> None:
    try:
        with db.session_scope() as session:
            evidence = session.get(db.Evidence, evidence_id)
            if evidence is None:
                logger.error("Evidence %s disappeared before it could be marked failed", evidence_id)
                return
            evidence.status = "failed"
            evidence.error = message
    except Exception:  # noqa: BLE001 - nothing more can be done than report it
        logger.exception("Evidence %s could not be marked failed", evidence_id)


def _notify(session: Session, evidence: db.Evidence) -> None:
    for listener in list(listeners):
        try:
            with session.begin_nested():  # a failing listener loses only its own writes
                listener(session, evidence)
        except Exception:  # noqa: BLE001 - a listener must never break the pipeline
            logger.exception(
                "Pipeline listener %s failed for evidence %s",
                getattr(listener, "__name__", listener),
                evidence.id,
            )


def process_evidence(evidence_id: str) -> None:
    """Run the pipeline for one evidence row. Opens its own sessions (background task)."""
    try:
        with db.session_scope() as session:
            evidence = session.get(db.Evidence, evidence_id)
            if evidence is None:
                logger.error("Evidence %s was not found, so it was not processed", evidence_id)
                return
            if evidence.status != "processing":
                logger.warning(
                    "Evidence %s is already %s, so it was not processed again",
                    evidence_id,
                    evidence.status,
                )
                return
            file = _file_dict(evidence)
            hint = evidence.source_type

        # Reading the file can be slow, so no database transaction is open here.
        doc, tamper_result, used_fallback = _read(file, hint)

        with _write_lock, db.session_scope() as session:
            evidence = session.get(db.Evidence, evidence_id)
            if evidence is None:
                logger.warning("Evidence %s was removed while it was being read", evidence_id)
                return
            if evidence.status != "processing":
                # Checked again under the lock: two runs for the same file must
                # never both store its lines.
                logger.warning("Evidence %s was already %s, so it was not stored twice", evidence_id, evidence.status)
                return
            _store(session, evidence, doc, tamper_result, used_fallback)
            matching.run_verification(session, evidence.worker_id)
            evidence.status = "done"
            evidence.error = None
    except EvidenceError as exc:
        _mark_failed(evidence_id, str(exc))
    except Exception:  # noqa: BLE001 - a row must never be left `processing`
        logger.exception("Evidence %s failed unexpectedly", evidence_id)
        _mark_failed(evidence_id, MSG_UNEXPECTED)

    try:
        with db.session_scope() as session:
            evidence = session.get(db.Evidence, evidence_id)
            if evidence is not None:
                _notify(session, evidence)
    except Exception:  # noqa: BLE001 - notifications must never break the pipeline
        logger.exception("Listeners for evidence %s could not be run", evidence_id)


# --- Lines that do not come from a document -----------------------------------


def add_income_line(
    session: Session,
    *,
    label: str,
    amount_thb: int,
    earned_on: str,
    source_type: str,
    source_name: str,
    raw_text: Optional[str] = None,
    period_start: Optional[str] = None,
    period_end: Optional[str] = None,
    worker_id: str = DEMO_WORKER_ID,
    rerun: bool = True,
) -> db.IncomeLine:
    """Add a self-declared, PromptPay or check-in line. Its tier is set by `run_verification`."""
    if source_type not in matching.DIRECT_TIERS:
        raise ValidationError(
            "source_type must be one of: " + ", ".join(sorted(matching.DIRECT_TIERS)) + "."
        )
    line = db.IncomeLine(
        id=db.new_id("ln"),
        worker_id=worker_id,
        evidence_id=None,
        label=clean_label(label),
        amount_thb=clean_amount(amount_thb),
        earned_on=clean_date(earned_on, "earning date"),
        tier=matching.default_tier(source_type),
        counted=True,
        flags=[],
        edited_by_worker=False,
        source_type=source_type,
        source_name=(source_name or "").strip() or source_type,
        period_start=clean_date(period_start, "period start") if period_start else None,
        period_end=clean_date(period_end, "period end") if period_end else None,
        raw_text=raw_text,
        created_at=clock.now_iso(session),
    )
    session.add(line)
    session.flush()
    if rerun:
        matching.run_verification(session, worker_id)
    return line


def add_self_declared(
    session: Session,
    *,
    label: str,
    amount_thb: int,
    month: str,
    raw_text: Optional[str] = None,
    worker_id: str = DEMO_WORKER_ID,
    rerun: bool = True,
) -> db.IncomeLine:
    """A self-declared line for a whole month (`earned_on` is the last day of the month)."""
    start, end = month_bounds(month)
    return add_income_line(
        session,
        label=label,
        amount_thb=amount_thb,
        earned_on=end,
        source_type="self_declared",
        source_name=SELF_DECLARED_NAME,
        raw_text=raw_text,
        period_start=start,
        period_end=end,
        worker_id=worker_id,
        rerun=rerun,
    )


# --- The synthetic demo set ---------------------------------------------------


def load_synthetic_set(
    session: Session, *, worker_id: str = DEMO_WORKER_ID, notify: bool = False
) -> dict:
    """Ingest the ten synthetic evidence files and the self-declared Tutoring line.

    Runs in the caller's session, synchronously. A file that is not on disk yet is
    ingested with empty bytes, so it relies on the fixture fallback. Listeners are
    only called when `notify` is true. Returns counts.
    """
    # Which files to load, and which hand-entered lines to add, come from
    # mock_data.json. The built-in lists are only a fallback if it is missing.
    from lib import mockdata

    files: tuple[str, ...] = SYNTHETIC_FILES
    self_declared: list[dict] = [SYNTHETIC_SELF_DECLARED]
    try:
        files = tuple(mockdata.demo_files()) or SYNTHETIC_FILES
        self_declared = [
            {"label": row["label"], "amount_thb": row["amount_thb"], "month": row["month"]}
            for row in mockdata.items("self_declared_lines")
        ] or self_declared
    except (mockdata.MockDataError, KeyError) as exc:
        logger.warning("Using the built-in sample list because the mock data file could not be used: %s", exc)

    ingested: list[db.Evidence] = []
    for name in files:
        path = config.SYNTHETIC_DIR / name
        data = path.read_bytes() if path.is_file() else b""
        if not data:
            logger.info("Synthetic file %s is not on disk; relying on the fixture fallback", name)
        evidence = create_evidence(
            session,
            filename=name,
            data=data,
            mime=sniff_mime(name, data),
            worker_id=worker_id,
        )
        try:
            file = _file_dict(evidence)
            doc, tamper_result, used_fallback = _read(file, evidence.source_type)
            with session.begin_nested():  # a failed file leaves nothing half-saved
                _store(session, evidence, doc, tamper_result, used_fallback)
            evidence.status = "done"
            evidence.error = None
        except EvidenceError as exc:
            evidence.status = "failed"
            evidence.error = str(exc)
        except Exception:  # noqa: BLE001 - a row must never be left `processing`
            logger.exception("Synthetic file %s failed unexpectedly", name)
            evidence.status = "failed"
            evidence.error = MSG_UNEXPECTED
        session.flush()
        ingested.append(evidence)

    for row in self_declared:
        add_self_declared(session, worker_id=worker_id, rerun=False, **row)
    matching.run_verification(session, worker_id)

    if notify:
        for evidence in ingested:
            _notify(session, evidence)

    evidence_ids = [e.id for e in ingested]
    return {
        "evidence": len(ingested),
        "lines": session.query(db.IncomeLine).filter_by(worker_id=worker_id).count(),
        "credits": session.query(db.Credit)
        .filter(db.Credit.evidence_id.in_(evidence_ids))
        .count(),
        "failed": sum(1 for e in ingested if e.status == "failed"),
        "used_fallback": sum(1 for e in ingested if e.used_fallback),
    }
