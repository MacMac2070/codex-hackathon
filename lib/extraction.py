"""Evidence file to structured document.

STUB (checkpoint 1): signatures are final, bodies are placeholders that the AI and
evidence workstream replaces.

`file` is always `{"bytes": bytes, "mime": str, "filename": str}`.
"""
from __future__ import annotations

from typing import Optional

from lib.types import ExtractedDocument, ExtractionError


def detect_source_type(file: dict) -> str:
    """Work out what a file is so the owner never has to pick. Returns a SourceType."""
    mime = (file.get("mime") or "").lower()
    name = (file.get("filename") or "").lower()
    if mime.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg", ".webp")):
        return "platform_screenshot"
    return "bank_statement"


def extract_document(file: dict, hint: Optional[str] = None) -> ExtractedDocument:
    """Read a document into an ExtractedDocument.

    Raises ExtractionError when it cannot (the pipeline then uses the fixture fallback).
    """
    raise ExtractionError("extraction is not implemented yet")
