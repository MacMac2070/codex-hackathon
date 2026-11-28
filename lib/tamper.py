"""Tamper support check.

Independent signals are combined into one 0..1 score, each with a plain-language
reason:

(a) metadata: the file says it was last saved by editing software, or its
    metadata is inconsistent;
(b) arithmetic, when the extracted document is given: the itemised lines do not
    add up to the printed total;
(c) only when an LLM key is set: one vision question on whether the amount area
    looks inconsistent (typeface, spacing, alignment).

Missing metadata is never a penalty: photos and screenshots sent through chat
apps usually have none.

This check raises or lowers confidence. It never proves that a file was changed,
and every reason it gives says so.
"""
from __future__ import annotations

import io
import logging
import re
from datetime import datetime
from typing import Optional

from lib import config, llm
from lib.extraction import sniff_kind
from lib.types import TAMPER_THRESHOLD, ExtractedDocument, TamperResult

logger = logging.getLogger(__name__)

# How much each signal can raise the score on its own. Signals are combined as
# independent evidence: score = 1 - product(1 - weight).
WEIGHT_EDITOR_METADATA = 0.65
WEIGHT_TOTAL_MISMATCH = 0.5
WEIGHT_VISION = 0.5  # multiplied by the model's own confidence
WEIGHT_PDF_EDITOR = 0.4
WEIGHT_CHANGED_LATER = 0.2
WEIGHT_TYPE_MISMATCH = 0.1

NOT_PROOF = "It does not prove the file was changed."

#: Image editors whose name in a file's `Software` field means "re-saved by an
#: editing tool". The last one is the made-up editor used by the synthetic set.
IMAGE_EDITORS = (
    "photoshop", "lightroom", "illustrator", "gimp", "pixelmator", "affinity photo",
    "affinity designer", "paint.net", "paintshop", "corel", "canva", "picsart",
    "snapseed", "photopea", "pixlr", "inkscape", "krita", "facetune", "fotor",
    "befunky", "photoscape", "luminar", "darktable", "capture one", "acdsee",
    "photo editor", "image editor", "example photo editor",
)
PDF_EDITORS = (
    "ilovepdf", "sejda", "pdfescape", "smallpdf", "pdf-xchange editor", "phantompdf",
    "foxit pdf editor", "pdfelement", "nitro pro", "pdf editor", "pdfsam",
    "photoshop", "illustrator", "inkscape", "gimp",
)
_SOFTWARE_KEYS = ("software", "creator tool", "creatortool", "processingsoftware", "xmp:creatortool")
_XMP_TOOL = re.compile(r"(?:CreatorTool|softwareAgent)\s*(?:=\s*\"([^\"]+)\"|>\s*([^<]+)<)")


def _find_editor(value: str, editors: tuple[str, ...]) -> Optional[str]:
    lowered = value.lower()
    for name in editors:
        if name in lowered:
            return value.strip()[:80]
    return None


def _combine(weights: list[float]) -> float:
    remaining = 1.0
    for weight in weights:
        remaining *= 1.0 - max(0.0, min(1.0, weight))
    return round(1.0 - remaining, 2)


def _exif_time(value) -> Optional[datetime]:
    try:
        return datetime.strptime(str(value).strip()[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def _image_metadata_signals(file: dict) -> tuple[list[float], list[str], bool]:
    """Returns (weights, reasons, readable)."""
    from PIL import Image, UnidentifiedImageError

    data = file["bytes"]
    software: list[str] = []
    modified = original = None
    try:
        with Image.open(io.BytesIO(data)) as img:
            actual_format = (img.format or "").upper()
            try:
                img.load()  # PNG text chunks can sit after the image data
            except Exception as exc:
                logger.warning("image data could not be fully decoded: %s", exc)
            for key, value in dict(img.info).items():
                if not isinstance(key, str):
                    continue
                if isinstance(value, bytes):
                    value = value.decode("utf-8", "replace")
                if not isinstance(value, str):
                    continue
                if key.lower() in _SOFTWARE_KEYS:
                    software.append(value)
                elif "xmp" in key.lower():
                    software.extend(a or b for a, b in _XMP_TOOL.findall(value))
            exif = img.getexif()
            if exif:
                for tag in (0x0131, 0x000B):  # Software, ProcessingSoftware
                    if exif.get(tag):
                        software.append(str(exif.get(tag)))
                modified = _exif_time(exif.get(0x0132)) if exif.get(0x0132) else None
                try:
                    taken = exif.get_ifd(0x8769).get(0x9003)
                except Exception as exc:
                    logger.warning("EXIF details could not be read: %s", exc)
                    taken = None
                original = _exif_time(taken) if taken else None
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        logger.warning("image could not be opened for the metadata check: %s", exc)
        return [], [], False

    weights: list[float] = []
    reasons: list[str] = []
    editor = next((found for found in (_find_editor(s, IMAGE_EDITORS) for s in software) if found), None)
    if editor:
        weights.append(WEIGHT_EDITOR_METADATA)
        reasons.append(
            f"The file's metadata says it was last saved by editing software ({editor}). "
            f"This raises the chance that the image was changed after it was captured. {NOT_PROOF}"
        )
    else:
        reasons.append(
            "The metadata shows no sign of editing software. Files sent through chat apps often carry "
            "no metadata at all, so this is not counted for or against the file."
        )

    if modified and original and (modified - original).total_seconds() > 120:
        weights.append(WEIGHT_CHANGED_LATER)
        reasons.append(
            "The metadata is inconsistent: it records a later save time than the capture time. "
            f"This raises doubt a little. {NOT_PROOF}"
        )

    declared = (file.get("mime") or "").split(";")[0].strip().lower()
    name = (file.get("filename") or "").lower()
    families = {"PNG": ("png",), "JPEG": ("jpeg", "jpg"), "MPO": ("jpeg", "jpg"), "WEBP": ("webp",), "GIF": ("gif",)}
    expected = families.get(actual_format)
    if expected:
        declared_other = declared.startswith("image/") and not any(word in declared for word in expected)
        extension = name.rsplit(".", 1)[-1] if "." in name else ""
        named_other = extension in ("png", "jpg", "jpeg", "webp", "gif") and extension not in expected
        if declared_other or named_other:
            weights.append(WEIGHT_TYPE_MISMATCH)
            reasons.append(
                f"The metadata is inconsistent: the file is labelled as one image type but is really {actual_format}. "
                f"This raises doubt a little. {NOT_PROOF}"
            )
    return weights, reasons, True


def _pdf_metadata_signals(data: bytes) -> tuple[list[float], list[str], bool]:
    try:
        from pypdf import PdfReader
    except ImportError:
        return [], ["PDF metadata was not checked because the 'pypdf' package is not installed."], True
    try:
        info = PdfReader(io.BytesIO(data)).metadata or {}
        tools = [str(info.get(key) or "") for key in ("/Producer", "/Creator")]
    except Exception as exc:
        logger.warning("PDF could not be opened for the metadata check: %s", exc)
        return [], [], False
    editor = next((found for found in (_find_editor(t, PDF_EDITORS) for t in tools) if found), None)
    if editor:
        return (
            [WEIGHT_PDF_EDITOR],
            [
                f"The PDF's metadata names an editing tool ({editor}). "
                f"This raises the chance that the document was changed after the bank produced it. {NOT_PROOF}"
            ],
            True,
        )
    return [], ["The PDF's metadata shows no sign of an editing tool. This is not counted for or against the file."], True


def _arithmetic_signal(extracted: ExtractedDocument) -> tuple[list[float], list[str]]:
    total = extracted.stated_total_thb
    if extracted.document_kind != "platform_earnings" or total is None or not extracted.lines:
        return [], []
    items = sum(line.amount_thb for line in extracted.lines)
    allowed_gap = max(2, round(abs(total) * 0.005))  # rounding of satang, nothing more
    if abs(items - total) > allowed_gap:
        return (
            [WEIGHT_TOTAL_MISMATCH],
            [
                f"The itemised lines add up to {items:,} baht but the printed total says {total:,} baht. "
                f"This raises doubt about the total. {NOT_PROOF}"
            ],
        )
    return [], [
        "The itemised lines add up to the printed total. This lowers doubt. It does not prove the file is unchanged."
    ]


def _vision_signal(file: dict) -> tuple[list[float], list[str]]:
    try:
        prompt = (config.PROMPTS_DIR / "tamper.md").read_text(encoding="utf-8")
        reply = llm.complete_json("Look at the attached image and answer.", system=prompt, file=file, timeout=30)
        inconsistent = reply.get("looks_inconsistent") is True
        confidence = max(0.0, min(1.0, float(reply.get("confidence", 0))))
    except (llm.LLMError, OSError, TypeError, ValueError) as exc:
        logger.warning("visual tamper check could not be run: %s", exc)
        return [], [f"The visual check could not be run ({exc}). The other checks still apply."]
    reason = str(reply.get("reason") or "").strip().rstrip(".")[:200]
    if inconsistent and confidence > 0:
        detail = f" ({reason})" if reason else ""
        return (
            [WEIGHT_VISION * confidence],
            [
                f"A visual check found that the amount area looks inconsistent with the rest of the screen{detail}. "
                f"This raises doubt. {NOT_PROOF}"
            ],
        )
    return [], [
        "A visual check found nothing unusual around the amounts. This lowers doubt slightly. "
        "It does not prove the file is unchanged."
    ]


def check_tamper(
    file: dict,
    hint: Optional[str] = None,
    extracted: Optional[ExtractedDocument] = None,
) -> TamperResult:
    """Combine independent signals into a 0..1 score with plain-language reasons.

    A score at or above `TAMPER_THRESHOLD` adds the `possible_edit` flag. The
    score raises or lowers confidence in a file. It is never proof of a change.
    """
    data = (file or {}).get("bytes") or b""
    if not data:
        return TamperResult(
            score=0.0,
            signals=["The file was empty, so it could not be checked. This is not counted for or against it."],
            flags=[],
        )

    kind = sniff_kind(file)
    weights: list[float] = []
    signals: list[str] = []
    readable = True
    if kind == "image":
        w, s, readable = _image_metadata_signals(file)
        weights += w
        signals += s
    elif kind == "pdf":
        w, s, readable = _pdf_metadata_signals(data)
        weights += w
        signals += s
    elif kind == "text":
        signals.append("This file type carries no metadata to check. This is not counted for or against the file.")
    else:
        signals.append("The file type was not recognised, so it could not be checked. This is not counted for or against it.")

    if not readable:
        signals.append("The file could not be read, so its metadata could not be checked. This is not counted for or against it.")

    if extracted is not None:
        w, s = _arithmetic_signal(extracted)
        weights += w
        signals += s

    if kind == "image" and readable and config.llm_enabled():
        w, s = _vision_signal(file)
        weights += w
        signals += s

    score = _combine(weights)
    flags = ["possible_edit"] if score >= TAMPER_THRESHOLD else []
    return TamperResult(score=score, signals=signals, flags=flags)
