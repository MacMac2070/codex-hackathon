"""What the assistant remembers about its owner (lib/memory.py). The owner can read,
add and delete every note: the memory is theirs, not the model's."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from lib import db, memory
from lib.types import DEMO_WORKER_ID

router = APIRouter(prefix="/api", tags=["memory"])


class NoteBody(BaseModel):
    text: str = Field(min_length=1, max_length=memory.MAX_LENGTH)
    kind: str = "fact"


@router.get("/memory")
def list_notes():
    with db.session_scope() as session:
        kept = memory.notes(session, DEMO_WORKER_ID)
        return {
            "items": [memory.note_to_dict(n) for n in kept],
            "limits": {"notes": memory.MAX_NOTES, "corrections": memory.MAX_CORRECTIONS, "length": memory.MAX_LENGTH},
        }


@router.post("/memory", status_code=201)
def add_note(body: NoteBody):
    """The owner teaches Ruam directly, for example "I am closed on Mondays"."""
    if body.kind not in ("fact", "preference"):
        raise HTTPException(422, "kind must be fact or preference.")
    with db.session_scope() as session:
        try:
            note = memory.remember(session, body.text, kind=body.kind, source="owner", worker_id=DEMO_WORKER_ID)
        except memory.MemoryError as exc:
            raise HTTPException(422, str(exc)) from exc
        return memory.note_to_dict(note)


@router.delete("/memory/{note_id}")
def delete_note(note_id: str):
    with db.session_scope() as session:
        if memory.forget(session, note_id, DEMO_WORKER_ID, by="owner") is None:
            raise HTTPException(404, "That note was not found, or was already forgotten.")
    return {"ok": True}


@router.delete("/memory")
def delete_all():
    with db.session_scope() as session:
        return {"ok": True, "forgotten": memory.forget_all(session, DEMO_WORKER_ID)}
