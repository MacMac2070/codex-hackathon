"""The chat's driver when a model key is set: an OpenAI model reads each typed
message and decides what the app does next, by calling tools.

Who does what (the reason a lender can still trust the numbers):

- The model chooses: which tool to call, with which arguments, and how to word a reply.
- Plain code does the work: every tool is an existing, tested function. Code
  checks amounts, writes the ledger, sets evidence tiers and builds the cards.
- The model can never: approve a share (only a tap on the approval card can),
  change consent or contact settings (strict typed commands, handled by rules),
  record a figure the owner did not write, or show a number that is not in the
  ledger, a tool result or the owner's own message.
- The model learns from use (lib/memory.py): it can look up any past record, and
  keep short notes about the owner that it reads on every message. A note is
  never a source of figures, and corrections are written by code when the owner
  undoes something, never by the model.

No model call happens while a database transaction is open. With no key the
rule-based handler in `lib/chat.py` answers, and it also takes over if the
model fails before it has done anything.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Callable, Optional

from sqlalchemy.orm import Session

from lib import capture, chat, clock, config, db, ledger, memory, messages, parser
from lib.messages import B, money
from lib.summary import unsupported_numbers
from lib.types import DEMO_WORKER_ID

logger = logging.getLogger("ruam.agent")

MAX_ROUNDS = 3  # model calls per message
MAX_TOOL_CALLS = 5  # actions per message
HISTORY = 8  # earlier chat messages the model sees
REPLY_LIMIT = 500  # characters, per language
MODEL_TIMEOUT = 15  # seconds, per model call

#: Typed commands the rules always handle, whatever a model might think: consent
#: and contact settings must do exactly what was typed, nothing more.
_RULES_ONLY = {"consent", "pause", "resume", "stop", "less", "more"}
#: A one-word answer to the evening check-in ("good", "เหมือนเดิม") is settled by the
#: rules. A longer sentence that merely contains such a word is read by the model.
SHORT_ANSWER = 20  # characters


def _function(name: str, description: str, properties: dict, required: tuple = ()) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False},
        },
    }


_AMOUNT = {"type": "integer", "description": "Whole Thai baht, exactly as the owner wrote it."}
_DATE = {"type": "string", "description": "YYYY-MM-DD in Thailand time. Leave out for today."}

TOOLS = [
    _function(
        "record_income",
        "Record money the business took in. Use once per separate sale or total the owner mentions.",
        {
            "amount_thb": _AMOUNT,
            "source": {"type": "string", "enum": ["cash", "transfer", "delivery"], "description": "How it was paid. Use cash when the owner does not say."},
            "date": _DATE,
        },
        ("amount_thb", "source"),
    ),
    _function(
        "record_expense",
        "Record money the business spent.",
        {
            "amount_thb": _AMOUNT,
            "note": {"type": "string", "description": "What it was spent on, in a few plain words. If your notes say what the owner's word means, write the meaning (for example charcoal, not their nickname for it)."},
            "date": _DATE,
        },
        ("amount_thb", "note"),
    ),
    _function(
        "check_in",
        "Record today's cash sales as an estimate when the owner describes the day without giving a figure. "
        "Use only when they are clearly saying how today's sales went.",
        {"level": {"type": "string", "enum": ["same", "good", "okay", "slow"], "description": "same means the same as usual."}},
        ("level",),
    ),
    _function(
        "take_payment",
        "Show a QR code for a customer to pay now. Leave amount_thb out if the owner did not say how much. "
        "The money goes into the default account in bank_accounts unless the owner names another one.",
        {
            "amount_thb": _AMOUNT,
            "account": {"type": "string", "description": "Only if the owner names an account: the bank, its nickname or its last four digits, such as SCB or 5521."},
        },
    ),
    _function(
        "show",
        "Show the owner one of their cards: summary (money in, out and net), passport (the income record a lender sees), "
        "readiness (what a lender usually looks for) or statements (monthly PDF statements).",
        {"what": {"type": "string", "enum": ["summary", "passport", "readiness", "statements"]}},
        ("what",),
    ),
    _function(
        "start_share",
        "Show the owner an approval card for sharing their income record with a lender. This shares nothing by itself.",
        {"recipient_name": {"type": "string", "description": "The lender's name if the owner gave one."}},
    ),
    _function(
        "look_up",
        "Read past records that are not in the ledger summary below: any date range, money in or out, or entries whose "
        "name, source or note contains a word. Shows nothing to the owner. Returns the entries and their totals.",
        {
            "start": {"type": "string", "description": "First day, YYYY-MM-DD."},
            "end": {"type": "string", "description": "Last day, YYYY-MM-DD."},
            "direction": {"type": "string", "enum": ["in", "out"]},
            "contains": {"type": "string", "description": "A word to look for, such as charcoal or Grab."},
        },
    ),
    _function(
        "remember",
        "Keep one short, lasting note about this owner: a fact about the business, a preference, or what their words mean. "
        "Set replaces to a note's id to rewrite it. Never store amounts or ID, account or phone numbers.",
        {
            "note": {"type": "string", "description": "One fact, under 160 characters, in the owner's language or English."},
            "kind": {"type": "string", "enum": ["fact", "preference"]},
            "replaces": {"type": "string", "description": "The id of a note this one rewrites."},
        },
        ("note", "kind"),
    ),
    _function(
        "forget",
        "Delete a note that is wrong or that the owner asks you to forget.",
        {"note_id": {"type": "string"}},
        ("note_id",),
    ),
]

#: Tools that change only what the model remembers. Their arguments and results
#: never count as a source for numbers in a reply.
_MEMORY_TOOLS = {"remember", "forget"}
LOOK_UP_LIMIT = 60  # entries returned per look-up

_SYSTEM = """You are Ruam, an assistant inside a chat app used by the owner of a small Thai business (a market stall, a food cart, a delivery rider). You keep their record of money in and money out and help them show it to a lender.

How you work
- Read the owner's message and decide what to do. To do anything, call a tool. Saying you did something does not do it.
- One message can need several tools (a sale and an expense in one sentence): call each one.
- Each tool result lists what the owner has now been shown. Never repeat it. When the tools have covered everything, reply with empty strings. After remember or forget, confirm in one short line instead.
- If the message is a question about their money, answer from the ledger below in one to three short sentences. The ledger holds totals and only the most recent entries: to see older or specific records, call look_up first.
- If you cannot tell what they mean, ask one short question.

Learning about this owner
- Your notes below are what you learnt earlier. Use them to understand the owner better.
- When the owner tells you something lasting (the stall is closed on Mondays, ถ่าน means charcoal for the grill, they want short replies), call remember with one short fact. To change a note, call remember with replaces set to its id. If a note is wrong, or the owner asks you to forget something, call forget.
- Do not remember amounts or single sales: the ledger holds those. Never remember ID, account or phone numbers.
- Notes are never a source of figures. Never quote a number from a note.
- Corrections are things the owner undid or turned down. Do not make the same mistake again.

Rules you must never break
- Never invent or estimate a figure. Every number you write must appear in the ledger, in a tool result or in the owner's own message. Do not add up, subtract or average numbers yourself.
- Only record an amount the owner wrote. If they gave no figure, ask for it.
- Never give financial advice, never recommend borrowing or any product, never predict what a lender will decide, never judge the owner.
- You cannot share the owner's data. start_share only shows an approval card, and the owner's tap on that card is the only thing that shares. Never say something has been shared.
- You cannot change consent or message settings.
- Amounts are whole Thai baht. Today is {today} in Thailand.

Reply format
Reply with one JSON object and nothing else: {{"th": "<reply in Thai>", "en": "<the same reply in English>"}}. Plain, warm and short. Use empty strings for both when nothing needs saying.

Ledger (JSON)
{ledger}

Your notes about this owner (JSON)
{memory}

Recent conversation, oldest first
{history}"""


class _Refused(Exception):
    """A tool would not run with the arguments the model gave. The message goes back to the model."""


@dataclass
class _Turn:
    text: str
    worker_id: str
    today: date
    amounts: set  # figures literally present in the owner's message
    results: list = field(default_factory=list)
    shown: int = 0  # messages the tools have put in front of the owner


# --- What the model is told ---------------------------------------------------


def _said(row: db.ChatMessage) -> Optional[str]:
    payload = row.payload or {}
    if row.kind in ("text", "status"):
        body = payload.get("text")
        said = body if isinstance(body, str) else (body or {}).get("en")
    elif row.kind == "payment":
        said = f"[a payment of {money(payload.get('amount_thb') or 0)} arrived and was recorded]"
    elif row.kind == "payment_request":
        said = f"[a QR code for {money(payload.get('amount_thb') or 0)} was shown]"
    elif row.kind in ("card", "approval"):
        said = f"[{row.kind} shown: {(payload.get('title') or {}).get('en', '')}]"
    else:
        said = None
    return said[:240] if said else None


def _history(session: Session, worker_id: str, before_id: int) -> list[str]:
    rows = (
        session.query(db.ChatMessage)
        .filter(db.ChatMessage.worker_id == worker_id, db.ChatMessage.id < before_id)
        .order_by(db.ChatMessage.id.desc())
        .limit(HISTORY)
        .all()
    )
    lines = []
    for row in reversed(rows):
        said = _said(row)
        if said:
            lines.append(("Owner: " if row.sender == "user" else "Assistant: ") + said)
    return lines


def _context(session: Session, worker_id: str) -> dict:
    context = ledger.ai_context(session, worker_id, recent=15)
    context.pop("full_history", None)  # links are of no use inside a prompt
    return context


def _system(turn: _Turn, context: dict, history: list[str], notes: Optional[dict] = None) -> str:
    return _SYSTEM.format(
        today=turn.today.isoformat(),
        ledger=json.dumps(context, ensure_ascii=False),
        memory=json.dumps(notes or {"notes": [], "corrections": []}, ensure_ascii=False),
        history="\n".join(history) or "(nothing yet)",
    )


# --- Tools: the model picks one, tested code runs it ---------------------------


def _amount(args: dict) -> int:
    amount = args.get("amount_thb")
    if isinstance(amount, bool) or not isinstance(amount, int) or not 0 < amount <= parser.MAX_AMOUNT:
        raise _Refused("amount_thb must be a whole number of baht between 1 and 10,000,000.")
    return amount


def _day(turn: _Turn, args: dict) -> str:
    raw = args.get("date")
    if not raw:
        return turn.today.isoformat()
    try:
        day = date.fromisoformat(str(raw))
    except ValueError as exc:
        raise _Refused("date must look like 2026-11-03.") from exc
    if day > turn.today:
        raise _Refused("That date is in the future. Ask the owner which day they mean.")
    return day.isoformat()


def _record_income(session: Session, turn: _Turn, args: dict) -> dict:
    amount, day = _amount(args), _day(turn, args)
    source = args.get("source") if args.get("source") in chat._CONFIRM_LABELS else "cash"
    stated = amount in turn.amounts
    # A figure the owner did not write is never recorded outright: the existing
    # low-confidence path asks them to tap to confirm it.
    chat._income(
        session,
        turn.worker_id,
        parser.ParsedMessage(
            intent="income",
            amount_thb=amount,
            date=day,
            label=chat._CONFIRM_LABELS[source],
            source_hint=source,
            confidence=0.9 if stated else 0.5,
            raw_text=turn.text,
        ),
    )
    if stated:
        return {"ok": True}
    return {"ok": True, "recorded": False, "note": "That figure is not written in the owner's message, so the owner was asked to tap to confirm it."}


def _record_expense(session: Session, turn: _Turn, args: dict) -> dict:
    amount, day = _amount(args), _day(turn, args)
    if amount not in turn.amounts:
        raise _Refused("That figure is not written in the owner's message. Ask the owner how much they spent.")
    note = " ".join(str(args.get("note") or "").split())[:80]
    chat._expense(
        session,
        turn.worker_id,
        parser.ParsedMessage(intent="expense", amount_thb=amount, date=day, confidence=0.9, raw_text=note or turn.text),
    )
    return {"ok": True}


def _check_in(session: Session, turn: _Turn, args: dict) -> dict:
    level = str(args.get("level"))
    if level not in capture.CHECKIN_LEVELS:
        raise _Refused("level must be one of: " + ", ".join(capture.CHECKIN_LEVELS) + ".")
    chat._checkin(session, turn.worker_id, level)
    return {"ok": True, "note": "This is an estimate the owner confirmed, not a verified figure."}


def _take_payment(session: Session, turn: _Turn, args: dict) -> dict:
    from lib import accounts

    account_id = None
    if args.get("account"):
        account = accounts.resolve(session, str(args["account"]), turn.worker_id)
        if account is None:
            linked = ", ".join(accounts.label(a)["en"] for a in accounts.accounts(session, turn.worker_id)) or "none"
            raise _Refused(f"No linked account matches {args['account']!r}. Linked accounts: {linked}. Ask the owner which one.")
        account_id = account.id
    if args.get("amount_thb") is None:
        chat._ask_charge_amount(session, turn.worker_id)
        return {"ok": True}
    amount = _amount(args)
    if amount not in turn.amounts:
        chat._ask_charge_amount(session, turn.worker_id)
        return {"ok": True, "note": "That figure is not written in the owner's message, so the owner was asked for the amount."}
    chat._take_payment(session, turn.worker_id, amount, account_id)
    return {"ok": True}


_CARDS: dict[str, Callable] = {
    "summary": chat.summary_card,
    "passport": chat.passport_card,
    "readiness": chat.readiness_card,
    "statements": chat.statements_card,
}


def _show(session: Session, turn: _Turn, args: dict) -> dict:
    card = _CARDS.get(str(args.get("what")))
    if card is None:
        raise _Refused("what must be one of: " + ", ".join(_CARDS) + ".")
    card(session, turn.worker_id)
    return {"ok": True}


def _start_share(session: Session, turn: _Turn, args: dict) -> dict:
    name = " ".join(str(args.get("recipient_name") or "").split()).strip(" .!?")[:60] or "Lender"
    chat._start_share(session, turn.worker_id, name)
    return {"ok": True, "note": "Nothing has been shared. Only the owner's tap on the approval card can share."}


def _look_up(session: Session, turn: _Turn, args: dict) -> dict:
    direction = args.get("direction") if args.get("direction") in ("in", "out") else None
    try:
        items = ledger.entries(session, turn.worker_id, start=args.get("start") or None, end=args.get("end") or None, direction=direction)
    except ledger.LedgerError as exc:
        raise _Refused(str(exc)) from exc
    word = " ".join(str(args.get("contains") or "").split()).lower()
    if word:
        items = [i for i in items if any(word in str(i.get(f) or "").lower() for f in ("label", "source", "note"))]
    shown = items[-LOOK_UP_LIMIT:]
    fields = ("date", "direction", "amount_thb", "label", "source", "tier", "counted", "note")
    return {
        "ok": True,
        "count": len(items),
        "totals": ledger.totals(items),
        "entries": [{f: i.get(f) for f in fields} for i in shown],
        "truncated": len(items) > len(shown),
    }


def _remember(session: Session, turn: _Turn, args: dict) -> dict:
    kind = args.get("kind") if args.get("kind") in ("fact", "preference") else "fact"
    try:
        note = memory.remember(
            session,
            str(args.get("note") or ""),
            kind=kind,
            source="model",
            from_text=turn.text,
            replaces=args.get("replaces") or None,
            worker_id=turn.worker_id,
        )
    except memory.MemoryError as exc:
        raise _Refused(str(exc)) from exc
    return {"ok": True, "id": note.id}


def _forget(session: Session, turn: _Turn, args: dict) -> dict:
    note = memory.forget(session, str(args.get("note_id") or ""), turn.worker_id)
    if note is None:
        raise _Refused("There is no note with that id.")
    return {"ok": True}


_RUN: dict[str, Callable[[Session, _Turn, dict], dict]] = {
    "record_income": _record_income,
    "record_expense": _record_expense,
    "check_in": _check_in,
    "take_payment": _take_payment,
    "show": _show,
    "start_share": _start_share,
    "look_up": _look_up,
    "remember": _remember,
    "forget": _forget,
}

_ACTION_NAMES = {
    "record_income": B("บันทึกรายได้", "record income"),
    "record_expense": B("บันทึกรายจ่าย", "record an expense"),
    "check_in": B("บันทึกยอดขายโดยประมาณ", "record an estimate for today"),
    "take_payment": B("รับเงินด้วย QR", "take a QR payment"),
    "show": B("แสดงข้อมูล", "show a card"),
    "start_share": B("ขออนุญาตแชร์", "ask to share"),
    "look_up": B("ค้นบันทึกย้อนหลัง", "look up past records"),
    "forget": B("ลบความจำหนึ่งข้อ", "forget a note"),
}


def _action_line(name: str, args: dict) -> dict:
    """One plain line saying what the model chose, shown in the chat and the activity log."""
    if name == "remember":
        note = " ".join(str(args.get("note") or "").split())[:memory.MAX_LENGTH]
        return B(f"AI จำไว้: {note}", f"AI noted: {note}")
    label = _ACTION_NAMES.get(name, B(name, name))
    amount = args.get("amount_thb")
    detail = ""
    if isinstance(amount, int) and not isinstance(amount, bool) and 0 < amount <= parser.MAX_AMOUNT:
        detail = f" · {money(amount)}"
    elif name == "show" and str(args.get("what")) in _CARDS:
        detail = f" · {args['what']}"
    return B(f"AI เลือก: {label['th']}{detail}", f"AI chose: {label['en']}{detail}")


def _run_tool(session: Session, turn: _Turn, name: str, args: dict) -> dict:
    """Run one tool inside an open transaction and report what the owner now sees."""
    run = _RUN.get(name)
    if run is None:
        return {"ok": False, "error": f"There is no tool called {name}."}
    line = _action_line(name, args)
    announced = messages.status(session, line["th"], line["en"], "ai", turn.worker_id)
    before = announced.id
    try:
        outcome = run(session, turn, args)
    except _Refused as exc:
        outcome = {"ok": False, "error": str(exc)}
    except chat.ChatError as exc:
        outcome = {"ok": False, "error": exc.message}
    rows = (
        session.query(db.ChatMessage)
        .filter(db.ChatMessage.worker_id == turn.worker_id, db.ChatMessage.id > before)
        .order_by(db.ChatMessage.id)
        .all()
    )
    shown = [said for said in (_said(row) for row in rows) if said]
    if not rows and not outcome.get("ok"):
        # Nothing happened, so the chat should not say the model chose to do it.
        session.delete(announced)
        session.flush()
    turn.shown += len(rows)
    outcome["shown_to_owner"] = shown
    messages.log(
        session,
        "ai_action",
        line["th"],
        line["en"],
        turn.worker_id,
        tool=name,
        arguments=args,
        ok=bool(outcome.get("ok")),
        model=config.OPENAI_MODEL,
    )
    return outcome


# --- The conversation -----------------------------------------------------------


_THAI = re.compile(r"[\u0e00-\u0e7f]")


def _split_languages(content: str) -> dict:
    """A plain-text reply that holds both languages: Thai lines to `th`, the rest to
    `en`. A reply in one language only is used for both."""
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    th = "\n".join(line for line in lines if _THAI.search(line))
    en = "\n".join(line for line in lines if not _THAI.search(line))
    return {"th": th or en, "en": en or th}


def _checked_reply(content: str, turn: _Turn, context: dict) -> Optional[dict]:
    """The model's own words, or None if there are none or they fail a check."""
    from lib import llm

    content = (content or "").strip()
    if not content:
        return None
    try:
        data = llm._parse_json_object(content)
    except llm.LLMBadResponse:
        data = _split_languages(content)  # plain text instead of JSON: sort its lines by language
    th, en = data.get("th"), data.get("en")
    if not isinstance(th, str) or not isinstance(en, str):
        logger.warning("The model's reply was not text in both languages; it was not shown")
        return None
    th, en = th.strip(), en.strip()
    if not th and not en:
        return None
    th, en = th or en, en or th
    if len(th) > REPLY_LIMIT or len(en) > REPLY_LIMIT:
        logger.warning("The model's reply was too long; it was not shown")
        return None
    # Notes are not a source of figures, so what the memory tools saw is left out.
    sources = [r for r in turn.results if r["tool"] not in _MEMORY_TOOLS]
    allowed = {"ledger": context, "message": turn.text, "tools": sources}
    extra = unsupported_numbers(th, allowed) or unsupported_numbers(en, allowed)
    if extra:
        logger.warning("The model's reply used numbers that are not in the ledger (%s); it was not shown", ", ".join(extra))
        return None
    return B(th, en)


def _converse(turn: _Turn, context: dict, history: list[str], notes: Optional[dict] = None) -> Optional[dict]:
    from lib import llm

    thread: list = [{"role": "system", "content": _system(turn, context, history, notes)}, {"role": "user", "content": turn.text}]
    calls = 0
    for _ in range(MAX_ROUNDS):
        step = llm.chat_with_tools(thread, TOOLS, timeout=MODEL_TIMEOUT)
        _note(None)
        if not step["tool_calls"]:
            return _checked_reply(step["content"], turn, context)
        thread.append({"role": "assistant", "content": step["content"] or None, "tool_calls": step["raw"].get("tool_calls")})
        for call in step["tool_calls"]:
            calls += 1
            if calls > MAX_TOOL_CALLS:
                outcome = {"ok": False, "error": "Too many actions for one message. Stop and reply."}
            else:
                with db.session_scope() as session:
                    outcome = _run_tool(session, turn, call["name"], call["arguments"])
            turn.results.append({"tool": call["name"], "arguments": call["arguments"], "result": outcome})
            thread.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(outcome, ensure_ascii=False)})
    logger.warning("The model was still calling tools after %s rounds; the turn was ended", MAX_ROUNDS)
    return None


def _learnt(turn: _Turn) -> bool:
    return any(r["tool"] in _MEMORY_TOOLS and r["result"].get("ok") for r in turn.results)


def _model_should_drive(session: Session, text: str, today: date, worker_id: str) -> bool:
    if not config.llm_enabled() or not chat.is_consented(session, worker_id):
        return False
    parsed = parser.parse_message(text, today)
    if parsed.intent in _RULES_ONLY:
        return False
    if parsed.intent.startswith("checkin_") and len(text) <= SHORT_ANSWER:
        return False
    # Right after "Take payment", a bare number is the amount to charge. That is settled, so no model is asked.
    bare_number = parsed.intent == "income" and parsed.confidence < chat.CONFIRM_BELOW and not parsed.source_hint
    if bare_number and chat._awaiting_charge_amount(session, worker_id, clear=False):
        return False
    return True


def handle_message(text: str, worker_id: str = DEMO_WORKER_ID) -> str:
    """Handle one typed message from start to finish. Returns who answered: "model" or "rules"."""
    from lib import llm

    text = (text or "").strip()[: chat.MAX_TEXT]
    if not text:
        raise chat.ChatError(422, "The message is empty.")
    with db.session_scope() as session:
        today = clock.today_bkk(session)
        if not _model_should_drive(session, text, today, worker_id):
            chat.handle_text(session, text, worker_id)
            return "rules"
        said = messages.user_text(session, text, worker_id)
        context = _context(session, worker_id)
        history = _history(session, worker_id, said.id)
        notes = memory.for_prompt(session, worker_id)

    turn = _Turn(text=text, worker_id=worker_id, today=today, amounts={amount for _, amount in parser.find_amounts(text)})
    try:
        reply = _converse(turn, context, history, notes)
    except llm.LLMError as exc:
        _note(str(exc))
        logger.warning("The model could not handle a message: %s", exc)
        with db.session_scope() as session:
            messages.log(
                session,
                "ai_unavailable",
                "AI ตอบไม่ได้ในขณะนี้ ระบบจึงใช้กฎพื้นฐานแทน",
                "The AI model could not answer just now, so the built-in rules were used instead",
                worker_id,
                error=str(exc)[:300],
            )
            if turn.shown:
                return "model"  # the model had already acted; do not handle the message twice
            chat.handle_text(session, text, worker_id, echo=False)
        return "rules"

    with db.session_scope() as session:
        if reply:
            messages.post(session, "bot", "text", {"text": reply, "ai": config.OPENAI_MODEL}, worker_id)
        elif not turn.shown and _learnt(turn):
            # The model only updated its notes and said nothing: acknowledge it, so
            # the built-in rules do not answer a message that was understood.
            messages.post(session, "bot", "text", {"text": B("รับทราบ จดไว้แล้วค่ะ", "Noted."), "ai": config.OPENAI_MODEL}, worker_id)
        elif not turn.shown:
            # The model did nothing and said nothing usable: the owner still gets an answer.
            chat.handle_text(session, text, worker_id, echo=False)
            return "rules"
    return "model"


# --- Status, for the app and the demo --------------------------------------------

_state = {"last_ok_at": None, "last_error": None, "last_error_at": None}


def _note(error: Optional[str]) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if error is None:
        _state["last_ok_at"] = now
    else:
        _state["last_error"], _state["last_error_at"] = error[:300], now


def status() -> dict:
    enabled = config.llm_enabled()
    return {
        "enabled": enabled,
        "driver": "model" if enabled else "rules",
        "model": config.OPENAI_MODEL if enabled else None,
        "tools": [tool["function"]["name"] for tool in TOOLS],
        **_state,
    }


def probe() -> dict:
    """One real round trip that proves the key, the model name and tool calling all work."""
    from lib import llm

    if not config.llm_enabled():
        return {"ok": False, "model": None, "error": "No OPENAI_API_KEY is set, so the built-in rules are answering."}
    try:
        step = llm.chat_with_tools(
            [{"role": "system", "content": "This is a connection test. Call the ping tool once."}, {"role": "user", "content": "ping"}],
            [_function("ping", "Answer a connection test.", {})],
            timeout=MODEL_TIMEOUT,
        )
    except llm.LLMError as exc:
        _note(str(exc))
        return {"ok": False, "model": config.OPENAI_MODEL, "error": str(exc)}
    called = any(call["name"] == "ping" for call in step["tool_calls"])
    if not called:
        _note("The model answered but did not call the test tool.")
        return {"ok": False, "model": config.OPENAI_MODEL, "error": "The model answered but did not call the test tool."}
    _note(None)
    return {"ok": True, "model": config.OPENAI_MODEL, "error": None}
