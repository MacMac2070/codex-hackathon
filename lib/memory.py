"""What the assistant remembers about its owner, so it gets better with use.

Short notes, not one big file: each can be added, replaced or removed on its own,
so one bad edit cannot wipe the rest. Three kinds:

- `fact`: something lasting about the business ("closed on Mondays").
- `preference`: how the owner likes things ("short replies in Thai").
- `correction`: something the owner undid or turned down, kept so the model does
  not repeat the mistake. Written by plain code, never by the model.

The fences (see also `lib/agent.py`):

- A note is never a source of figures. Numbers in a reply must come from the
  ledger, a tool result or the owner's message; notes are not on that list.
- Long digit runs (account, ID or phone numbers) and e-mail addresses are masked
  before a note is saved.
- Notes are capped, the owner can read and delete every one on /memory, and a
  reset clears them with the rest of the data.

This does not train the model. It changes what the model is told each time.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from sqlalchemy import literal_column
from sqlalchemy.orm import Session

from lib import clock, db, messages
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("ruam.memory")

MAX_NOTES = 30  # facts and preferences together
MAX_CORRECTIONS = 10  # the newest are kept
MAX_LENGTH = 160  # characters per note
KINDS = ("fact", "preference", "correction")

_LONG_NUMBER = re.compile(r"(?<!\d)(?:\d[\s-]?){9,}\d(?!\d)")  # 10 or more digits, with spaces or dashes
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


class MemoryError(ValueError):
    """A note could not be saved. The message says why, in plain words."""


def _clean(text: Optional[str]) -> str:
    text = " ".join(str(text or "").split())
    text = _LONG_NUMBER.sub("[number hidden]", text)
    return _EMAIL.sub("[e-mail hidden]", text)


def notes(session: Session, worker_id: str = DEMO_WORKER_ID, kind: Optional[str] = None) -> list[db.MemoryNote]:
    """Oldest first, so the model reads them in the order they were learnt."""
    query = session.query(db.MemoryNote).filter(db.MemoryNote.worker_id == worker_id)
    if kind:
        query = query.filter(db.MemoryNote.kind == kind)
    # The demo clock can stand still, so several notes share a time: SQLite's row
    # number keeps them in the order they were saved.
    return query.order_by(db.MemoryNote.created_at, literal_column("memory_note.rowid")).all()


def remember(
    session: Session,
    text: str,
    *,
    kind: str = "fact",
    source: str = "model",
    from_text: Optional[str] = None,
    replaces: Optional[str] = None,
    worker_id: str = DEMO_WORKER_ID,
) -> db.MemoryNote:
    """Save one note, or rewrite the note `replaces`. Raises MemoryError if it cannot."""
    if kind not in KINDS:
        raise MemoryError("kind must be one of: " + ", ".join(KINDS) + ".")
    text = _clean(text)
    if not text:
        raise MemoryError("The note is empty.")
    if len(text) > MAX_LENGTH:
        raise MemoryError(f"Keep a note under {MAX_LENGTH} characters: one fact per note.")
    now = clock.now_iso(session)

    if replaces:
        note = session.get(db.MemoryNote, replaces)
        if note is None or note.worker_id != worker_id or note.kind == "correction":
            raise MemoryError(f"There is no note {replaces} to replace.")
        note.text, note.kind, note.updated_at = text, kind, now
        note.from_text = _clean(from_text)[:300] or note.from_text
        session.flush()
        return note

    same = next((n for n in notes(session, worker_id, kind) if n.text.lower() == text.lower()), None)
    if same is not None:
        return same  # already known; no duplicate
    if kind != "correction" and len([n for n in notes(session, worker_id) if n.kind != "correction"]) >= MAX_NOTES:
        raise MemoryError(f"Memory is full ({MAX_NOTES} notes). Replace or forget an old note first.")

    note = db.MemoryNote(
        id=db.new_id("mem"),
        worker_id=worker_id,
        kind=kind,
        text=text,
        source=source,
        from_text=_clean(from_text)[:300] or None,
        created_at=now,
        updated_at=now,
    )
    session.add(note)
    session.flush()
    if kind == "correction":
        for old in notes(session, worker_id, "correction")[:-MAX_CORRECTIONS]:
            session.delete(old)
        session.flush()
    return note


def forget(session: Session, note_id: str, worker_id: str = DEMO_WORKER_ID, by: str = "model") -> Optional[db.MemoryNote]:
    """Delete one note. Returns it, or None if there was no such note."""
    note = session.get(db.MemoryNote, note_id)
    if note is None or note.worker_id != worker_id:
        return None
    session.delete(note)
    session.flush()
    if by == "owner":
        messages.log(session, "memory_forgotten", f"ลบความจำ: {note.text}", f"Forgot: {note.text}", worker_id)
    return note


def forget_all(session: Session, worker_id: str = DEMO_WORKER_ID) -> int:
    count = session.query(db.MemoryNote).filter(db.MemoryNote.worker_id == worker_id).delete()
    session.flush()
    messages.log(session, "memory_cleared", "ลบความจำทั้งหมดตามที่คุณขอ", "Cleared everything Ruam remembered, at your request", worker_id)
    return count


def correction(session: Session, text: str, *, from_text: Optional[str] = None, worker_id: str = DEMO_WORKER_ID) -> None:
    """Record that the owner undid or turned something down. Never fails the action it follows."""
    try:
        remember(session, text[:MAX_LENGTH], kind="correction", source="owner", from_text=from_text, worker_id=worker_id)
    except MemoryError as exc:
        # The undo itself has happened; only the lesson from it is lost.
        logger.warning("A correction was not kept: %s", exc)


def note_to_dict(note: db.MemoryNote) -> dict:
    return {
        "id": note.id,
        "kind": note.kind,
        "text": note.text,
        "source": note.source,
        "from_text": note.from_text,
        "created_at": note.created_at,
        "updated_at": note.updated_at,
    }


def for_prompt(session: Session, worker_id: str = DEMO_WORKER_ID) -> dict:
    """The notes as the model sees them: facts and preferences with ids, corrections without."""
    kept = notes(session, worker_id)
    return {
        "notes": [{"id": n.id, "kind": n.kind, "text": n.text} for n in kept if n.kind != "correction"],
        "corrections": [n.text for n in kept if n.kind == "correction"],
    }
