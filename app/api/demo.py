"""Automatic capture and demo controls (docs/API.md section 3).

Everything under /api/dev is a simulated integration or a demo switch and
returns 403 unless ALLOW_DEV_ENDPOINTS is on.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.api.dev import empty_uploads, require_dev
from lib import capture, chat, clock, config, db, mockdata, nudges, seed
from lib import passport as passport_lib
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["demo"])


class PaymentBody(BaseModel):
    amount_thb: Optional[int] = Field(default=None, ge=1, le=100_000)
    payer: Optional[str] = Field(default=None, max_length=40)


class CheckinBody(BaseModel):
    level: str


class AdvanceBody(BaseModel):
    days: float = Field(default=0, ge=0, le=365)
    hours: float = Field(default=0, ge=0, le=24 * 31)


class JobBody(BaseModel):
    job: str


def _clock_dict(session) -> dict:
    now = clock.now(session)
    return {
        "now": clock.iso(now),
        "now_bkk": now.astimezone(clock.BANGKOK).isoformat(timespec="minutes"),
        "quiet_hours": clock.in_quiet_hours(now),
    }


@router.post("/dev/simulate-payment")
def simulate_payment(body: Optional[PaymentBody] = None):
    require_dev()
    body = body or PaymentBody()
    with db.session_scope() as session:
        if not chat.is_consented(session, DEMO_WORKER_ID):
            raise HTTPException(409, "Please agree to the consent message in chat first.")
        line = capture.simulate_payment(session, body.amount_thb, body.payer, DEMO_WORKER_ID)
        return {"line": passport_lib.line_to_dict(session, line)}


@router.post("/checkin")
def checkin(body: CheckinBody):
    if body.level not in capture.CHECKIN_LEVELS:
        raise HTTPException(422, "level must be one of: good, okay, slow, same.")
    with db.session_scope() as session:
        if not chat.is_consented(session, DEMO_WORKER_ID):
            raise HTTPException(409, "Please agree to the consent message in chat first.")
        chat._checkin(session, DEMO_WORKER_ID, body.level)
        result = capture.cash_recorded_on(session, clock.today_bkk(session), DEMO_WORKER_ID)
        return {"line": passport_lib.line_to_dict(session, result[0]) if result else None}


@router.post("/dev/seed")
def seed_demo():
    require_dev()
    failed = empty_uploads()
    if failed:
        raise HTTPException(500, f"{len(failed)} old uploaded file(s) could not be removed, so the demo data was not loaded.")
    try:
        with db.session_scope() as session:
            return seed.seed_demo(session, DEMO_WORKER_ID)
    except seed.SeedError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/dev/mock-data")
def mock_data(full: bool = True):
    """The one mock data file, with a plain list of which parts the app uses.

    `?full=false` returns only the list, without the data itself.
    """
    require_dev()
    try:
        used = mockdata.usage()
        body = {
            "file": config.MOCK_DATA.name,
            "used_by_app": True,
            "summary": "The app reads this file. Sections marked used_by_app are loaded by Load demo data or read while the app runs.",
            "sections": used,
        }
        if full:
            body["data"] = mockdata.load()
        return body
    except mockdata.MockDataError as exc:
        raise HTTPException(500, str(exc)) from exc


@router.post("/dev/advance-time")
def advance_time(body: Optional[AdvanceBody] = None):
    require_dev()
    body = body or AdvanceBody(days=1)
    if body.days == 0 and body.hours == 0:
        raise HTTPException(422, "Give days or hours to move the demo clock forward.")
    with db.session_scope() as session:
        clock.advance(session, days=body.days, hours=body.hours)
        # "The next morning": send whatever is now due, within the usual guardrails.
        nudges.tick(session, DEMO_WORKER_ID)
        return _clock_dict(session)


@router.post("/dev/run-job")
def run_job(body: JobBody):
    require_dev()
    with db.session_scope() as session:
        try:
            return nudges.run_job(session, body.job, DEMO_WORKER_ID)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


@router.get("/dev/clock")
def get_clock():
    with db.session_scope() as session:
        return _clock_dict(session)
