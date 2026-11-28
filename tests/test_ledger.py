"""The ledger: money in and out, net figures, exports and the AI context."""
import csv
import io
import json
from datetime import datetime

import pytest

from lib import capture, clock, config, db, ledger, pipeline
from lib.types import DEMO_WORKER_ID

EVENING = datetime(2026, 11, 3, 18, 30, tzinfo=clock.BANGKOK)


@pytest.fixture()
def s(session):
    clock.set_now(session, EVENING)
    session.get(db.Worker, DEMO_WORKER_ID).consented_at = clock.now_iso(session)
    return session


def income(session, day, amount, label="Cash sales", source_type="self_declared"):
    return pipeline.add_income_line(
        session, label=label, amount_thb=amount, earned_on=day, source_type=source_type, source_name="Self-declared"
    )


@pytest.fixture()
def filled(s):
    income(s, "2026-11-03", 1200)
    capture.simulate_payment(s, 350, announce=False)  # today, payment-verified
    income(s, "2026-11-01", 800)
    income(s, "2026-10-20", 5000)
    ledger.add_expense(s, amount_thb=300, raw_text="จ่ายค่าของ 300")
    ledger.add_expense(s, amount_thb=200, spent_on="2026-11-01", raw_text="spent 200 on gas")
    ledger.add_expense(s, amount_thb=3000, spent_on="2026-10-01", label="Stall rent")
    return s


# --- Expenses ----------------------------------------------------------------


def test_expense_defaults_and_validation(s):
    expense = ledger.add_expense(s, amount_thb=300, raw_text="จ่ายค่าของ 300")
    assert (expense.label, expense.spent_on, expense.amount_thb) == ("Ingredients", "2026-11-03", 300)
    for bad in ({"amount_thb": 0}, {"amount_thb": -1}, {"amount_thb": 1.5}, {"amount_thb": True}, {"amount_thb": 10**9},
                {"amount_thb": 100, "spent_on": "tomorrow"}, {"amount_thb": 100, "spent_on": "2026-11-04"}):
        with pytest.raises(ledger.LedgerError):
            ledger.add_expense(s, **bad)
    assert ledger.remove_expense(s, expense.id).id == expense.id
    assert ledger.remove_expense(s, expense.id) is None


# --- Entries and totals -------------------------------------------------------


def test_entries_are_in_and_out_oldest_first(filled):
    items = ledger.entries(filled)
    assert [i["date"] for i in items] == sorted(i["date"] for i in items)
    assert {i["direction"] for i in items} == {"in", "out"}
    assert len(items) == 7
    assert [i["amount_thb"] for i in ledger.entries(filled, direction="out")] == [3000, 200, 300]
    assert sorted(i["amount_thb"] for i in ledger.entries(filled, start="2026-11-01", end="2026-11-01")) == [200, 800]
    for bad in ({"start": "x"}, {"start": "2026-11-03", "end": "2026-11-01"}, {"direction": "sideways"}):
        with pytest.raises(ledger.LedgerError):
            ledger.entries(filled, **bad)


def test_net_is_money_in_minus_money_out(filled):
    snap = ledger.snapshot(filled)
    assert snap["as_of"] == "2026-11-03"
    assert snap["today"] == {"in_thb": 1550, "out_thb": 300, "net_thb": 1250, "verified_in_thb": 350, "entries": 3, "statements_thb": 0}
    assert (snap["last_7_days"]["in_thb"], snap["last_7_days"]["out_thb"], snap["last_7_days"]["net_thb"]) == (2350, 500, 1850)
    assert snap["month_to_date"]["month"] == "2026-11" and snap["month_to_date"]["net_thb"] == 1850
    assert snap["all_time"]["net_thb"] == 7350 - 3500


def test_flagged_income_is_never_counted_and_statements_stay_out_of_daily_views(s):
    line = income(s, "2026-11-03", 900)
    monthly = income(s, "2026-11-03", 10200, label="Ride-hailing app payouts")
    # Set after both lines exist: adding a line re-runs verification, which rebuilds tiers.
    line.tier, line.counted = "flagged", False
    monthly.period_start, monthly.period_end = "2026-10-01", "2026-10-31"
    s.flush()
    snap = ledger.snapshot(s)
    assert snap["today"]["in_thb"] == 0  # one flagged, one a monthly statement
    assert snap["today"]["statements_thb"] == 10200  # said, not hidden
    assert snap["month_to_date"]["in_thb"] == 10200  # the statement counts in the month
    assert snap["all_time"]["in_thb"] == 10200


def test_history_by_month_week_and_day(filled):
    months = ledger.periods(filled, by="month")
    assert [(m["period"], m["in_thb"], m["out_thb"], m["net_thb"]) for m in months] == [
        ("2026-10", 5000, 3000, 2000),
        ("2026-11", 2350, 500, 1850),
    ]
    weeks = ledger.periods(filled, by="week")
    assert [w["period"] for w in weeks] == ["2026-09-28", "2026-10-19", "2026-10-26", "2026-11-02"]  # Mondays
    days = {d["period"]: d["net_thb"] for d in ledger.periods(filled, by="day")}
    assert days["2026-11-03"] == 1250 and days["2026-11-01"] == 600
    with pytest.raises(ledger.LedgerError):
        ledger.periods(filled, by="year")


# --- Exports and the AI context -----------------------------------------------


def test_json_lines_and_csv_hold_every_entry(filled):
    items = ledger.entries(filled)
    lines = [json.loads(line) for line in ledger.to_jsonl(items).splitlines()]
    assert len(lines) == 7 and lines[0]["date"] == "2026-10-01" and lines[0]["direction"] == "out"
    assert set(lines[0]) == {"date", "direction", "amount_thb", "label", "source", "tier", "counted", "covers_a_period", "note", "account", "recorded_at", "id"}
    rows = list(csv.DictReader(io.StringIO(ledger.to_csv(items))))
    assert len(rows) == 7 and rows[-1]["amount_thb"] in ("300", "350", "1200")


def test_csv_text_cannot_be_read_as_a_formula(s):
    ledger.add_expense(s, amount_thb=50, label="=HYPERLINK(1)")
    assert "'=HYPERLINK(1)" in ledger.to_csv(ledger.entries(s))


def test_ai_context_is_self_explaining_and_complete(filled):
    context = ledger.ai_context(filled)
    assert context["owner"] == "Somchai K." and context["currency"] == "THB"
    assert context["today"]["net_thb"] == 1250
    assert [m["period"] for m in context["by_month"]] == ["2026-10", "2026-11"]
    assert context["expenses_by_category_last_30_days"][0] == {"label": "Ingredients", "amount_thb": 300} or \
        {"label": "Ingredients", "amount_thb": 300} in context["expenses_by_category_last_30_days"]
    assert {"label": "Cash sales", "amount_thb": 7000} in context["income_by_source_last_30_days"]
    assert len(context["recent_entries"]) == 7
    assert context["full_history"]["entries"] == 7 and context["full_history"]["first_date"] == "2026-10-01"
    notes = " ".join(context["notes"])
    assert "self-declared" in notes and "not a credit decision" in notes and "counted=true" in notes
    json.dumps(context)  # plain JSON all the way down


def test_files_are_refreshed_only_when_something_changed(filled, temp_app):
    first = ledger.export_files(filled)
    assert set(first["changed"]) == {"ledger.jsonl", "ledger.csv", "ai_context.json"}
    folder = temp_app / "ledger"
    assert len((folder / "ledger.jsonl").read_text(encoding="utf-8").splitlines()) == 7
    assert json.loads((folder / "ai_context.json").read_text(encoding="utf-8"))["today"]["net_thb"] == 1250
    assert ledger.export_files(filled)["changed"] == []  # nothing new, nothing rewritten
    ledger.add_expense(filled, amount_thb=40, raw_text="ซื้อถุง 40")
    assert set(ledger.export_files(filled)["changed"]) == {"ledger.jsonl", "ledger.csv", "ai_context.json"}
    assert not list(folder.glob("*.tmp"))


# --- API ---------------------------------------------------------------------


def agree(client):
    client.get("/api/chat/messages")
    client.post("/api/chat/action", json={"action": "consent_agree"})
    client.post("/api/chat/action", json={"action": "contact_yes"})


def test_ledger_api(client):
    assert client.post("/api/expenses", json={"amount_thb": 300}).status_code == 409  # consent first
    agree(client)
    client.post("/api/chat/send", json={"text": "ขายได้ 1,200"})
    expense = client.post("/api/expenses", json={"amount_thb": 300, "note": "ค่าของ"}).json()
    assert (expense["direction"], expense["label"], expense["amount_thb"]) == ("out", "Ingredients", 300)

    body = client.get("/api/ledger").json()
    assert body["totals"] == {"in_thb": 1200, "out_thb": 300, "net_thb": 900, "verified_in_thb": 0, "entries": 2, "statements_thb": 0}
    assert body["count"] == 2 and body["truncated"] is False and body["snapshot"]["today"]["net_thb"] == 900
    assert client.get("/api/ledger?direction=out").json()["count"] == 1
    assert client.get("/api/ledger?limit=1").json()["truncated"] is True
    assert client.get("/api/ledger?start=nope").status_code == 422

    summary = client.get("/api/ledger/summary?by=month").json()
    assert summary["by"] == "month" and summary["items"][0]["net_thb"] == 900
    assert client.get("/api/ledger/summary?by=year").status_code == 422

    jsonl = client.get("/api/ledger.jsonl")
    assert jsonl.headers["content-type"].startswith("application/x-ndjson") and len(jsonl.text.splitlines()) == 2
    assert client.get("/api/ledger.csv").text.splitlines()[0].startswith("date,direction,amount_thb")
    assert client.get("/api/ai/context").json()["all_time"]["net_thb"] == 900
    assert client.get("/ledger").status_code == 200

    assert client.post("/api/expenses", json={"amount_thb": 0}).status_code == 422
    assert client.post("/api/expenses", json={"amount_thb": 50, "date": "2030-01-01"}).status_code == 422
    assert client.delete(f"/api/expenses/{expense['id']}").json() == {"ok": True}
    assert client.delete(f"/api/expenses/{expense['id']}").status_code == 404
    assert client.get("/api/ledger").json()["totals"]["net_thb"] == 1200


def test_the_ledger_is_current_the_moment_something_happens(client):
    agree(client)
    assert client.get("/api/ai/context").json()["full_history"]["entries"] == 0
    client.post("/api/dev/simulate-payment", json={"amount_thb": 350})
    client.post("/api/chat/send", json={"text": "จ่ายค่าของ 100"})
    context = client.get("/api/ai/context").json()
    assert context["today"] == {"in_thb": 350, "out_thb": 100, "net_thb": 250, "verified_in_thb": 350, "entries": 2, "statements_thb": 0}


def test_demo_data_has_history_in_and_out_and_reset_clears_it(client):
    seeded = client.post("/api/dev/seed").json()
    assert seeded["expenses"] > 90
    months = client.get("/api/ledger/summary?by=month").json()["items"]
    assert [m["period"] for m in months] == ["2026-08", "2026-09", "2026-10", "2026-11"]
    assert all(m["in_thb"] > m["out_thb"] > 0 for m in months[:3])  # a working business: money out, and a margin
    client.post("/api/dev/reset")
    assert client.get("/api/ledger").json()["count"] == 0
