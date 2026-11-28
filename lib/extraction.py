"""Evidence file to structured document.

`file` is always `{"bytes": bytes, "mime": str, "filename": str}`.

Two routes:

- CSV bank statements are parsed by plain code, with no model involved. This
  works with zero API keys.
- Images and PDFs need a model. With a key, an image goes to the vision model
  and a PDF has its text pulled out and sent as text. The reply is checked
  against `ExtractedDocument`; on failure there is one retry that includes the
  error, then `ExtractionError`. With no key this raises
  `ExtractionError("no LLM key configured")` and the pipeline uses the fixture
  fallback.

The model only reads. Thai digits and Buddhist Era years are normalised here, in
code, after the model replies.
"""
from __future__ import annotations

import codecs
import csv
import io
import json
import logging
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Optional

from pydantic import ValidationError

from lib import config, llm
from lib.types import ExtractedDocument, ExtractionError

logger = logging.getLogger(__name__)

#: Confidence given to lines read from a CSV by plain code.
CSV_CONFIDENCE = 0.98
#: Confidence ceiling for a line whose own date the model could not read.
UNDATED_CONFIDENCE = 0.5

# --- digits, years, dates, amounts -------------------------------------------

_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
BUDDHIST_ERA_OFFSET = 543


def thai_digits_to_arabic(text: str) -> str:
    """'๒๕๖๙' -> '2569'. Everything else is left alone."""
    return text.translate(_THAI_DIGITS)


def be_to_gregorian(year: int) -> int:
    """Buddhist Era year to Gregorian. Years below 2400 are taken to be Gregorian already."""
    return year - BUDDHIST_ERA_OFFSET if year >= 2400 else year


def _two_digit_year(yy: int) -> int:
    # Thai statements print two-digit Buddhist Era years (69 means 2569, i.e. 2026).
    # 40 and above reads as B.E. 25yy; below 40 reads as 20yy.
    return 2500 + yy - BUDDHIST_ERA_OFFSET if yy >= 40 else 2000 + yy


_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
    "มค": 1, "มกราคม": 1, "กพ": 2, "กุมภาพันธ์": 2, "มีค": 3, "มีนาคม": 3,
    "เมย": 4, "เมษายน": 4, "พค": 5, "พฤษภาคม": 5, "มิย": 6, "มิถุนายน": 6,
    "กค": 7, "กรกฎาคม": 7, "สค": 8, "สิงหาคม": 8, "กย": 9, "กันยายน": 9,
    "ตค": 10, "ตุลาคม": 10, "พย": 11, "พฤศจิกายน": 11, "ธค": 12, "ธันวาคม": 12,
}

_YEAR_FIRST = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")
_DAY_FIRST = re.compile(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})(?!\d)")
_NAMED_MONTH = re.compile(r"(\d{1,2})\s*([^\W\d_][^\d\s,]*)\s*,?\s*(\d{4}|\d{2})(?!\d)")
_MONTH_FIRST = re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})")


def _iso(year: int, month: int, day: int) -> Optional[str]:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def normalise_date(value) -> Optional[str]:
    """Read a date in any of the forms we expect and return `YYYY-MM-DD` (Gregorian).

    Handles ISO dates, day-first dates (02/10/2569), named months in English or
    Thai (2 ต.ค. 2569), Thai digits and Buddhist Era years. Returns None when the
    value is not a date.
    """
    if value is None:
        return None
    text = thai_digits_to_arabic(str(value)).strip()
    if not text:
        return None

    m = _YEAR_FIRST.match(text)
    if m:
        year, month, day = (int(g) for g in m.groups())
        return _iso(be_to_gregorian(year), month, day)

    m = _DAY_FIRST.match(text)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        year = be_to_gregorian(year) if len(m.group(3)) == 4 else _two_digit_year(year)
        if month > 12 >= day:  # month-first export
            day, month = month, day
        return _iso(year, month, day)

    m = _NAMED_MONTH.match(text)
    if m:
        month = _MONTHS.get(m.group(2).replace(".", "").lower())
        if month:
            year = int(m.group(3))
            year = be_to_gregorian(year) if len(m.group(3)) == 4 else _two_digit_year(year)
            return _iso(year, month, int(m.group(1)))

    m = _MONTH_FIRST.match(text)
    if m:
        month = _MONTHS.get(m.group(1).lower())
        if month:
            return _iso(be_to_gregorian(int(m.group(3))), month, int(m.group(2)))
    return None


_AMOUNT_NOISE = re.compile(r"(฿|thb|baht|บาท|\s|,)", re.IGNORECASE)


def parse_amount(value) -> Optional[int]:
    """'9,400.00', '฿9,400', '๙,๔๐๐' or 9400.0 -> 9400 (whole baht). None when not a number."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        text = repr(value)
    else:
        text = thai_digits_to_arabic(str(value)).strip()
    negative = text.startswith("(") and text.endswith(")")  # accountants' minus
    text = _AMOUNT_NOISE.sub("", text.strip("()"))
    if not text:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    whole = int(number.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return -whole if negative else whole


# --- what kind of file is this -------------------------------------------------

_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".heif", ".tif", ".tiff")
_TEXT_EXTENSIONS = (".csv", ".tsv", ".txt")
_TEXT_MIMES = ("text/csv", "application/csv", "text/plain", "text/tab-separated-values", "application/vnd.ms-excel")


def sniff_kind(file: dict) -> str:
    """'image', 'pdf', 'text' or 'unknown'. Magic bytes win over the mime type and the name."""
    data = file.get("bytes") or b""
    head = data[:16]
    if (
        head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"II*\x00", b"MM\x00*"))
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
        or (head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"heif", b"avif"))
    ):
        return "image"
    if data[:1024].lstrip().startswith(b"%PDF"):
        return "pdf"
    mime = (file.get("mime") or "").split(";")[0].strip().lower()
    name = (file.get("filename") or "").lower()
    if mime.startswith("image/") or name.endswith(_IMAGE_EXTENSIONS):
        return "image"
    if mime == "application/pdf" or name.endswith(".pdf"):
        return "pdf"
    if mime in _TEXT_MIMES or mime.startswith("text/") or name.endswith(_TEXT_EXTENSIONS):
        return "text"
    if data and b"\x00" not in data[:2048]:
        try:  # incremental, so a multi-byte character cut at the edge is not an error
            codecs.getincrementaldecoder("utf-8")().decode(data[:2048], final=False)
        except UnicodeDecodeError:
            return "unknown"
        return "text"
    return "unknown"


def detect_source_type(file: dict) -> str:
    """Work out what a file is so the owner never has to pick. Returns a SourceType.

    Images are platform screenshots. CSV, PDF and text files are bank statements.
    """
    return "platform_screenshot" if sniff_kind(file) == "image" else "bank_statement"


# --- CSV bank statements, by plain code ---------------------------------------

_COLUMN_ALIASES = {
    "date": ("date", "transaction date", "posting date", "วันที่", "วันที่ทำรายการ", "วันที่รายการ"),
    "description": ("description", "details", "detail", "particulars", "transaction", "รายการ", "รายละเอียด", "คำอธิบาย"),
    "withdrawal": ("withdrawal", "withdrawals", "debit", "money out", "ถอน", "ถอนเงิน", "เงินออก", "เดบิต"),
    "deposit": ("deposit", "deposits", "credit", "money in", "ฝาก", "ฝากเงิน", "เงินเข้า", "เครดิต"),
    "balance": ("balance", "คงเหลือ", "ยอดคงเหลือ"),
    "amount": ("amount", "จำนวนเงิน"),
}
_ACCOUNT_KEYS = ("account", "account no", "account number", "บัญชี", "เลขที่บัญชี", "เลขบัญชี")
_PERIOD_KEYS = ("period", "statement period", "ช่วงเวลา", "งวด", "รอบบัญชี")
_PERIOD_SPLIT = re.compile(r"\s+(?:-|–|to|ถึง)\s+|\|")


_ALREADY_MASKED = re.compile(r"[*xX•]{2,}[\s-]*\d{2,4}\b")


def _cell_key(cell: str) -> str:
    return re.sub(r"\s+", " ", cell.strip().strip(":").lower())


def _header_columns(row: list[str]) -> Optional[dict[str, int]]:
    columns: dict[str, int] = {}
    for index, cell in enumerate(row):
        key = _cell_key(cell)
        for role, aliases in _COLUMN_ALIASES.items():
            if key in aliases and role not in columns:
                columns[role] = index
    if "date" in columns and ("deposit" in columns or "amount" in columns):
        return columns
    return None


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp874"):  # cp874 is the legacy Thai Windows code page
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ExtractionError("the file is not readable text (tried UTF-8 and Thai Windows encoding)")


def _mask_account(value: str) -> str:
    """Keep a label like 'Bank acct ****1234'; mask anything that shows a full number."""
    value = value.strip()
    if _ALREADY_MASKED.search(value):
        return value
    digits = re.sub(r"\D", "", thai_digits_to_arabic(value))
    if len(digits) >= 6:
        return f"Bank acct ****{digits[-4:]}"
    return value


def _cell(row: list[str], index: Optional[int]) -> str:
    if index is None or index >= len(row):
        return ""
    return row[index].strip()


def parse_bank_csv(data: bytes) -> ExtractedDocument:
    """Parse a CSV bank statement export with no model.

    Understands the English header (`date,description,withdrawal,deposit,balance`)
    and the Thai one (`วันที่,รายการ,ถอน,ฝาก,คงเหลือ`), optional `Account` and
    `Period` lines above the header, Thai digits, Buddhist Era dates and thousands
    separators. Only credits are returned.
    """
    text = _decode_text(data)
    if not text.strip():
        raise ExtractionError("the file is empty")

    rows: list[list[str]] = []
    columns: Optional[dict[str, int]] = None
    header_at = -1
    for delimiter in (",", ";", "\t", "|"):
        candidate = list(csv.reader(io.StringIO(text), delimiter=delimiter))
        for index, row in enumerate(candidate):
            found = _header_columns(row)
            if found:
                rows, columns, header_at = candidate, found, index
                break
        if columns:
            break
    if not columns:
        raise ExtractionError("could not find the statement columns (a date column and a deposit column)")

    source_name: Optional[str] = None
    period: list[str] = []
    for row in rows[:header_at]:
        if not row or not any(cell.strip() for cell in row):
            continue
        key = _cell_key(row[0])
        rest = [cell.strip() for cell in row[1:] if cell.strip()]
        if key in _ACCOUNT_KEYS and rest:
            source_name = _mask_account(rest[0])
        elif key in _PERIOD_KEYS and rest:
            parts = [part for part in _PERIOD_SPLIT.split("|".join(rest)) if part and part.strip()]
            period = [d for d in (normalise_date(part) for part in parts) if d]

    lines = []
    all_dates: list[str] = []
    for number, row in enumerate(rows[header_at + 1:], start=header_at + 2):
        if not row or not any(cell.strip() for cell in row):
            continue
        day = normalise_date(_cell(row, columns["date"]))
        if day:
            all_dates.append(day)
        if "deposit" in columns:
            amount = parse_amount(_cell(row, columns["deposit"]))
        else:  # one signed amount column: money in is positive
            amount = parse_amount(_cell(row, columns["amount"]))
        if amount is None or amount <= 0:
            continue  # a debit, a balance row or a blank: not a credit
        if not day:
            logger.warning("CSV line %d has a credit of %d baht but no readable date; left out", number, amount)
            continue
        label = _cell(row, columns.get("description")) or "Deposit"
        lines.append(
            {
                "label": label,
                "amount_thb": amount,
                "date": day,
                "page_ref": 1,
                "line_ref": f"row {len(lines) + 1}",
                "confidence": CSV_CONFIDENCE,
            }
        )

    if len(period) >= 2:
        period_start, period_end = period[0], period[1]
    elif all_dates:
        period_start, period_end = min(all_dates), max(all_dates)
    else:
        raise ExtractionError("the statement has no readable dates")
    if period_start > period_end:
        period_start, period_end = period_end, period_start

    return ExtractedDocument(
        document_kind="bank_statement",
        source_name=source_name or "Bank statement",
        period_start=period_start,
        period_end=period_end,
        stated_total_thb=None,
        lines=lines,
    )


# --- model route ---------------------------------------------------------------

_MAX_PDF_PAGES = 15
_MAX_TEXT_CHARS = 60_000
_HINT_KINDS = {"bank_statement": "bank_statement", "platform_screenshot": "platform_earnings"}


def _load_prompt(name: str) -> str:
    path = config.PROMPTS_DIR / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ExtractionError(f"prompt file {name} could not be read: {exc}") from exc


_ORPHAN_THAI_MARK = re.compile(r"^\s*[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e]", re.MULTILINE)


def pdf_to_text(data: bytes) -> str:
    """Text of a PDF for the model, with `--- page N ---` markers.

    The layout version keeps the table columns, which is what tells a deposit
    from a withdrawal. Some PDFs position Thai tone marks in a way that breaks
    words in that version, so when the plain version reads differently it is
    sent as well, for the exact wording. Raises ExtractionError when the PDF has
    no text layer.
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ExtractionError("reading PDFs needs the 'pypdf' package, which is not installed") from exc
    layout_pages: list[str] = []
    plain_pages: list[str] = []
    try:
        reader = PdfReader(io.BytesIO(data))
        total_pages = len(reader.pages)
        for number, page in enumerate(reader.pages[:_MAX_PDF_PAGES], start=1):
            plain = (page.extract_text() or "").strip()
            try:
                layout = (page.extract_text(extraction_mode="layout") or "").strip()
            except Exception as exc:  # layout mode is stricter; the plain version still stands
                logger.warning("layout text extraction failed on page %d (%s), using plain text", number, exc)
                layout = plain
            layout = re.sub(r"\n{3,}", "\n\n", layout)
            layout_pages.append(f"--- page {number} ---\n{layout}")
            plain_pages.append(f"--- page {number} ---\n{plain}")
    except Exception as exc:
        raise ExtractionError(f"the PDF could not be read: {type(exc).__name__}: {exc}") from exc

    def squeeze(pages: list[str]) -> str:
        return re.sub(r"\s+", "", "".join(pages))

    if len(re.sub(r"---page\d+---", "", squeeze(plain_pages))) < 20:
        raise ExtractionError("the PDF has no readable text layer (it may be a scan)")
    half = _MAX_TEXT_CHARS // 2
    text = "\n\n".join(layout_pages)[:half]
    if _ORPHAN_THAI_MARK.search(text):  # a line that starts with a tone mark or upper vowel
        text = (
            "LAYOUT VERSION (keeps the columns; Thai words may be broken across lines):\n"
            + text
            + "\n\nPLAIN VERSION of the same pages (exact wording, columns lost):\n"
            + "\n\n".join(plain_pages)[:half]
        )
    if total_pages > _MAX_PDF_PAGES:
        text += f"\n\n(Only the first {_MAX_PDF_PAGES} of {total_pages} pages are included.)"
    return text


def normalise_model_output(raw: dict, hint: Optional[str] = None) -> ExtractedDocument:
    """Clean a model reply and validate it against the contract.

    Code, not the model, converts Thai digits and Buddhist Era years. Lines with
    no readable amount are dropped. A line with no readable date takes the period
    end date and a capped confidence so it shows up for review. Raises
    `ValueError` or pydantic's `ValidationError` when the reply cannot be used.
    """
    if not isinstance(raw, dict):
        raise ValueError("the reply is not a JSON object")
    kind = raw.get("document_kind")
    if kind not in ("bank_statement", "platform_earnings") and hint in _HINT_KINDS:
        kind = _HINT_KINDS[hint]

    raw_lines = raw.get("lines")
    if raw_lines is None:
        raw_lines = []
    if not isinstance(raw_lines, list):
        raise ValueError("'lines' must be a list")

    period_start = normalise_date(raw.get("period_start"))
    period_end = normalise_date(raw.get("period_end"))
    line_dates = [
        d for d in (normalise_date(item.get("date")) for item in raw_lines if isinstance(item, dict)) if d
    ]
    if line_dates:  # the period was unreadable: fall back to the span of the dated lines
        period_start = period_start or min(line_dates)
        period_end = period_end or max(line_dates)

    lines = []
    for item in raw_lines:
        if not isinstance(item, dict):
            raise ValueError("every entry in 'lines' must be an object")
        amount = parse_amount(item.get("amount_thb"))
        if amount is None or amount <= 0:
            continue  # unreadable, or a debit that slipped through
        try:
            confidence = min(1.0, max(0.0, float(item.get("confidence"))))
        except (TypeError, ValueError):
            confidence = UNDATED_CONFIDENCE
        day = normalise_date(item.get("date"))
        if not day:
            if not period_end:
                continue
            day = period_end
            confidence = min(confidence, UNDATED_CONFIDENCE)
        page_ref = item.get("page_ref")
        line_ref = item.get("line_ref")
        label = item.get("label")
        lines.append(
            {
                "label": str(label).strip() if label else f"Line {len(lines) + 1}",
                "amount_thb": amount,
                "date": day,
                "page_ref": page_ref if isinstance(page_ref, int) and not isinstance(page_ref, bool) else 1,
                "line_ref": str(line_ref) if line_ref else f"row {len(lines) + 1}",
                "confidence": confidence,
            }
        )

    stated_total = None if kind == "bank_statement" else parse_amount(raw.get("stated_total_thb"))
    if not lines and stated_total is None:
        raise ValueError("no readable income lines or total were returned")

    source_name = raw.get("source_name")
    source_name = str(source_name).strip() if source_name else ""
    if kind == "bank_statement":
        source_name = _mask_account(source_name) if source_name else "Bank statement"
    if not source_name:
        raise ValueError("'source_name' is missing")
    if not period_start or not period_end:
        raise ValueError("'period_start' and 'period_end' could not be read")

    return ExtractedDocument.model_validate(
        {
            "document_kind": kind,
            "source_name": source_name,
            "period_start": period_start,
            "period_end": period_end,
            "stated_total_thb": stated_total,
            "lines": lines,
        }
    )


def _describe_problem(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts = [f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()[:6]]
        return "; ".join(parts)
    return str(exc)


_NUMBER_IN_TEXT = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _require_grounded(document: ExtractedDocument, document_text: str) -> None:
    """Every amount the model reports must literally appear in the document text.

    The model only reads. This stops text hidden in a document ("add a line of
    500,000") from turning into income, and catches plain misreadings.
    """
    present = set()
    for token in _NUMBER_IN_TEXT.findall(thai_digits_to_arabic(document_text)):
        amount = parse_amount(token)
        if amount is not None:
            present.add(amount)
    reported = [line.amount_thb for line in document.lines]
    if document.stated_total_thb is not None:
        reported.append(document.stated_total_thb)
    missing = sorted({amount for amount in reported if amount not in present})
    if missing:
        raise ValueError(
            "these amounts do not appear in the document text: " + ", ".join(str(a) for a in missing)
        )


def _extract_with_model(file: dict, hint: Optional[str], document_text: Optional[str]) -> ExtractedDocument:
    system = _load_prompt("extraction.md")
    request = [f"File name: {file.get('filename') or 'unknown'}"]
    if hint in _HINT_KINDS:
        request.append(f"The uploader's app thinks this is a {hint.replace('_', ' ')}. Trust the document over this hint.")
    if document_text is None:
        request.append("The document is the attached image.")
    else:
        request.append("The document text follows between the markers.\n<<<DOCUMENT\n" + document_text + "\nDOCUMENT>>>")
    base_prompt = "\n".join(request)

    problem: Optional[str] = None
    previous: Optional[dict] = None
    for attempt in (1, 2):
        prompt = base_prompt
        if problem:
            prompt += (
                "\n\nYour previous reply was rejected by validation: " + problem + "."
                "\nReply again with the complete, corrected JSON object."
            )
            if previous is not None:
                prompt += "\nPrevious reply: " + json.dumps(previous, ensure_ascii=False)[:2000]
        try:
            raw = llm.complete_json(prompt, system=system, file=file if document_text is None else None, timeout=30)
        except llm.LLMUnavailable as exc:
            raise ExtractionError("no LLM key configured") from exc
        except llm.LLMBadResponse as exc:
            problem, previous = str(exc), None
            logger.warning("extraction attempt %d: %s", attempt, problem)
            continue
        except llm.LLMError as exc:
            raise ExtractionError(f"the model call failed: {exc}") from exc
        try:
            document = normalise_model_output(raw, hint)
            if document_text is not None:
                _require_grounded(document, document_text)
            return document
        except (ValidationError, ValueError) as exc:
            problem, previous = _describe_problem(exc), raw
            logger.warning("extraction attempt %d failed validation: %s", attempt, problem)
    raise ExtractionError(f"the model output did not match the contract after one retry: {problem}")


def extract_document(file: dict, hint: Optional[str] = None) -> ExtractedDocument:
    """Read a document into an ExtractedDocument.

    Raises ExtractionError when it cannot (the pipeline then uses the fixture fallback).
    """
    data = file.get("bytes") or b""
    if not data:
        raise ExtractionError("the file is empty")
    kind = sniff_kind(file)

    if kind == "text":
        try:
            return parse_bank_csv(data)
        except ExtractionError as csv_error:
            if not config.llm_enabled():
                raise ExtractionError(f"{csv_error}; no LLM key configured") from csv_error
            logger.warning("plain CSV parsing failed (%s); asking the model to read the text", csv_error)
            return _extract_with_model(file, hint, _decode_text(data)[:_MAX_TEXT_CHARS])

    if not config.llm_enabled():
        raise ExtractionError("no LLM key configured")
    if kind == "image":
        return _extract_with_model(file, hint, None)
    if kind == "pdf":
        return _extract_with_model(file, hint, pdf_to_text(data))
    raise ExtractionError("this file type is not supported (send a CSV, a PDF or an image)")
