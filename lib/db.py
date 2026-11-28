"""Database models and session helpers (SQLite via SQLAlchemy 2).

Tables follow the Income Passport plan: worker, evidence, credit, income_line,
share_grant, share_view. Tables below the "additions" marker support Ruam
features and are additive.

Money is whole baht (int). Dates are `YYYY-MM-DD` strings. Timestamps are ISO 8601
UTC strings ending in `Z` (see `lib.clock.iso`).
"""
from __future__ import annotations

import logging
import secrets
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    delete,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from lib import config
from lib.types import DEMO_WORKER_ID, DEMO_WORKER_NAME


logger = logging.getLogger("ruam.db")


class Base(DeclarativeBase):
    pass


def new_id(prefix: str, nbytes: int = 5) -> str:
    """Short readable id such as `ln_3f9a1c2b7d`. Ids that act as public
    addresses (signed Passport snapshots) ask for more bytes so they cannot be guessed."""
    return f"{prefix}_{secrets.token_hex(nbytes)}"


# --- Income Passport tables -------------------------------------------------


class Worker(Base):
    __tablename__ = "worker"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    line_user_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    language: Mapped[str] = mapped_column(String, default="th")
    consented_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String)
    # additions: permission to be contacted first, pause, and how chatty to be
    contact_consent_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    paused_until: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    nudge_level: Mapped[str] = mapped_column(String, default="normal")  # less|normal|more


class Evidence(Base):
    __tablename__ = "evidence"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    source_type: Mapped[str] = mapped_column(String)  # SourceType
    source_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    filename: Mapped[str] = mapped_column(String)
    file_ref: Mapped[Optional[str]] = mapped_column(String, nullable=True)  # path under UPLOAD_DIR
    status: Mapped[str] = mapped_column(String, default="processing")  # EvidenceStatus
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    period_start: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    period_end: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    document_kind: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    stated_total_thb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tamper_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tamper_notes: Mapped[list] = mapped_column(JSON, default=list)  # plain-language signals
    uploaded_at: Mapped[str] = mapped_column(String)
    # additions
    tamper_flags: Mapped[list] = mapped_column(JSON, default=list)  # Flag values from checkTamper
    extracted: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)  # ExtractedDocument dict
    used_fallback: Mapped[bool] = mapped_column(Boolean, default=False)  # fixture fallback was used


class Credit(Base):
    """Bank credits. Verification only: a credit never becomes an income line."""

    __tablename__ = "credit"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    evidence_id: Mapped[str] = mapped_column(ForeignKey("evidence.id"), index=True)
    date: Mapped[str] = mapped_column(String)
    amount_thb: Mapped[int] = mapped_column(Integer)
    account_name: Mapped[str] = mapped_column(String)
    page_ref: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    line_ref: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)  # addition


class IncomeLine(Base):
    __tablename__ = "income_line"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    evidence_id: Mapped[Optional[str]] = mapped_column(ForeignKey("evidence.id"), nullable=True)
    label: Mapped[str] = mapped_column(String)
    amount_thb: Mapped[int] = mapped_column(Integer)
    earned_on: Mapped[str] = mapped_column(String, index=True)
    page_ref: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    line_ref: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    extraction_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tier: Mapped[str] = mapped_column(String)  # Tier
    counted: Mapped[bool] = mapped_column(Boolean, default=True)
    matched_credit_id: Mapped[Optional[str]] = mapped_column(ForeignKey("credit.id"), nullable=True)
    match_reason: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    flags: Mapped[list] = mapped_column(JSON, default=list)
    edited_by_worker: Mapped[bool] = mapped_column(Boolean, default=False)
    # additions
    source_type: Mapped[str] = mapped_column(String)  # SourceType
    source_name: Mapped[str] = mapped_column(String)
    period_start: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    period_end: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    raw_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # what the owner typed or said
    created_at: Mapped[str] = mapped_column(String)
    # The owner's bank account a payment landed in (lib/accounts.py), when known.
    account_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)


class ShareGrant(Base):
    __tablename__ = "share_grant"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    recipient_name: Mapped[str] = mapped_column(String)
    token_hash: Mapped[str] = mapped_column(String, unique=True, index=True)  # SHA-256 hex; raw token never stored
    expires_at: Mapped[str] = mapped_column(String)
    revoked_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # additions
    token_hint: Mapped[Optional[str]] = mapped_column(String, nullable=True)  # last 4 characters, for display
    created_at: Mapped[str] = mapped_column(String)


class ShareView(Base):
    __tablename__ = "share_view"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    share_grant_id: Mapped[str] = mapped_column(ForeignKey("share_grant.id"), index=True)
    viewed_at: Mapped[str] = mapped_column(String)


# --- Ruam additions ------------------------------------------------------


class Nudge(Base):
    __tablename__ = "nudge"
    # One trigger never fires twice for the same item, even if two threads try at once.
    __table_args__ = (UniqueConstraint("worker_id", "type", "item_ref", name="uq_nudge_item"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    type: Mapped[str] = mapped_column(String)  # NudgeType
    item_ref: Mapped[str] = mapped_column(String)
    text_th: Mapped[str] = mapped_column(Text, default="")
    text_en: Mapped[str] = mapped_column(Text, default="")
    buttons: Mapped[list] = mapped_column(JSON, default=list)  # [{label, action}]
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # structured facts behind the text
    status: Mapped[str] = mapped_column(String, default="pending")  # NudgeStatus
    created_at: Mapped[str] = mapped_column(String)
    sent_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)


class ChatMessage(Base):
    """One bubble in the LINE-style chat (simulator and real LINE share this log)."""

    __tablename__ = "chat_message"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    sender: Mapped[str] = mapped_column(String)  # 'bot' | 'user'
    kind: Mapped[str] = mapped_column(String, default="text")  # text|card|file|status|approval
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(String)


class ActivityLog(Base):
    """Plain record of every automatic action, shown on /activity."""

    __tablename__ = "activity_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    kind: Mapped[str] = mapped_column(String)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)  # {th, en, ...}
    created_at: Mapped[str] = mapped_column(String)


class PassportSnapshot(Base):
    """A signed copy of the Passport, addressable at /verify/{id}."""

    __tablename__ = "passport_snapshot"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    payload: Mapped[str] = mapped_column(Text)  # canonical JSON (RFC 8785) that was signed
    sha256: Mapped[str] = mapped_column(String)
    signature: Mapped[str] = mapped_column(String)  # base64
    key_id: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String)


class PendingAction(Base):
    """An approval card. Only a tap on its button (this id) can run the action."""

    __tablename__ = "pending_action"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    action: Mapped[str] = mapped_column(String)  # e.g. 'share_create', 'share_extend'
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String, default="pending")  # pending|approved|declined|expired
    expires_at: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String)


class Expense(Base):
    """Money out, as the owner reports it. Kept apart from income lines: the
    Passport is evidence of income, while expenses are self-declared and are used
    for the owner's own net figures and the ledger."""

    __tablename__ = "expense"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    label: Mapped[str] = mapped_column(String)  # category, e.g. 'Ingredients'
    amount_thb: Mapped[int] = mapped_column(Integer)
    spent_on: Mapped[str] = mapped_column(String, index=True)
    raw_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String)


class Charge(Base):
    """A payment request held by the (simulated) payment gateway.

    This table belongs to the gateway's side of the fence. In a real deployment
    it would live at the payment provider, and our app would only ever see it
    through the provider's API and webhook.
    """

    __tablename__ = "charge"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    amount_thb: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String, default="pending")  # pending|successful|expired
    payer_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String)
    expires_at: Mapped[str] = mapped_column(String)
    paid_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    account_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)  # the account it pays into


class GatewayEvent(Base):
    """One step of a payment, kept so the demo can show the gateway at work.

    Both sides of the fence write here: the simulated gateway (charge created,
    charge paid, notification sent) and our app (signature checked, income
    recorded, duplicate ignored). It is a display log for the page at /gateway
    and is never a source of truth; charges and income lines are. See
    `lib.gateway_log`.
    """

    __tablename__ = "gateway_event"
    # Ids are never reused, even after a reset, so a page that polls
    # "after=<id>" cannot miss a step.
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    kind: Mapped[str] = mapped_column(String)  # a key of lib.gateway_log.ACTORS
    charge_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    amount_thb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)  # e.g. {signature, line_id, tier}
    created_at: Mapped[str] = mapped_column(String)


class BankAccount(Base):
    """One of the owner's bank accounts, linked so payments can land in it (lib/accounts.py).

    Only the bank, the last four digits and the PromptPay ID type are kept, never a
    full number. Linking is simulated in the prototype.
    """

    __tablename__ = "bank_account"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    bank: Mapped[str] = mapped_column(String)  # a key of lib.accounts.BANKS
    last4: Mapped[str] = mapped_column(String)
    promptpay_kind: Mapped[str] = mapped_column(String, default="phone")  # phone | id_card | none
    promptpay_last4: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    nickname: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    on_qr: Mapped[bool] = mapped_column(Boolean, default=False)
    linked_at: Mapped[str] = mapped_column(String)


class MemoryNote(Base):
    """One short thing the assistant remembers about its owner (see `lib.memory`).

    Never a source of figures: the ledger holds the numbers. The owner can read
    and delete every note on /memory.
    """

    __tablename__ = "memory_note"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    worker_id: Mapped[str] = mapped_column(ForeignKey("worker.id"), index=True)
    kind: Mapped[str] = mapped_column(String)  # fact | preference | correction
    text: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String)  # model | owner
    from_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # the message it came from
    created_at: Mapped[str] = mapped_column(String)
    updated_at: Mapped[str] = mapped_column(String)


class Setting(Base):
    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text)


# --- Engine and sessions ----------------------------------------------------

_engine = None
_SessionLocal: Optional[sessionmaker] = None


def configure(url: Optional[str] = None) -> None:
    """(Re)build the engine. Tests call this with a temporary database URL."""
    global _engine, _SessionLocal
    url = url or config.DATABASE_URL
    if url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    if _engine is not None:
        _engine.dispose()
    _engine = create_engine(url, connect_args={"check_same_thread": False}, future=True)

    @event.listens_for(_engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - driver hook
        # Take over transaction control from the driver (see _begin_immediate).
        dbapi_conn.isolation_level = None
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=15000")
        cur.close()

    @event.listens_for(_engine, "begin")
    def _begin_immediate(conn):  # pragma: no cover - driver hook
        # Several threads write at once (uploads being processed, the scheduler,
        # chat requests). A transaction that starts as a read and later writes
        # fails at once with "database is locked" if another writer got in first.
        # Starting every transaction as a writer makes them queue instead.
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, future=True)


def engine():
    if _engine is None:
        configure()
    return _engine


@contextmanager
def session_scope() -> Iterator[Session]:
    """Open a session, commit on success, roll back on error."""
    if _SessionLocal is None:
        configure()
    session = _SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    with session_scope() as session:
        yield session


def ensure_demo_worker(session: Session) -> Worker:
    from lib import clock

    worker = session.get(Worker, DEMO_WORKER_ID)
    if worker is None:
        worker = Worker(
            id=DEMO_WORKER_ID,
            display_name=DEMO_WORKER_NAME,
            language="th",
            created_at=clock.iso(clock.real_now()),
        )
        session.add(worker)
        session.flush()
    return worker


#: Columns added after the first release. `create_all` makes new tables but never
#: changes an existing one, so a database from an earlier run gets these here.
_ADDED_COLUMNS = (("income_line", "account_id", "VARCHAR"), ("charge", "account_id", "VARCHAR"))


def _add_missing_columns() -> None:
    from sqlalchemy import inspect

    with engine().begin() as conn:  # one connection: a second one would wait for this lock
        inspector = inspect(conn)
        for table, column, kind in _ADDED_COLUMNS:
            if column not in {c["name"] for c in inspector.get_columns(table)}:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                logger.info("Added column %s.%s to an existing database", table, column)


def init_db() -> None:
    """Create tables and the single demo worker. Safe to call repeatedly."""
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine())
    _add_missing_columns()
    with session_scope() as session:
        ensure_demo_worker(session)


def reset_worker(session: Session, worker_id: str = DEMO_WORKER_ID) -> None:
    """Clear everything the demo worker owns, then recreate a clean worker row."""
    grant_ids = [g.id for g in session.query(ShareGrant).filter_by(worker_id=worker_id)]
    if grant_ids:
        session.execute(delete(ShareView).where(ShareView.share_grant_id.in_(grant_ids)))
    session.execute(delete(IncomeLine).where(IncomeLine.worker_id == worker_id))
    evidence_ids = [e.id for e in session.query(Evidence).filter_by(worker_id=worker_id)]
    if evidence_ids:
        session.execute(delete(Credit).where(Credit.evidence_id.in_(evidence_ids)))
    for model in (
        Evidence,
        ShareGrant,
        Nudge,
        ChatMessage,
        ActivityLog,
        PassportSnapshot,
        PendingAction,
        Charge,
        GatewayEvent,
        Expense,
        MemoryNote,
        BankAccount,
    ):
        session.execute(delete(model).where(model.worker_id == worker_id))
    session.execute(delete(Setting))
    session.execute(delete(Worker).where(Worker.id == worker_id))
    session.flush()
    ensure_demo_worker(session)
