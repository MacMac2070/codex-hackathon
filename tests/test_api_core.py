"""Core API routes: evidence, lines, passport, share, dev reset."""
from __future__ import annotations

import json

import pytest

from lib import clock, config, db, extraction, pipeline, tamper
from lib.types import ExtractionError, Passport, TamperResult, strip_volatile

PNG = b"\x89PNG\r\n\x1a\n" + b"not a real image"
PDF = b"%PDF-1.4 not a real statement"


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    """Extraction always fails (so the fixture fallback is used) and tamper finds nothing."""

    def fail(file, hint=None):
        raise ExtractionError("no reader in this test")

    monkeypatch.setattr(extraction, "extract_document", fail)
    monkeypatch.setattr(
        tamper, "check_tamper", lambda file, hint=None, extracted=None: TamperResult(score=0.0)
    )
    monkeypatch.setattr(pipeline, "listeners", [])


def post_file(client, filename="ridehail_2026-09.png", data=PNG, mime="image/png", **form):
    return client.post("/api/evidence", files={"file": (filename, data, mime)}, data=form)


def assert_error(response, status):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    assert isinstance(body["error"], str) and body["error"]


# --- Evidence -----------------------------------------------------------------


def test_upload_returns_202_and_the_list_shows_it_done_with_a_line(client):
    response = post_file(client)
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "processing"
    evidence_id = body["evidence_id"]

    items = client.get("/api/evidence").json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["id"] == evidence_id
    assert item["status"] == "done"
    assert item["line_count"] == 1
    assert item["source_type"] == "platform_screenshot"
    assert item["source_name"] == "Ride-hailing app"
    assert item["filename"] == "ridehail_2026-09.png"
    assert (item["period_start"], item["period_end"]) == ("2026-09-01", "2026-09-30")
    assert item["used_fallback"] is True
    assert item["error"] is None
    assert item["tamper_score"] == 0.0
    assert item["flags"] == []
    assert item["uploaded_at"].endswith("Z")
    for key in (
        "id", "source_type", "source_name", "filename", "status", "period_start", "period_end",
        "uploaded_at", "line_count", "error", "used_fallback", "tamper_score", "flags",
    ):
        assert key in item


def test_bank_statement_upload_counts_credits_and_verifies_lines(client):
    post_file(client)
    post_file(client, "bank_statement_2026-10.pdf", PDF, "application/pdf")

    items = {i["filename"]: i for i in client.get("/api/evidence").json()["items"]}
    assert items["bank_statement_2026-10.pdf"]["source_type"] == "bank_statement"
    assert items["bank_statement_2026-10.pdf"]["line_count"] == 2  # two credits

    passport = client.get("/api/passport").json()
    assert [row["tier"] for row in passport["lines"]] == ["bank_verified"]
    assert passport["lines"][0]["verification"]["matched_deposit"] == {
        "date": "2026-10-02", "amount_thb": 9800, "account_name": "Bank acct ****1234",
        "document": "bank_statement_2026-10.pdf", "page_ref": 1,
    }


def test_flagged_evidence_shows_its_flags_in_the_list(client):
    post_file(client, "courier_2026-09_doctored.png")
    item = client.get("/api/evidence").json()["items"][0]
    assert item["status"] == "done"
    assert item["flags"] == ["total_mismatch"]


def test_unreadable_upload_ends_failed_with_a_message(client):
    response = post_file(client, "holiday_photo.png")
    assert response.status_code == 202
    item = client.get("/api/evidence").json()["items"][0]
    assert item["status"] == "failed"
    assert item["error"]
    assert item["line_count"] == 0


def test_upload_errors(client):
    assert_error(post_file(client, data=b""), 400)
    assert_error(post_file(client, data=b"x" * (10 * 1024 * 1024 + 1)), 413)
    assert_error(post_file(client, "malware.exe", b"MZ\x00\x01\x02", "application/octet-stream"), 415)
    assert_error(post_file(client, "page.html", b"<html></html>", "text/html"), 415)
    assert_error(post_file(client, "fake.png", b"plain text pretending", "image/png"), 415)
    assert_error(post_file(client, source_type="payslip"), 422)
    assert_error(client.post("/api/evidence"), 422)  # no file at all
    assert client.get("/api/evidence").json() == {"items": []}
    assert not any(config.UPLOAD_DIR.iterdir())


def test_csv_and_explicit_source_type_are_accepted(client):
    response = post_file(
        client, "bank_statement_2026-09.csv", "date,amount\n2026-09-02,9400\n".encode(), "text/csv",
        source_type="bank_statement",
    )
    assert response.status_code == 202
    item = client.get("/api/evidence").json()["items"][0]
    assert item["status"] == "done"
    assert item["source_type"] == "bank_statement"
    assert item["line_count"] == 3


def test_owner_can_download_the_original_file(client):
    evidence_id = post_file(client).json()["evidence_id"]
    response = client.get(f"/api/evidence/{evidence_id}/file")
    assert response.status_code == 200
    assert response.content == PNG
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"

    line = client.get("/api/passport").json()["lines"][0]
    assert line["source"]["file_url"] == f"/api/evidence/{evidence_id}/file"


def test_file_download_cannot_leave_the_uploads_folder(client, temp_app):
    evidence_id = post_file(client).json()["evidence_id"]
    (temp_app / "secret.txt").write_text("secret")
    with db.session_scope() as s:
        s.get(db.Evidence, evidence_id).file_ref = "../secret.txt"

    assert_error(client.get(f"/api/evidence/{evidence_id}/file"), 404)
    assert_error(client.get("/api/evidence/ev_missing/file"), 404)
    assert client.get("/api/evidence/..%2F..%2Ftest.db/file").status_code == 404


# --- Lines ----------------------------------------------------------------------


def test_self_declared_line_uses_the_last_day_of_the_month(client):
    response = client.post(
        "/api/lines/self-declared", json={"label": "Tutoring", "amount_thb": 3000, "month": "2026-09"}
    )
    assert response.status_code == 200
    line = response.json()
    assert line["id"].startswith("ln_")
    assert line["label"] == "Tutoring"
    assert line["amount_thb"] == 3000
    assert line["earned_on"] == "2026-09-30"
    assert line["tier"] == "self_declared"
    assert line["counted"] is True
    assert line["extraction_confidence"] is None
    assert line["flags"] == []
    assert line["source"]["type"] == "self_declared"
    assert line["source"]["name"] == "Self-declared"
    assert line["source"]["document"] is None
    assert (line["source"]["period_start"], line["source"]["period_end"]) == ("2026-09-01", "2026-09-30")
    assert "file_url" not in line["source"]
    assert line["verification"] == {"matched_deposit": None, "reason": None}

    assert client.get("/api/passport").json()["lines"] == [line]


@pytest.mark.parametrize(
    "body",
    [
        {"label": "", "amount_thb": 3000, "month": "2026-09"},
        {"label": "x" * 81, "amount_thb": 3000, "month": "2026-09"},
        {"label": "Tutoring", "amount_thb": 0, "month": "2026-09"},
        {"label": "Tutoring", "amount_thb": 10_000_001, "month": "2026-09"},
        {"label": "Tutoring", "amount_thb": "lots", "month": "2026-09"},
        {"label": "Tutoring", "amount_thb": 3000.5, "month": "2026-09"},
        {"label": "Tutoring", "amount_thb": 3000, "month": "2026-13"},
        {"label": "Tutoring", "amount_thb": 3000, "month": "September"},
        {"label": "Tutoring", "amount_thb": 3000},
        {},
    ],
)
def test_self_declared_validation(client, body):
    assert_error(client.post("/api/lines/self-declared", json=body), 422)
    assert client.get("/api/passport").json()["lines"] == []


def test_amount_limits_are_inclusive(client):
    for amount in (1, 10_000_000):
        response = client.post(
            "/api/lines/self-declared", json={"label": "Shop", "amount_thb": amount, "month": "2026-09"}
        )
        assert response.status_code == 200


def test_patch_corrects_a_line_and_marks_it_edited(client):
    line_id = client.post(
        "/api/lines/self-declared", json={"label": "Tutorin", "amount_thb": 3000, "month": "2026-09"}
    ).json()["id"]

    updated = client.patch(f"/api/lines/{line_id}", json={"label": "Tutoring"}).json()
    assert (updated["id"], updated["label"], updated["amount_thb"]) == (line_id, "Tutoring", 3000)
    updated = client.patch(f"/api/lines/{line_id}", json={"amount_thb": 3500}).json()
    assert (updated["label"], updated["amount_thb"]) == ("Tutoring", 3500)

    with db.session_scope() as s:
        assert s.get(db.IncomeLine, line_id).edited_by_worker is True
    assert client.get("/api/passport").json()["summary"]["counted_total_thb"] == 3500


def test_patch_reruns_matching(client):
    post_file(client)  # 9,800 ride-hailing line
    post_file(client, "bank_statement_2026-10.pdf", PDF, "application/pdf")
    line = client.get("/api/passport").json()["lines"][0]
    assert line["tier"] == "bank_verified"

    # An amount edited away from what the document's items add up to is a
    # possible issue: it is flagged and not counted, never quietly accepted.
    corrected = client.patch(f"/api/lines/{line['id']}", json={"amount_thb": 5000}).json()
    assert corrected["tier"] == "flagged"
    assert corrected["flags"] == ["total_mismatch"]
    assert corrected["counted"] is False
    assert corrected["verification"] == {"matched_deposit": None, "reason": None}

    # Putting it back to match the document restores the bank match.
    restored = client.patch(f"/api/lines/{line['id']}", json={"amount_thb": 9800}).json()
    assert restored["tier"] == "bank_verified" and restored["flags"] == []


def test_patch_errors(client):
    line_id = client.post(
        "/api/lines/self-declared", json={"label": "Tutoring", "amount_thb": 3000, "month": "2026-09"}
    ).json()["id"]
    assert_error(client.patch("/api/lines/ln_missing", json={"label": "x"}), 404)
    assert_error(client.patch(f"/api/lines/{line_id}", json={}), 422)
    assert_error(client.patch(f"/api/lines/{line_id}", json={"amount_thb": 0}), 422)
    assert_error(client.patch(f"/api/lines/{line_id}", json={"amount_thb": -5}), 422)
    assert_error(client.patch(f"/api/lines/{line_id}", json={"label": "   "}), 422)
    # A rejected edit changes nothing, not even the half that was valid.
    assert_error(client.patch(f"/api/lines/{line_id}", json={"label": "New", "amount_thb": 0}), 422)
    line = client.get("/api/passport").json()["lines"][0]
    assert (line["label"], line["amount_thb"]) == ("Tutoring", 3000)
    with db.session_scope() as s:
        assert s.get(db.IncomeLine, line_id).edited_by_worker is False


# --- Passport -------------------------------------------------------------------


def test_passport_is_valid_when_empty(client):
    response = client.get("/api/passport")
    assert response.status_code == 200
    passport = response.json()
    Passport.model_validate(passport)
    assert passport["lines"] == []
    assert passport["summary"]["counted_total_thb"] == 0
    assert "integrity" in passport


def test_passport_serves_the_fixture_only_when_asked(client, monkeypatch):
    fixture = json.loads(config.FIXTURE_PASSPORT.read_text(encoding="utf-8"))
    assert client.get("/api/passport").json()["lines"] == []
    monkeypatch.setattr(config, "USE_FIXTURE", True)
    assert client.get("/api/passport").json() == fixture


def test_passport_after_seeding_matches_the_expected_structure(client):
    with db.session_scope() as s:
        pipeline.load_synthetic_set(s)
    passport = client.get("/api/passport").json()
    Passport.model_validate(passport)
    assert passport["summary"]["avg_monthly_income_thb"] == 18000
    assert passport["summary"]["verified_share"] == 0.81
    assert passport["summary"]["flagged_count"] == 1
    assert [m["month"] for m in passport["months"]] == ["2026-08", "2026-09", "2026-10"]
    assert len(passport["lines"]) == 8


# --- Share ----------------------------------------------------------------------


def create_link(client, name="Krungsri branch", days=30) -> dict:
    response = client.post("/api/share", json={"recipient_name": name, "expires_in_days": days})
    assert response.status_code == 200, response.text
    return response.json()


def test_share_create_view_and_access_log(client):
    with db.session_scope() as s:
        pipeline.load_synthetic_set(s)
    link = create_link(client)
    assert set(link) == {"token", "url", "expires_at", "id"}
    assert link["url"] == f"{config.BASE_URL}/share/{link['token']}"

    for _ in range(2):
        response = client.get(f"/api/share/{link['token']}")
        assert response.status_code == 200
    view = response.json()
    assert view["share"] == {"recipient_name": "Krungsri branch", "expires_at": link["expires_at"]}
    assert "file_url" not in response.text  # the verifier never gets file links
    Passport.model_validate(view)
    owner = client.get("/api/passport").json()
    without_share = {k: v for k, v in view.items() if k != "share"}
    assert strip_volatile(without_share) == strip_volatile(owner)

    items = client.get("/api/share").json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["id"] == link["id"]
    assert item["token_hint"] == link["token"][-4:]
    assert item["status"] == "active"
    assert item["revoked_at"] is None
    assert len(item["access_log"]) == 2
    assert link["token"] not in json.dumps(items)  # the list never returns the token

    with db.session_scope() as s:  # only the hash is stored
        grant = s.get(db.ShareGrant, link["id"])
        assert link["token"] not in (grant.token_hash, grant.token_hint, grant.id)
        assert len(grant.token_hash) == 64


def test_share_expires_in_days_defaults_to_thirty(client):
    response = client.post("/api/share", json={"recipient_name": "Lender"})
    assert response.status_code == 200
    with db.session_scope() as s:
        remaining = clock.parse_iso(response.json()["expires_at"]) - clock.now(s)
    assert 29 <= remaining.days <= 30


def test_share_unknown_token_is_404(client):
    create_link(client)
    assert_error(client.get("/api/share/not-a-real-token"), 404)


def test_share_revoked_is_410(client):
    link = create_link(client)
    response = client.post(f"/api/share/{link['token']}/revoke")
    assert response.status_code == 200
    assert response.json()["revoked_at"].endswith("Z")

    assert_error(client.get(f"/api/share/{link['token']}"), 410)
    item = client.get("/api/share").json()["items"][0]
    assert item["status"] == "revoked"
    assert item["access_log"] == []  # a refused view is not logged


def test_share_revoke_by_id_and_unknown(client):
    link = create_link(client)
    assert client.post(f"/api/share/{link['id']}/revoke").status_code == 200
    assert_error(client.get(f"/api/share/{link['token']}"), 410)
    assert_error(client.post("/api/share/sg_missing/revoke"), 404)


def test_share_expired_is_410(client):
    link = create_link(client, days=7)
    assert client.get(f"/api/share/{link['token']}").status_code == 200
    with db.session_scope() as s:
        clock.advance(s, days=8)
    assert_error(client.get(f"/api/share/{link['token']}"), 410)
    assert client.get("/api/share").json()["items"][0]["status"] == "expired"


@pytest.mark.parametrize(
    "body",
    [
        {"recipient_name": "", "expires_in_days": 30},
        {"recipient_name": "x" * 81, "expires_in_days": 30},
        {"recipient_name": "Lender", "expires_in_days": 0},
        {"recipient_name": "Lender", "expires_in_days": 366},
        {"recipient_name": "Lender", "expires_in_days": "soon"},
        {"expires_in_days": 30},
    ],
)
def test_share_validation(client, body):
    assert_error(client.post("/api/share", json=body), 422)
    assert client.get("/api/share").json() == {"items": []}


# --- Dev reset --------------------------------------------------------------------


def test_reset_clears_everything(client):
    post_file(client)
    post_file(client, "bank_statement_2026-10.pdf", PDF, "application/pdf")
    client.post("/api/lines/self-declared", json={"label": "Tutoring", "amount_thb": 3000, "month": "2026-09"})
    link = create_link(client)
    client.get(f"/api/share/{link['token']}")
    assert any(config.UPLOAD_DIR.iterdir())

    response = client.post("/api/dev/reset")
    assert response.status_code == 200
    assert response.json() == {"ok": True}

    assert client.get("/api/evidence").json() == {"items": []}
    assert client.get("/api/share").json() == {"items": []}
    passport = client.get("/api/passport").json()
    assert passport["lines"] == [] and passport["months"] == []
    assert passport["worker"] == {"display_name": "Somchai K."}
    assert_error(client.get(f"/api/share/{link['token']}"), 404)
    assert config.UPLOAD_DIR.is_dir() and not any(config.UPLOAD_DIR.iterdir())
    with db.session_scope() as s:
        for model in (db.Evidence, db.Credit, db.IncomeLine, db.ShareGrant, db.ShareView):
            assert s.query(model).count() == 0

    # The app still works after a reset.
    assert post_file(client).status_code == 202
    assert client.get("/api/evidence").json()["items"][0]["status"] == "done"


def test_reset_is_forbidden_when_dev_endpoints_are_off(client, monkeypatch):
    post_file(client)
    monkeypatch.setattr(config, "ALLOW_DEV_ENDPOINTS", False)
    assert_error(client.post("/api/dev/reset"), 403)
    assert len(client.get("/api/evidence").json()["items"]) == 1


def test_unknown_api_path_is_a_json_error(client):
    assert_error(client.get("/api/nothing-here"), 404)
