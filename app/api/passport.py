"""GET /api/passport: the Passport, always current.

Serves `fixtures/passport.json` only when `USE_FIXTURE` is on.
"""
from __future__ import annotations

import json

from fastapi import APIRouter

from lib import config, db
from lib import passport as passport_lib
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["passport"])


@router.get("/passport")
def get_passport():
    if config.USE_FIXTURE:
        return json.loads(config.FIXTURE_PASSPORT.read_text(encoding="utf-8"))
    with db.session_scope() as session:
        return passport_lib.build_passport(session, DEMO_WORKER_ID)
