"""GET /api/passport.

Checkpoint 1 version: serves the fixture so the frontend is never blocked.
The backend workstream replaces the body with real data in the same shape.
"""
from __future__ import annotations

import json

from fastapi import APIRouter

from lib import config

router = APIRouter(prefix="/api", tags=["passport"])


@router.get("/passport")
def get_passport():
    return json.loads(config.FIXTURE_PASSPORT.read_text(encoding="utf-8"))
