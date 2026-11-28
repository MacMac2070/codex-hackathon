"""mock_data.json is the one file of mock data, and the app really reads it."""
import json
import sys

import pytest

from lib import config, loans, mockdata

sys.path.insert(0, str(config.ROOT / "scripts"))
import build_mock_data  # noqa: E402


@pytest.fixture()
def data():
    return json.loads(config.MOCK_DATA.read_text(encoding="utf-8"))


@pytest.fixture()
def edited(tmp_path, monkeypatch, data):
    """A private copy of the file that a test can change."""

    def write(change):
        copy = json.loads(json.dumps(data))
        change(copy)
        path = tmp_path / "mock_data.json"
        path.write_text(json.dumps(copy, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr(config, "MOCK_DATA", path)
        return copy

    return write


def test_the_file_is_at_the_top_of_the_project_and_up_to_date(data):
    assert config.MOCK_DATA == config.ROOT / "mock_data.json"
    assert config.MOCK_DATA.read_text(encoding="utf-8") == build_mock_data.render(), (
        "mock_data.json is out of date: run python scripts/build_mock_data.py"
    )
    assert "invented" in data["about"]["synthetic"]


def test_every_section_says_whether_the_app_uses_it(data):
    sections = {name: value for name, value in data.items() if name != "about"}
    assert set(sections) == {
        "owner", "demo_clock", "evidence_documents", "self_declared_lines", "daily_income",
        "todays_payments", "expenses", "bank_accounts", "loan_products", "expected_results",
    }
    for name, value in sections.items():
        assert isinstance(value["used_by_app"], bool), name
        assert len(value["how"]) > 20, name
    assert [name for name, value in sections.items() if not value["used_by_app"]] == ["expected_results"]
    assert [row["section"] for row in mockdata.usage()] == list(sections)


def test_evidence_matches_the_regression_targets(data):
    items = data["evidence_documents"]["items"]
    assert len(items) == 13 and sum(1 for item in items if item["used_by_app"]) == 10
    for item in items:
        expected = json.loads((config.EXPECTED_DIR / f"{item['filename']}.json").read_text(encoding="utf-8"))
        assert item["extracted"] == expected, item["filename"]
        assert (config.ROOT / item["file"]).is_file(), item["file"]
    assert mockdata.demo_files() == [item["filename"] for item in items if item["used_by_app"]]
    assert all(name.endswith((".png", ".pdf")) for name in mockdata.demo_files())


def test_loan_products_come_from_the_file(edited):
    edited(lambda d: d["loan_products"]["items"][0].update(max_amount_thb=77000))
    assert loans.load_products()[0]["max_amount_thb"] == 77000
    assert not (config.ROOT / "app" / "data" / "loan_products.json").exists()  # one source only


def test_changing_the_file_changes_what_the_app_loads(client, edited):
    def change(d):
        d["owner"]["display_name"] = "Malee T."
        d["daily_income"]["items"] = [{"date": "2026-11-01", "label": "Cash sales", "amount_thb": 4321, "source_type": "checkin", "note": "edited"}]
        d["todays_payments"]["items"] = []
        d["expenses"]["items"] = [{"date": "2026-11-01", "label": "Fuel", "amount_thb": 99, "note": "edited"}]
        d["self_declared_lines"]["items"] = [{"label": "Catering", "amount_thb": 2500, "month": "2026-10"}]

    edited(change)
    seeded = client.post("/api/dev/seed").json()
    assert seeded["source"] == "mock_data.json" and seeded["daily_lines"] == 1 and seeded["expenses"] == 1

    passport = client.get("/api/passport").json()
    assert passport["worker"]["display_name"] == "Malee T."
    by_label = {line["label"]: line["amount_thb"] for line in passport["lines"]}
    assert by_label["Cash sales"] == 4321 and by_label["Catering"] == 2500 and "Tutoring" not in by_label
    ledger = client.get("/api/ledger?direction=out").json()
    assert [(item["label"], item["amount_thb"]) for item in ledger["items"]] == [("Fuel", 99)]


def test_sample_files_are_read_from_the_file_when_there_is_no_ai_key(client, edited, monkeypatch, tmp_path):
    def change(d):
        for item in d["evidence_documents"]["items"]:
            if item["filename"] == "ridehail_2026-08.png":
                item["extracted"]["stated_total_thb"] = 9401
                item["extracted"]["lines"][0]["amount_thb"] += 1

    edited(change)
    monkeypatch.setattr(config, "EXPECTED_DIR", tmp_path / "nothing-here")  # only the mock file can answer
    client.get("/api/chat/messages")
    client.post("/api/chat/action", json={"action": "consent_agree"})
    name = "ridehail_2026-08.png"
    client.post("/api/chat/upload", files={"file": (name, (config.SYNTHETIC_DIR / name).read_bytes(), "image/png")})
    (item,) = client.get("/api/evidence").json()["items"]
    assert (item["status"], item["used_fallback"]) == ("done", True)
    assert client.get("/api/passport").json()["lines"][0]["amount_thb"] == 9401


def test_the_app_can_show_the_file_and_what_it_uses(client):
    body = client.get("/api/dev/mock-data").json()
    assert body["file"] == "mock_data.json" and body["used_by_app"] is True
    used = {row["section"]: row["used_by_app"] for row in body["sections"]}
    assert used["daily_income"] is True and used["expected_results"] is False
    assert {row["section"]: row["rows"] for row in body["sections"]}["expenses"] == len(body["data"]["expenses"]["items"])
    assert "data" not in client.get("/api/dev/mock-data?full=false").json()


def test_a_broken_file_is_reported_plainly_and_loads_nothing(client, edited, tmp_path, monkeypatch):
    edited(lambda d: d["daily_income"]["items"].append({"date": "soon", "label": "Cash sales", "amount_thb": 10, "source_type": "checkin"}))
    response = client.post("/api/dev/seed")
    assert response.status_code == 422 and "daily_income row" in response.json()["error"]
    assert client.get("/api/passport").json()["lines"] == []  # the failed load left nothing half-done

    monkeypatch.setattr(config, "MOCK_DATA", tmp_path / "missing.json")
    response = client.post("/api/dev/seed")
    assert response.status_code == 422 and "build_mock_data.py" in response.json()["error"]
