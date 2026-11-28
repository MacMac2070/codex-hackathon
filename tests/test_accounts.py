"""Several bank accounts: link them, choose which one the QR pays into, and see
where each payment landed."""
import json
import sqlite3
from datetime import datetime

import pytest

from lib import accounts, agent, chat, clock, config, db, gateway, ledger, llm

EVENING = datetime(2026, 11, 3, 18, 30, tzinfo=clock.BANGKOK)


@pytest.fixture()
def s(session):
    clock.set_now(session, EVENING)
    chat.handle_action(session, "consent_agree")
    return session


def link(session, bank="KBANK", last4="1234", **extra):
    return accounts.link(session, bank=bank, last4=last4, promptpay_kind="phone", promptpay_last4="5678", **extra)


# --- Linking and choosing -------------------------------------------------------


def test_the_first_account_is_the_default_and_goes_on_the_qr(s):
    first = link(s)
    second = link(s, "SCB", "5521")
    assert (first.is_default, first.on_qr) == (True, True)
    assert (second.is_default, second.on_qr) == (False, False)
    assert accounts.label(first)["en"] == "KBank ****1234"


def test_linking_keeps_only_the_last_four_digits_and_checks_its_input(s):
    with pytest.raises(accounts.AccountError):
        link(s, last4="123-456-7890")  # a full number is refused
    with pytest.raises(accounts.AccountError):
        link(s, bank="NOTABANK")
    link(s)
    with pytest.raises(accounts.AccountError):
        link(s)  # the same account twice


def test_nothing_is_linked_before_consent(session):
    with pytest.raises(accounts.AccountError) as refused:
        link(session)
    assert refused.value.status_code == 409


def test_choosing_the_default_and_the_qr_accounts(s):
    kbank, scb, ktb = link(s), link(s, "SCB", "5521"), link(s, "KTB", "8830")
    accounts.set_default(s, scb.id)
    assert accounts.default(s).id == scb.id and scb.on_qr  # the default is always on the QR
    with pytest.raises(accounts.AccountError):
        accounts.set_on_qr(s, scb.id, False)  # the default cannot leave the QR
    accounts.set_on_qr(s, ktb.id, True)
    assert {a.id for a in accounts.on_qr(s)} == {kbank.id, scb.id, ktb.id}
    fourth = link(s, "BBL", "4444")
    with pytest.raises(accounts.AccountError):
        accounts.set_on_qr(s, fourth.id, True)  # at most three on the QR


def test_unlinking_the_default_passes_it_on(s):
    kbank, scb = link(s), link(s, "SCB", "5521")
    accounts.unlink(s, kbank.id)
    assert accounts.default(s).id == scb.id and scb.on_qr


def test_an_account_can_be_found_from_the_owners_words(s):
    link(s)
    scb = link(s, "SCB", "5521", nickname="Delivery bag QR")
    for words in ("SCB", "the delivery bag qr", "ending 5521", "siam commercial"):
        assert accounts.resolve(s, words).id == scb.id
    assert accounts.resolve(s, "krungsri") is None


# --- Payments land in the chosen account -----------------------------------------


def test_a_qr_pays_into_the_default_unless_another_is_chosen(s):
    kbank, scb = link(s), link(s, "SCB", "5521")
    assert gateway.create_charge(s, 100).account_id == kbank.id
    assert gateway.create_charge(s, 100, account_id=scb.id).account_id == scb.id
    with pytest.raises(gateway.GatewayError):
        gateway.create_charge(s, 100, account_id="acct_nope")


def test_charges_still_work_with_no_account_linked(s):
    assert gateway.create_charge(s, 100).account_id is None


def test_the_recorded_income_remembers_its_account(client):
    client.get("/api/chat/messages")
    client.post("/api/chat/action", json={"action": "consent_agree"})
    client.post("/api/accounts", json={"bank": "KBANK", "last4": "1234", "promptpay_last4": "5678"})
    scb = client.post("/api/accounts", json={"bank": "SCB", "last4": "5521", "promptpay_kind": "none"}).json()
    client.patch(f"/api/accounts/{scb['id']}", json={"on_qr": True})

    paid = client.post("/api/gateway/stall/pay", json={"amount_thb": 80, "account_id": scb["id"]}).json()
    with db.session_scope() as session:
        assert session.get(db.IncomeLine, paid["line_id"]).account_id == scb["id"]
    assert client.get(f"/api/gateway/stall/qr.svg?account={scb['id']}").status_code == 200

    client.patch(f"/api/accounts/{scb['id']}", json={"on_qr": False})
    refused = client.post("/api/gateway/stall/pay", json={"amount_thb": 80, "account_id": scb["id"]})
    assert refused.status_code == 422  # a QR that is no longer on the stall
    assert client.get(f"/api/gateway/stall/qr.svg?account={scb['id']}").status_code == 404


def test_the_qr_card_offers_a_switch_and_switching_replaces_the_qr(s):
    link(s)
    scb = link(s, "SCB", "5521")
    chat.handle_action(s, "charge:120")
    card = s.query(db.ChatMessage).filter_by(kind="payment_request").one().payload
    assert card["account"]["en"] == "KBank ****1234"
    assert [o["account_id"] for o in card["switch"]] == [scb.id]

    chat.handle_action(s, f"charge_switch:{card['charge_id']}:{scb.id}")
    old = s.get(db.Charge, card["charge_id"])
    cards = s.query(db.ChatMessage).filter_by(kind="payment_request").order_by(db.ChatMessage.id).all()
    assert old.status == "expired" and cards[0].payload["status"] == "expired"
    new = s.get(db.Charge, cards[-1].payload["charge_id"])
    assert (new.amount_thb, new.account_id) == (120, scb.id)


# --- Where the money landed -----------------------------------------------------------


def test_the_summary_and_ledger_split_money_in_by_account(s):
    kbank, scb = link(s), link(s, "SCB", "5521")
    for amount, account in ((100, kbank), (60, scb), (40, scb)):
        event = gateway.pay(s, gateway.create_charge(s, amount, account_id=account.id).id, "Khun Mai")
        s.commit()
        gateway.deliver(event)
    split = {row["label"]: row["in_thb"] for row in accounts.money_in_by_account(s)}
    assert split == {"KBank ****1234": 100, "SCB ****5521": 100}
    entries = [e for e in ledger.entries(s) if e["direction"] == "in"]
    assert sorted(e["account"] for e in entries) == ["KBank ****1234", "SCB ****5521", "SCB ****5521"]
    context = ledger.ai_context(s)
    assert [a["account"] for a in context["bank_accounts"]] == ["KBank ****1234", "SCB ****5521"]
    assert {r["account"]: r["in_thb"] for r in context["income_by_account_last_30_days"]} == split
    card = chat.summary_card(s).payload
    assert any(row["label"]["en"] == "Into SCB ****5521 (7 days)" and row["value"] == "฿100" for row in card["rows"])


def test_demo_data_links_three_accounts_and_files_weekend_qr_under_scb(client):
    client.post("/api/dev/seed")
    listed = client.get("/api/accounts").json()["items"]
    assert [(a["label"], a["is_default"], a["on_qr"]) for a in listed] == [
        ("KBank ****1234", True, True),
        ("SCB ****5521", False, False),
        ("Krungthai ****8830", False, False),
    ]
    with db.session_scope() as session:
        split = {row["label"]: row["in_thb"] for row in accounts.money_in_by_account(session)}
    assert split["KBank ****1234"] > 0 and split["SCB ****5521"] > 0


# --- The model can name an account ---------------------------------------------------


def test_the_model_can_take_a_payment_into_a_named_account(s, monkeypatch):
    link(s)
    scb = link(s, "SCB", "5521")
    s.commit()
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    arguments = {"amount_thb": 150, "account": "SCB"}
    steps = [
        {
            "content": "",
            "tool_calls": [{"id": "c1", "name": "take_payment", "arguments": arguments}],
            "raw": {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "take_payment", "arguments": json.dumps(arguments)}}]},
        },
        {"content": json.dumps({"th": "", "en": ""}), "tool_calls": [], "raw": {}},
    ]
    monkeypatch.setattr(llm, "chat_with_tools", lambda messages, tools, timeout=20: steps.pop(0))
    agent.handle_message("customer wants to pay 150 into my SCB account")
    with db.session_scope() as session:
        charge = session.query(db.Charge).one()
    assert (charge.amount_thb, charge.account_id) == (150, scb.id)


# --- An older database gets the new columns ---------------------------------------------


def test_an_older_database_is_upgraded_in_place(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE charge (id VARCHAR PRIMARY KEY, worker_id VARCHAR, amount_thb INTEGER, status VARCHAR, "
        "payer_name VARCHAR, created_at VARCHAR, expires_at VARCHAR, paid_at VARCHAR)"
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "INSTANCE_DIR", tmp_path)
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads")
    db.configure(f"sqlite:///{path}")
    try:
        db.init_db()
        columns = {row[1] for row in sqlite3.connect(path).execute("PRAGMA table_info(charge)")}
        assert "account_id" in columns
    finally:
        db.configure(f"sqlite:///{tmp_path / 'closed.db'}")


def test_the_summary_can_show_one_account_or_all(client):
    client.post("/api/dev/seed")
    linked = {a["label"]: a["id"] for a in client.get("/api/accounts").json()["items"]}
    every = client.get("/api/ledger?limit=5000").json()
    scb = client.get(f"/api/ledger?limit=5000&account={linked['SCB ****5521']}").json()

    assert scb["account"] == linked["SCB ****5521"] and len(scb["accounts"]) == 3
    assert scb["items"] and all(i["direction"] == "in" and i["account"] == "SCB ****5521" for i in scb["items"])
    assert scb["snapshot"]["all_time"]["out_thb"] == 0  # expenses belong to no account
    assert scb["snapshot"]["all_time"]["in_thb"] == sum(i["amount_thb"] for i in scb["items"] if i["counted"])
    assert scb["snapshot"]["all_time"]["in_thb"] < every["snapshot"]["all_time"]["in_thb"]

    months = client.get(f"/api/ledger/summary?by=month&account={linked['SCB ****5521']}").json()["items"]
    assert sum(m["in_thb"] for m in months) == scb["snapshot"]["all_time"]["in_thb"]
    assert client.get("/api/ledger?account=all").json()["account"] is None
    assert client.get("/api/ledger?account=acct_nope").status_code == 404
