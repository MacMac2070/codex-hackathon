"""Passport summary text.

Two or three plain sentences in Thai and English that say how steady the income
is and how much of it is verified. Fixed templates come first and work with no
key. With a key the model may smooth the wording, but plain code checks the
result: every number in the text must appear in the input. If the check fails
there is one retry, then the template is used.

The number check and the model polish step are shared with `lib/nudge_text.py`.
"""
from __future__ import annotations

import json
import logging
import re
import time
from decimal import Decimal, InvalidOperation
from typing import Iterable, Optional

from lib import config, llm

logger = logging.getLogger(__name__)

# --- number check --------------------------------------------------------------

_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
# 18,000 or 18000 or 16.5; a comma only counts inside a number when it groups thousands.
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")


def _canonical(token) -> Optional[str]:
    try:
        number = Decimal(str(token).replace(",", ""))
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    if number == number.to_integral_value():
        return str(int(number))
    return format(number.normalize(), "f")


def numbers_in_text(text: str) -> list[str]:
    """Every number written in `text`, in a canonical form ('18,000' -> '18000', '๓' -> '3')."""
    found = (_canonical(token) for token in _NUMBER.findall(str(text).translate(_THAI_DIGITS)))
    return [number for number in found if number is not None]


def allowed_numbers(data) -> set[str]:
    """Every number present in the input data.

    Numeric values count, numbers written inside strings count (dates, times,
    labels), and a share between 0 and 1 also counts as its percentage
    (0.81 allows 81).
    """
    allowed: set[str] = set()

    def walk(value) -> None:
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, (int, float)):
            canonical = _canonical(repr(value))
            if canonical is not None:
                allowed.add(canonical)
            if isinstance(value, float) and 0 <= value <= 1:
                percent = Decimal(repr(value)) * 100
                for places in (Decimal(1), Decimal("0.1")):
                    canonical = _canonical(percent.quantize(places))
                    if canonical is not None:
                        allowed.add(canonical)
        elif isinstance(value, str):
            allowed.update(numbers_in_text(value))
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                walk(item)

    walk(data)
    return allowed


def unsupported_numbers(text: str, data) -> list[str]:
    """Numbers that appear in `text` but nowhere in `data`. Empty means the text is safe."""
    allowed = allowed_numbers(data)
    return [number for number in numbers_in_text(text) if number not in allowed]


# --- model polish (shared) -------------------------------------------------------

_THAI_CHAR = re.compile(r"[ก-ฮ]")
_CACHE: dict[str, tuple[Optional[float], dict]] = {}
_CACHE_LIMIT = 256
_FAILURE_TTL_SECONDS = 300
_POLISH_TIMEOUT = 12


def _problem_with(reply, template: dict, data, banned: Iterable[str]) -> Optional[str]:
    if not isinstance(reply, dict):
        return "the reply was not a JSON object"
    for lang in ("th", "en"):
        text = reply.get(lang)
        if not isinstance(text, str) or not text.strip():
            return f"'{lang}' is missing or empty"
        if len(text) > max(320, 2 * len(template[lang])):
            return f"'{lang}' is too long"
        extra = unsupported_numbers(text, data)
        if extra:
            return f"'{lang}' contains numbers that are not in the data: {', '.join(extra)}"
        missing = [n for n in numbers_in_text(template[lang]) if n not in numbers_in_text(text)]
        if missing:
            return f"'{lang}' dropped numbers from the draft: {', '.join(missing)}"
        lowered = text.lower()
        for term in banned:
            if term.lower() in lowered and term.lower() not in template[lang].lower():
                return f"'{lang}' mentions '{term}', which is not allowed"
    if not _THAI_CHAR.search(reply["th"]):
        return "'th' is not written in Thai"
    return None


def polish_with_model(template: dict, data, prompt_name: str, *, banned: Iterable[str] = (), extra: Optional[dict] = None) -> dict:
    """Let the model smooth a template's wording, if a key is set and the result passes the checks.

    Returns the template unchanged when there is no key, when the model fails,
    or when its text fails the number check twice. Results are cached, so a page
    that asks for the same text again does not call the model again.
    """
    # Off unless asked for: the fixed templates are instant and identical every
    # time, while a model call here would run while a database transaction is open.
    if not config.llm_enabled() or not config.LLM_POLISH_TEXT:
        return template
    payload = {**(extra or {}), "data": data, "draft": template}
    request = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    cache_key = f"{prompt_name}|{config.OPENAI_MODEL}|{request}"
    cached = _CACHE.get(cache_key)
    if cached and (cached[0] is None or cached[0] > time.monotonic()):
        return cached[1]

    result = template
    expires: Optional[float] = time.monotonic() + _FAILURE_TTL_SECONDS
    try:
        system = (config.PROMPTS_DIR / prompt_name).read_text(encoding="utf-8")
        problem: Optional[str] = None
        for attempt in (1, 2):
            prompt = request
            if problem:
                prompt += f"\n\nYour previous reply was rejected: {problem}. Reply again and fix that."
            reply = llm.complete_json(prompt, system=system, timeout=_POLISH_TIMEOUT)
            problem = _problem_with(reply, template, data, banned)
            if problem is None:
                result = {"th": reply["th"].strip(), "en": reply["en"].strip()}
                expires = None
                break
            logger.warning("polished text rejected (attempt %d, %s): %s", attempt, prompt_name, problem)
        else:
            logger.warning("using the fixed template for %s after two rejected replies", prompt_name)
    except (llm.LLMError, OSError) as exc:
        logger.warning("model polish skipped for %s, using the fixed template: %s", prompt_name, exc)

    if len(_CACHE) >= _CACHE_LIMIT:
        _CACHE.clear()
    _CACHE[cache_key] = (expires, result)
    return result


# --- summary templates -----------------------------------------------------------

EMPTY_STATE = {
    "th": "ยังไม่มีข้อมูลรายได้ ส่งสลิป ภาพหน้าจอรายได้ หรือรายการเดินบัญชีมาได้เลย แล้วสรุปจะปรากฏที่นี่",
    "en": "No income is on record yet. Send a payment slip, an earnings screenshot or a bank statement and your summary will appear here.",
}


def _int(value, default: int = 0) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def _percent(share) -> int:
    """0.81 -> 81, by the same rounding the number check allows."""
    try:
        return int((Decimal(repr(float(share))) * 100).quantize(Decimal(1)))
    except (TypeError, ValueError, InvalidOperation):
        return 0


def summary_template(data: dict) -> dict:
    """The fixed-wording summary. Uses only numbers that are in `data`."""
    summary = (data or {}).get("summary") or {}
    months = _int(summary.get("months_covered"))
    if months <= 0:
        return dict(EMPTY_STATE)

    avg = f"{_int(summary.get('avg_monthly_income_thb')):,}"
    low = f"{_int(summary.get('min_month_thb')):,}"
    high = f"{_int(summary.get('max_month_thb')):,}"
    stable = _int(summary.get("stable_months"))
    pct = _percent(summary.get("verified_share", 0))
    flagged = _int(summary.get("flagged_count"))

    if months == 1:
        th = [f"มีข้อมูลรายได้ {months} เดือน รวม {avg} บาท"]
        en = [f"There is {months} month of income on record so far, {avg} baht in total."]
    elif stable >= months:
        th = [f"รายได้สม่ำเสมอตลอด {months} เดือน เฉลี่ยเดือนละ {avg} บาท"]
        en = [f"Steady income across {months} months, averaging {avg} baht a month."]
    elif stable * 3 >= months * 2:
        th = [f"รายได้ค่อนข้างสม่ำเสมอ โดย {stable} จาก {months} เดือนอยู่ใกล้ระดับปกติ เฉลี่ยเดือนละ {avg} บาท"]
        en = [
            f"Income is fairly steady: {stable} of {months} months were close to the usual level, "
            f"averaging {avg} baht a month."
        ]
    else:
        th = [f"รายได้แต่ละเดือนต่างกันพอสมควร อยู่ระหว่าง {low} ถึง {high} บาท เฉลี่ยเดือนละ {avg} บาท"]
        en = [f"Income varies from month to month, between {low} and {high} baht, averaging {avg} baht a month."]

    if pct <= 0:
        th.append("ยังไม่มีส่วนที่ยืนยันด้วยข้อมูลการรับเงิน")
        en.append("None of it is verified by payment records yet.")
    else:
        th.append(f"ยืนยันด้วยข้อมูลการรับเงินแล้ว {pct}%")
        en.append(f"{pct}% is verified by payment records.")

    if flagged > 0:
        th.append(f"มี {flagged} รายการที่อาจมีข้อสังเกต จึงยังไม่นับรวม")
        en.append(
            f"{flagged} item has a possible issue and is not counted."
            if flagged == 1
            else f"{flagged} items have a possible issue and are not counted."
        )
    return {"th": " ".join(th), "en": " ".join(en)}


def generate_summary(data: dict) -> dict:
    """`data` is `{"summary": {...numbers...}, "months": [...]}`. Returns `{"th", "en"}`.

    Two or three plain sentences from the structured data only; no new numbers.
    """
    template = summary_template(data)
    summary = (data or {}).get("summary") or {}
    if _int(summary.get("months_covered")) <= 0:
        return template  # the empty state is fixed wording
    # Only the numbers go to the model: no names, no line labels.
    model_data = {
        "summary": {k: v for k, v in summary.items() if k != "summary_text"},
        "months": (data or {}).get("months") or [],
    }
    return polish_with_model(template, model_data, "passport_text.md")
