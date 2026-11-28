"""Reader for `mock_data.json`, the one file that holds the demo's mock data.

The file sits at the top of the project so it can be opened and shown. Each of
its sections says whether the app uses it (`used_by_app`) and how. This module
is the only place the app reads it from, and it re-reads the file whenever it
changes on disk, so an edit shows up the next time demo data is loaded.
"""
from __future__ import annotations

import json
import logging
import threading
from typing import Optional

from lib import config

logger = logging.getLogger("tangtua.mockdata")

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}


class MockDataError(Exception):
    """The mock data file is missing or cannot be read."""


def load() -> dict:
    """The whole file as a dict. Raises MockDataError with a message safe to show."""
    path = config.MOCK_DATA
    try:
        stamp = path.stat().st_mtime
    except OSError as exc:
        raise MockDataError(
            f"The mock data file {path.name} is missing. Create it with: python scripts/build_mock_data.py"
        ) from exc
    with _lock:
        cached = _cache.get(str(path))
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MockDataError(f"The mock data file {path.name} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise MockDataError(f"The mock data file {path.name} must hold a JSON object.")
        _cache[str(path)] = (stamp, data)
        return data


def available() -> bool:
    try:
        load()
        return True
    except MockDataError:
        return False


def section(name: str) -> dict:
    value = load().get(name)
    return value if isinstance(value, dict) else {}


def items(name: str) -> list[dict]:
    value = section(name).get("items")
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def extracted_for(filename: str) -> Optional[dict]:
    """The stored contents of a sample evidence file, for the no-key fallback."""
    try:
        for item in items("evidence_documents"):
            if item.get("filename") == filename and isinstance(item.get("extracted"), dict):
                return item["extracted"]
    except MockDataError as exc:
        logger.warning("%s", exc)
    return None


def demo_files() -> list[str]:
    """The evidence files that Load demo data runs through the pipeline, in order."""
    return [item["filename"] for item in items("evidence_documents") if item.get("used_by_app") and item.get("filename")]


def usage() -> list[dict]:
    """Section by section: is it used by the app, how, and how many rows it has."""
    out = []
    for name, value in load().items():
        if isinstance(value, dict) and "used_by_app" in value:
            rows = value.get("items")
            out.append(
                {
                    "section": name,
                    "used_by_app": bool(value["used_by_app"]),
                    "how": value.get("how", ""),
                    "rows": len(rows) if isinstance(rows, list) else None,
                }
            )
    return out
