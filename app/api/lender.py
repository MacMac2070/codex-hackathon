"""Lender tools: indicative product matching, readiness and the APR calculator.

Nothing here is a credit decision or an offer. See docs/API.md section 5.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from lib import apr, db, loans, readiness, share
from lib import passport as passport_lib
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["lender"])


class InformalBody(BaseModel):
    daily_payment_thb: int = Field(ge=1, le=10_000_000)
    days: int = Field(ge=1, le=3650)


class RegulatedBody(BaseModel):
    apr_pct: float = Field(ge=0, le=100)
    months: int = Field(ge=1, le=120)


class AprBody(BaseModel):
    principal_thb: int = Field(ge=1, le=10_000_000)
    informal: InformalBody
    regulated: RegulatedBody


@router.get("/lender/{token}/products")
def products(token: str):
    """Products matched against the shared Passport. Does not log a view."""
    with db.session_scope() as session:
        try:
            grant = share.resolve(session, token)
        except share.ShareNotFound as exc:
            raise HTTPException(404, "This share link does not exist.") from exc
        except share.ShareGone as exc:
            raise HTTPException(410, "This share link has expired or was revoked by the owner.") from exc
        passport = passport_lib.build_passport(session, grant.worker_id, for_verifier=True)
        return loans.match_products(passport["summary"])


@router.get("/readiness")
def get_readiness():
    with db.session_scope() as session:
        return readiness.compute_readiness(passport_lib.build_passport(session, DEMO_WORKER_ID))


@router.get("/apr/default")
def apr_default():
    return apr.default_comparison()


@router.post("/apr")
def apr_compare(body: AprBody):
    try:
        return apr.compare(body.principal_thb, body.informal.model_dump(), body.regulated.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
