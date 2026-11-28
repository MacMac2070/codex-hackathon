"""Income lines the owner adds or corrects by hand.

`POST /api/lines/self-declared` adds a self-declared line for a month.
`PATCH /api/lines/{id}` corrects a label or an amount and marks the line as
edited by the owner. Both return the line in the Passport line shape.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from lib import db, matching, pipeline
from lib import passport as passport_lib
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["lines"])


class SelfDeclaredBody(BaseModel):
    # Checked by hand in `lib.pipeline` so every message is plain and consistent.
    label: Any = None
    amount_thb: Any = None
    month: Any = None


class LinePatchBody(BaseModel):
    label: Optional[Any] = None
    amount_thb: Optional[Any] = None


@router.post("/lines/self-declared")
def add_self_declared(body: SelfDeclaredBody):
    try:
        with db.session_scope() as session:
            line = pipeline.add_self_declared(
                session,
                label=body.label,
                amount_thb=body.amount_thb,
                month=body.month,
                worker_id=DEMO_WORKER_ID,
            )
            return passport_lib.line_to_dict(session, line)
    except pipeline.ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.patch("/lines/{line_id}")
def patch_line(line_id: str, body: LinePatchBody):
    if body.label is None and body.amount_thb is None:
        raise HTTPException(422, "Send a label, an amount_thb, or both.")
    try:
        with db.session_scope() as session:
            line = session.get(db.IncomeLine, line_id)
            if line is None or line.worker_id != DEMO_WORKER_ID:
                raise HTTPException(404, "This line does not exist.")
            if body.label is not None:
                line.label = pipeline.clean_label(body.label)
            if body.amount_thb is not None:
                line.amount_thb = pipeline.clean_amount(body.amount_thb)
            line.edited_by_worker = True
            # An edit can change matches and duplicates, so every tier is rebuilt.
            matching.run_verification(session, DEMO_WORKER_ID)
            return passport_lib.line_to_dict(session, line)
    except pipeline.ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
