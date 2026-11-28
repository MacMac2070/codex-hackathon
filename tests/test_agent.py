"""The model-driven chat: the model chooses, tested code does the work, and the guardrails hold."""
import json
from datetime import datetime

import httpx
import pytest

from lib import agent, chat, clock, config, db, llm
from lib.types import DEMO_WORKER_ID

EVENING = datetime(2026, 11, 3, 18, 30, tzinfo=clock.BANGKOK)


@pytest.fixture()
def ready(temp_app, monkeypatch):
    """A consented owner, with a model key set."""
    with db.session_scope() as session:
        clock.set_now(session, EVENING)
        chat.handle_action(session, "consent_agree")
        chat.handle_action(session, "contact_yes")
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(config, "OPENAI_MODEL", "test-model")
    return temp_app


def call(name, **arguments):
    return {"id": f"call_{name}_{len(arguments)}", "name": name, "arguments": arguments}


def step(content="", *calls):
    raw_calls = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}} for c in calls]
    return {"content": content, "tool_calls": list(calls), "raw": {"role": "assistant", "content": content, "tool_calls": raw_calls}}


def say(th, en):
    return step(json.dumps({"th": th, "en": en}, ensure_ascii=False))


@pytest.fixture()
def model(monkeypatch):
    """Script the model: `model.plan(step, step, ...)`. Every request it receives is kept in `model.seen`."""

    class Script:
        def __init__(self):
            self.steps, self.seen = [], []

        def plan(self, *steps):
            self.steps = list(steps)

        def __call__(self, messages, tools, *, timeout=20):
            self.seen.append(json.loads(json.dumps(messages)))
            if not self.steps:
                raise AssertionError("the model was asked more often than the test planned")
            next_step = self.steps.pop(0)
            if isinstance(next_step, Exception):
                raise next_step
            return next_step

    script = Script()
    monkeypatch.setattr(llm, "chat_with_tools", script)
    return script


def rows(model_class, **filters):
    with db.session_scope() as session:
        found = session.query(model_class).filter_by(**filters).order_by(model_class.id).all()
        session.expunge_all()
        return found


def chat_since(start):
    return [m for m in rows(db.ChatMessage, worker_id=DEMO_WORKER_ID) if m.id > start]


def last_id():
    found = rows(db.ChatMessage, worker_id=DEMO_WORKER_ID)
    return found[-1].id if found else 0


# --- Who drives ----------------------------------------------------------------


def test_without_a_key_the_rules_answer_and_no_model_is_called(ready, model, monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    assert agent.handle_message("ขายได้ 1,200 วันนี้") == "rules"
    assert model.seen == []
    assert [line.amount_thb for line in rows(db.IncomeLine)] == [1200]


def test_nothing_reaches_the_model_before_consent(temp_app, model, monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    assert agent.handle_message("ขายได้ 1,200 วันนี้") == "rules"
    assert model.seen == []
    assert rows(db.IncomeLine) == []


@pytest.mark.parametrize("text", ["หยุด", "pause", "ยินยอม"])
def test_consent_and_contact_commands_never_go_to_the_model(ready, model, text):
    assert agent.handle_message(text) == "rules"
    assert model.seen == []


def test_a_one_word_check_in_is_settled_by_rules_but_a_sentence_goes_to_the_model(ready, model):
    assert agent.handle_message("good") == "rules"
    assert model.seen == []
    assert [line.source_type for line in rows(db.IncomeLine)] == ["checkin"]

    model.plan(say("ยังไม่มีข้อมูลสัปดาห์ก่อนค่ะ", "There is nothing recorded for last week yet."))
    assert agent.handle_message("was today any good compared with last week?") == "model"
    assert len(rows(db.IncomeLine)) == 1  # the word "good" in a question recorded nothing


def test_the_model_can_take_a_described_day_as_a_check_in(ready, model):
    model.plan(step("", call("check_in", level="slow")), say("", ""))
    assert agent.handle_message("today was really quiet, hardly anyone came by the stall") == "model"
    assert [(line.source_type, line.tier) for line in rows(db.IncomeLine)] == [("checkin", "confirmed_estimate")]


def test_a_bare_number_after_take_payment_is_the_amount_and_needs_no_model(ready, model):
    with db.session_scope() as session:
        chat.handle_action(session, "charge_start")
    assert agent.handle_message("120") == "rules"
    assert model.seen == []
    assert [c.amount_thb for c in rows(db.Charge)] == [120]


# --- The model chooses, code does the work ----------------------------------------


def test_one_sentence_can_record_a_sale_and_an_expense(ready, model):
    start = last_id()
    model.plan(
        step("", call("record_income", amount_thb=2000, source="transfer"), call("record_expense", amount_thb=500, note="ถ่าน")),
        say("", ""),
    )
    assert agent.handle_message("วันนี้ขายได้ 2,000 โอนเข้า แล้วจ่ายค่าถ่านไป 500") == "model"

    income = rows(db.IncomeLine)
    assert [(line.amount_thb, line.label, line.tier) for line in income] == [(2000, "Transfer sales", "self_declared")]
    assert [(e.amount_thb, e.spent_on) for e in rows(db.Expense)] == [(500, "2026-11-03")]

    new = chat_since(start)
    assert [m.sender for m in new][0] == "user" and len([m for m in new if m.sender == "user"]) == 1
    chosen = [m.payload["text"]["en"] for m in new if m.kind == "status"]
    assert chosen == ["AI chose: record income · ฿2,000", "AI chose: record an expense · ฿500"]
    # The model was told what the owner had been shown, so it had no need to repeat it.
    tool_results = [json.loads(m["content"]) for m in model.seen[1] if m["role"] == "tool"]
    assert all(result["ok"] and result["shown_to_owner"] for result in tool_results)
    logged = [entry.detail for entry in rows(db.ActivityLog, kind="ai_action")]
    assert [(d["tool"], d["model"], d["ok"]) for d in logged] == [("record_income", "test-model", True), ("record_expense", "test-model", True)]


def test_the_model_sees_the_ledger_and_the_recent_conversation(ready, model):
    agent.handle_message("หยุด")  # handled by rules, but part of the conversation
    model.plan(say("สวัสดี", "Hello"))
    agent.handle_message("hello there")
    system = model.seen[0][0]["content"]
    assert '"currency": "THB"' in system and "Today is 2026-11-03" in system
    assert "Owner: หยุด" in system
    assert model.seen[0][1] == {"role": "user", "content": "hello there"}


def test_a_figure_the_owner_did_not_write_is_not_recorded(ready, model):
    start = last_id()
    model.plan(step("", call("record_income", amount_thb=5000, source="cash")), say("", ""))
    assert agent.handle_message("วันนี้ลูกค้าเยอะมากเลย") == "model"
    assert rows(db.IncomeLine) == []
    asked = [m for m in chat_since(start) if m.sender == "bot" and m.kind == "text"][-1]
    assert [reply["action"] for reply in asked.payload["quick_replies"]] == ["income_confirm:5000:2026-11-03:cash", "income_cancel"]


def test_an_expense_the_owner_did_not_state_is_refused_and_leaves_no_trace(ready, model):
    start = last_id()
    model.plan(step("", call("record_expense", amount_thb=300, note="ice")), say("ใช้ไปเท่าไรคะ", "How much did you spend?"))
    assert agent.handle_message("bought some ice") == "model"
    assert rows(db.Expense) == []
    new = chat_since(start)
    assert [m.kind for m in new] == ["text", "text"]  # the owner's message and the question, no "AI chose" line
    assert new[-1].payload["text"]["en"] == "How much did you spend?" and new[-1].payload["ai"] == "test-model"
    refused = json.loads([m for m in model.seen[1] if m["role"] == "tool"][0]["content"])
    assert refused["ok"] is False and "not written in the owner's message" in refused["error"]


def test_taking_a_payment_creates_a_charge_only_for_a_stated_amount(ready, model):
    model.plan(step("", call("take_payment", amount_thb=120)), say("", ""))
    agent.handle_message("customer wants to pay 120 by QR")
    assert [c.amount_thb for c in rows(db.Charge)] == [120]

    model.plan(step("", call("take_payment", amount_thb=999)), say("", ""))
    agent.handle_message("customer wants to pay by QR")
    assert [c.amount_thb for c in rows(db.Charge)] == [120]  # 999 was never typed, so the owner is asked instead


def test_the_model_can_show_a_card(ready, model):
    start = last_id()
    model.plan(step("", call("show", what="summary")), say("", ""))
    agent.handle_message("how am I doing")
    cards = [m for m in chat_since(start) if m.kind == "card"]
    assert [c.payload["title"]["en"] for c in cards] == ["Money summary"]


# --- What the model cannot do -------------------------------------------------------


def test_the_model_cannot_share_only_show_the_approval_card(ready, model):
    model.plan(step("", call("start_share", recipient_name="Krungsri branch")), say("แชร์แล้ว", "I have shared it."))
    agent.handle_message("send my record to Krungsri branch")
    pending = rows(db.PendingAction)
    assert [(p.action, p.status) for p in pending] == [("share_create", "pending")]
    assert rows(db.ShareGrant) == []  # nothing is shared until the owner taps the card
    told = json.loads([m for m in model.seen[1] if m["role"] == "tool"][0]["content"])
    assert "Nothing has been shared" in told["note"]


def test_a_reply_with_a_number_that_is_not_in_the_ledger_is_withheld(ready, model):
    model.plan(say("วันนี้คุณได้ 5,000 บาท", "You made 5,000 baht today."))
    start = last_id()
    assert agent.handle_message("how much did I make today?") == "rules"
    answered = [m for m in chat_since(start) if m.sender == "bot"]
    assert answered and "5,000" not in json.dumps([m.payload for m in answered])  # the rules answered instead


def test_a_reply_may_use_numbers_from_the_ledger_and_is_marked_as_ai(ready, model):
    model.plan(step("", call("record_income", amount_thb=900, source="cash")), say("", ""))
    agent.handle_message("ขายได้ 900")
    model.plan(say("วันนี้เงินเข้า 900 บาท", "Today you took in 900 baht."))
    assert agent.handle_message("was today any good compared with last week?") == "model"
    last = rows(db.ChatMessage, worker_id=DEMO_WORKER_ID)[-1]
    assert last.payload == {"text": {"th": "วันนี้เงินเข้า 900 บาท", "en": "Today you took in 900 baht."}, "ai": "test-model"}


def test_plain_text_instead_of_json_is_still_used(ready, model):
    model.plan(step("Hello, how can I help?"))
    assert agent.handle_message("hi") == "model"
    assert rows(db.ChatMessage, worker_id=DEMO_WORKER_ID)[-1].payload["text"]["en"] == "Hello, how can I help?"


def test_unknown_tools_and_runaway_loops_are_contained(ready, model):
    many = [call("show", what="summary") for _ in range(agent.MAX_TOOL_CALLS + 2)]
    model.plan(step("", call("delete_everything")), step("", *many), step("", call("show", what="summary")))
    start = last_id()
    assert agent.handle_message("do something odd") == "model"
    assert len([m for m in chat_since(start) if m.kind == "card"]) == agent.MAX_TOOL_CALLS - 1
    assert len(model.seen) == agent.MAX_ROUNDS


# --- When the model fails -------------------------------------------------------------


def test_if_the_model_fails_the_rules_answer_and_the_failure_is_logged(ready, model):
    start = last_id()
    model.plan(llm.LLMError("the model replied with HTTP 500: boom"))
    assert agent.handle_message("ขายได้ 1,200 วันนี้") == "rules"
    assert [line.amount_thb for line in rows(db.IncomeLine)] == [1200]
    assert len([m for m in chat_since(start) if m.sender == "user"]) == 1  # not echoed twice
    assert [entry.detail["error"] for entry in rows(db.ActivityLog, kind="ai_unavailable")] == ["the model replied with HTTP 500: boom"]
    assert agent.status()["last_error"] == "the model replied with HTTP 500: boom"


def test_a_failure_after_the_model_has_acted_does_not_handle_the_message_twice(ready, model):
    model.plan(step("", call("record_income", amount_thb=1200, source="cash")), llm.LLMError("timeout"))
    assert agent.handle_message("ขายได้ 1,200 วันนี้") == "model"
    assert [line.amount_thb for line in rows(db.IncomeLine)] == [1200]


# --- The client and the routes ----------------------------------------------------------


def test_a_parameter_the_model_refuses_is_dropped_and_remembered(temp_app, monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(config, "OPENAI_MODEL", "old-model")
    monkeypatch.setattr(llm, "_refused", {})
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'reasoning_effort'"}})
        message = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "ping", "arguments": "{}"}}]}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(handler))
    assert agent.probe() == {"ok": True, "model": "old-model", "error": None}
    assert "reasoning_effort" in bodies[0] and "reasoning_effort" not in bodies[1] and bodies[1]["temperature"] == 0
    agent.probe()
    assert len(bodies) == 3 and "reasoning_effort" not in bodies[2]  # remembered, so no wasted call


def test_a_request_the_model_refuses_for_another_reason_is_an_error(temp_app, monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(llm, "_refused", {})
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(lambda request: httpx.Response(400, json={"error": {"message": "The model does not exist"}})))
    result = agent.probe()
    assert result["ok"] is False and "HTTP 400" in result["error"] and "test-key" not in result["error"]


def test_status_and_send_report_who_is_driving(client, monkeypatch):
    assert client.get("/api/ai/status").json()["driver"] == "rules"
    assert client.post("/api/chat/send", json={"text": "hello"}).json() == {"ok": True, "driver": "rules"}
    assert client.post("/api/ai/probe").json()["ok"] is False  # no key
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    status = client.get("/api/ai/status").json()
    assert status["driver"] == "model" and status["model"] == config.OPENAI_MODEL
    assert "start_share" in status["tools"] and "test-key" not in json.dumps(status)
    monkeypatch.setattr(config, "ALLOW_DEV_ENDPOINTS", False)
    assert client.post("/api/ai/probe").status_code == 403


def test_a_plain_text_reply_in_both_languages_is_split_by_language(ready, model):
    model.plan(step("สวัสดีค่ะ ยินดีช่วย\nHello, happy to help."))
    assert agent.handle_message("hi") == "model"
    text = rows(db.ChatMessage, worker_id=DEMO_WORKER_ID)[-1].payload["text"]
    assert text == {"th": "สวัสดีค่ะ ยินดีช่วย", "en": "Hello, happy to help."}

