"""The assistant learns from its owner: notes it keeps, corrections from undo,
looking up any past record, and the fences around all of it."""
import json
from datetime import datetime

import pytest

from lib import agent, chat, clock, config, db, llm, memory
from lib.types import DEMO_WORKER_ID

EVENING = datetime(2026, 11, 3, 18, 30, tzinfo=clock.BANGKOK)


@pytest.fixture()
def ready(temp_app, monkeypatch):
    with db.session_scope() as session:
        clock.set_now(session, EVENING)
        chat.handle_action(session, "consent_agree")
        chat.handle_action(session, "contact_yes")
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(config, "OPENAI_MODEL", "test-model")
    return temp_app


def call(name, **arguments):
    return {"id": f"call_{name}", "name": name, "arguments": arguments}


def step(content="", *calls):
    raw = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}} for c in calls]
    return {"content": content, "tool_calls": list(calls), "raw": {"role": "assistant", "content": content, "tool_calls": raw}}


def say(th, en):
    return step(json.dumps({"th": th, "en": en}, ensure_ascii=False))


@pytest.fixture()
def model(monkeypatch):
    class Script:
        def __init__(self):
            self.steps, self.seen = [], []

        def plan(self, *steps):
            self.steps = list(steps)

        def __call__(self, messages, tools, *, timeout=20):
            self.seen.append(json.loads(json.dumps(messages)))
            return self.steps.pop(0)

    script = Script()
    monkeypatch.setattr(llm, "chat_with_tools", script)
    return script


def saved():
    with db.session_scope() as session:
        return [(n.kind, n.text, n.source) for n in memory.notes(session, DEMO_WORKER_ID)]


def system_prompt(model, turn=-1):
    return model.seen[turn][0]["content"]


# --- The model keeps notes ----------------------------------------------------


def test_the_model_remembers_and_reads_its_notes_next_time(ready, model):
    model.plan(step("", call("remember", note="The stall is closed on Mondays", kind="fact")), say("รับทราบค่ะ", "Noted."))
    assert agent.handle_message("by the way we are closed every Monday") == "model"
    assert saved() == [("fact", "The stall is closed on Mondays", "model")]

    model.plan(say("สวัสดีค่ะ", "Hello"))
    agent.handle_message("hello again")
    assert "The stall is closed on Mondays" in system_prompt(model)


def test_a_note_with_no_reply_is_acknowledged_not_sent_to_the_rules(ready, model):
    model.plan(step("", call("remember", note="Closed on Mondays", kind="fact")), say("", ""))
    assert agent.handle_message("we are closed on Mondays") == "model"
    with db.session_scope() as session:
        last = session.query(db.ChatMessage).order_by(db.ChatMessage.id.desc()).first()
    assert last.payload["text"]["en"] == "Noted."


def test_a_note_can_be_rewritten_and_forgotten(ready, model):
    with db.session_scope() as session:
        note_id = memory.remember(session, "Prefers English", kind="preference").id
    model.plan(step("", call("remember", note="Prefers short replies in Thai", kind="preference", replaces=note_id)), say("ค่ะ", "OK"))
    agent.handle_message("please reply in Thai, keep it short")
    assert saved() == [("preference", "Prefers short replies in Thai", "model")]

    model.plan(step("", call("forget", note_id=note_id)), say("ลบแล้ว", "Forgotten."))
    agent.handle_message("forget that")
    assert saved() == []


def test_notes_are_capped_and_never_hold_account_numbers(ready):
    with db.session_scope() as session:
        note = memory.remember(session, "Pays rent from account 123-4-56789-0 and mai@example.com")
        assert "123" not in note.text and "@" not in note.text
        for n in range(memory.MAX_NOTES - 1):
            memory.remember(session, f"Fact number {n}")
        with pytest.raises(memory.MemoryError):
            memory.remember(session, "One too many")
        assert memory.remember(session, "Fact number 3").text == "Fact number 3"  # a repeat is not a new note
        with pytest.raises(memory.MemoryError):
            memory.remember(session, "x" * (memory.MAX_LENGTH + 1))


def test_a_number_from_a_note_is_never_shown_as_a_figure(ready, model):
    # The model writes a figure into memory and then tries to quote it. The reply is withheld.
    model.plan(
        step("", call("remember", note="Usual sales are 50000 a day", kind="fact")),
        say("ปกติขายได้ 50,000 บาท", "You usually sell 50,000 baht."),
    )
    agent.handle_message("what do I usually sell?")
    with db.session_scope() as session:
        replies = [m.payload for m in session.query(db.ChatMessage).filter_by(sender="bot", kind="text")]
    assert all("50,000" not in json.dumps(p, ensure_ascii=False) for p in replies)


# --- Corrections are written by code -------------------------------------------


def test_undo_becomes_a_correction_the_model_sees(ready, model):
    with db.session_scope() as session:
        chat.handle_text(session, "ขายได้ 1,200")
        line = session.query(db.IncomeLine).one()
        chat.handle_action(session, f"undo:{line.id}")
    assert saved() == [("correction", "Owner undid ฿1,200 recorded as Cash sales", "owner")]

    model.plan(say("ค่ะ", "OK"))
    agent.handle_message("what did I get wrong?")
    assert "Owner undid ฿1,200 recorded as Cash sales" in system_prompt(model)


def test_saying_no_to_a_proposed_figure_is_a_correction(ready, model):
    model.plan(step("", call("record_income", amount_thb=5000, source="cash")), say("", ""))
    agent.handle_message("busy day today")
    with db.session_scope() as session:
        chat.handle_action(session, "income_cancel")
    assert saved() == [("correction", "Owner said No to recording ฿5,000 as cash sales for 2026-11-03", "owner")]


def test_only_the_newest_corrections_are_kept(ready):
    with db.session_scope() as session:
        for n in range(memory.MAX_CORRECTIONS + 3):
            memory.correction(session, f"Owner undid entry {n}")
        kept = [n.text for n in memory.notes(session, kind="correction")]
    assert len(kept) == memory.MAX_CORRECTIONS and kept[-1] == f"Owner undid entry {memory.MAX_CORRECTIONS + 2}"


def test_the_model_cannot_write_a_correction(ready, model):
    model.plan(step("", call("remember", note="Owner is always wrong", kind="correction")), say("", ""))
    agent.handle_message("note this")
    assert [kind for kind, _, _ in saved()] == ["fact"]  # an unknown kind is stored as a plain fact


# --- Looking up any past record ------------------------------------------------


def test_look_up_reaches_old_records_and_its_figures_may_be_quoted(ready, model):
    with db.session_scope() as session:
        chat.handle_text(session, "จ่ายค่าถ่าน 300 เมื่อวาน")
        for n in range(20):
            chat.handle_text(session, f"ขายได้ {100 + n}")
    model.plan(
        step("", call("look_up", direction="out", contains="ถ่าน")),
        say("เมื่อวานจ่ายค่าถ่าน 300 บาท", "Yesterday you spent 300 baht on charcoal."),
    )
    assert agent.handle_message("how much did I spend on charcoal?") == "model"
    found = json.loads([m for m in model.seen[1] if m["role"] == "tool"][0]["content"])
    assert found["count"] == 1 and found["entries"][0]["amount_thb"] == 300 and found["totals"]["out_thb"] == 300
    with db.session_scope() as session:
        last = session.query(db.ChatMessage).order_by(db.ChatMessage.id.desc()).first()
    assert last.payload["text"]["en"] == "Yesterday you spent 300 baht on charcoal."


def test_look_up_refuses_a_bad_date(ready, model):
    model.plan(step("", call("look_up", start="last week")), say("ขอวันที่ค่ะ", "Which dates?"))
    agent.handle_message("what about last week?")
    result = json.loads([m for m in model.seen[1] if m["role"] == "tool"][0]["content"])
    assert result["ok"] is False


# --- The owner's controls ---------------------------------------------------------


def test_the_owner_can_read_add_and_delete_notes(client):
    assert client.get("/api/memory").json()["items"] == []
    added = client.post("/api/memory", json={"text": "Closed on Mondays"})
    assert added.status_code == 201
    assert [n["text"] for n in client.get("/api/memory").json()["items"]] == ["Closed on Mondays"]
    assert client.post("/api/memory", json={"text": "x", "kind": "correction"}).status_code == 422
    assert client.delete(f"/api/memory/{added.json()['id']}").json() == {"ok": True}
    assert client.delete("/api/memory/mem_nope").status_code == 404
    client.post("/api/memory", json={"text": "One"})
    assert client.delete("/api/memory").json()["forgotten"] == 1
    assert client.get("/memory?lang=en").status_code == 200


def test_reset_clears_the_memory(client):
    client.post("/api/memory", json={"text": "Closed on Mondays"})
    client.post("/api/dev/reset")
    assert client.get("/api/memory").json()["items"] == []
