"""Tamper support check.

STUB (checkpoint 1): signature is final, body is a placeholder that the AI and
evidence workstream replaces. This check raises or lowers confidence. It never
proves forgery, and its wording must say so.
"""
from __future__ import annotations

from typing import Optional

from lib.types import ExtractedDocument, TamperResult


def check_tamper(
    file: dict,
    hint: Optional[str] = None,
    extracted: Optional[ExtractedDocument] = None,
) -> TamperResult:
    """Combine independent signals into a 0..1 score with plain-language reasons."""
    return TamperResult(score=0.0, signals=[], flags=[])
