"""The evidence pipeline, the Passport builder and the full synthetic set."""
from __future__ import annotations

import json

import pytest

from lib import config, db, extraction, passport, pipeline, summary, tamper
from lib.types import (
    ExtractedDocument,
    ExtractionError,
    Passport,
    TamperResult,
    strip_volatile,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"not a real image"
PDF = b"%PDF-1.4 not a real statement"


@pytest.fixture()
def no_ai(monkeypatch):
    """Extraction always fails (so the fixture fallback is used) and tamper finds nothing."""

    def fail(file, hint=None):
        raise ExtractionError("no reader in this test")

    monkeypatch.setattr(extraction, "extract_document", fail)
    monkeypatch.setattr(
        tamper, "check_tamper", lambda file, hint=None, extracted=None: TamperResult(score=0.0)
    )


@pytest.fixture()
def clean_listeners(monkeypatch):
    monkeypatch.setattr(pipeline, "listeners", [])
    return pipeline.listeners


def upload(filename: str, data: bytes = PNG, source_type=None) -> str:
    with db.session_scope() as s:
        evidence = pipeline.create_evidence(
            s, filename=filename, data=data, mime=pipeline.sniff_mime(filename, data),
            source_type=source_type,
        )
        return evidence.id


def get_evidence(evidence_id: str) -> db.Evidence:
    with db.session_scope() as s:
        return s.get(db.Evidence, evidence_id)


def platform_doc(**changes) -> ExtractedDocument:
    doc = {
        "document_kind": "platform_earnings",
        "source_name": "Noodle delivery app",
        "period_start": "2026-10-01",
        "period_end": "2026-10-31",
        "stated_total_thb": 5000,
        "lines": [
            {"label": "Week 1", "amount_thb": 2000, "date": "2026-10-07", "page_ref": 1, "line_ref": "row 1", "confidence": 0.9},
            {"label": "Week 2", "amount_thb": 3000, "date": "2026-10-14", "page_ref": 1, "line_ref": "row 2", "confidence": 0.8},
        ],
    }
    doc.update(changes)
    return ExtractedDocument.model_validate(doc)


# --- create_evidence ----------------------------------------------------------


def test_create_evidence_saves_the_file_and_detects_the_type(temp_app, no_ai):
    evidence = get_evidence(upload("ridehail_2026-09.png"))
    assert evidence.status == "processing"
    assert evidence.source_type == "platform_screenshot"
    assert evidence.filename == "ridehail_2026-09.png"
    assert evidence.file_ref == f"{evidence.id}/ridehail_2026-09.png"
    assert (config.UPLOAD_DIR / evidence.file_ref).read_bytes() == PNG
    assert evidence.uploaded_at.endswith("Z")

    statement = get_evidence(upload("bank_statement_2026-09.pdf", PDF))
    assert statement.source_type == "bank_statement"


def test_create_evidence_never_writes_outside_its_own_folder(temp_app, no_ai):
    evidence = get_evidence(upload("../../../etc/passwd.png"))
    assert evidence.filename == "passwd.png"
    assert evidence.file_ref == f"{evidence.id}/passwd.png"
    assert pipeline.evidence_path(evidence).parent == (config.UPLOAD_DIR / evidence.id).resolve()

    hidden = get_evidence(upload("..\\..\\.env"))
    assert hidden.file_ref == f"{hidden.id}/env"


def test_evidence_path_refuses_to_leave_the_uploads_folder(temp_app, no_ai):
    evidence = get_evidence(upload("ridehail_2026-09.png"))
    (temp_app / "secret.txt").write_text("secret")
    evidence.file_ref = "../secret.txt"
    assert pipeline.evidence_path(evidence) is None


# --- process_evidence ---------------------------------------------------------


def test_platform_file_uses_the_fallback_and_becomes_one_line(temp_app, no_ai, clean_listeners):
    evidence_id = upload("ridehail_2026-09.png")
    pipeline.process_evidence(evidence_id)

    evidence = get_evidence(evidence_id)
    assert evidence.status == "done"
    assert evidence.error is None
    assert evidence.used_fallback is True
    assert evidence.document_kind == "platform_earnings"
    assert evidence.source_name == "Ride-hailing app"
    assert (evidence.period_start, evidence.period_end) == ("2026-09-01", "2026-09-30")
    assert evidence.stated_total_thb == 9800
    assert evidence.extracted["stated_total_thb"] == 9800
    assert len(evidence.extracted["lines"]) == 4
    assert evidence.tamper_score == 0.0

    with db.session_scope() as s:
        lines = s.query(db.IncomeLine).all()
        assert len(lines) == 1
        line = lines[0]
        assert line.evidence_id == evidence_id
        assert line.label == "Ride-hailing app payouts"
        assert line.amount_thb == 9800
        assert line.earned_on == "2026-09-30"
        assert line.extraction_confidence == 0.97  # the lowest item confidence
        assert (line.page_ref, line.line_ref) == (1, "total")
        assert line.source_type == "platform_screenshot"
        assert line.source_name == "Ride-hailing app"
        assert (line.period_start, line.period_end) == ("2026-09-01", "2026-09-30")
        assert line.tier == "platform_reported"  # no bank statement yet
        assert s.query(db.Credit).count() == 0


def test_bank_statement_becomes_credits_and_never_income(temp_app, no_ai, clean_listeners):
    evidence_id = upload("bank_statement_2026-10.pdf", PDF)
    pipeline.process_evidence(evidence_id)

    assert get_evidence(evidence_id).status == "done"
    with db.session_scope() as s:
        assert s.query(db.IncomeLine).count() == 0
        credits = s.query(db.Credit).order_by(db.Credit.date).all()
        assert [(c.date, c.amount_thb) for c in credits] == [("2026-10-02", 9800), ("2026-10-03", 7900)]
        assert credits[0].account_name == "Bank acct ****1234"
        assert credits[0].description == "เงินโอนเข้า: ride-hailing payout"
        assert credits[0].evidence_id == evidence_id
        assert (credits[0].page_ref, credits[0].line_ref) == (1, "row 1")


def test_a_later_statement_verifies_an_earlier_line(temp_app, no_ai, clean_listeners):
    pipeline.process_evidence(upload("ridehail_2026-09.png"))
    pipeline.process_evidence(upload("delivery_2026-09.png"))
    pipeline.process_evidence(upload("bank_statement_2026-10.pdf", PDF))

    with db.session_scope() as s:
        by_label = {row.label: row for row in s.query(db.IncomeLine)}
        ride = by_label["Ride-hailing app payouts"]
        assert ride.tier == "bank_verified"
        assert ride.match_reason == "same amount, 2 days after period end"
        assert s.get(db.Credit, ride.matched_credit_id).amount_thb == 9800
        # 7,200 is not within 5% of the 7,900 decoy.
        assert by_label["Delivery app payouts"].tier == "platform_reported"


def test_uploading_the_same_file_twice_flags_only_the_second(temp_app, no_ai, clean_listeners):
    first = upload("ridehail_2026-09.png")
    pipeline.process_evidence(first)
    with db.session_scope() as s:  # make "earlier" unambiguous
        line = s.query(db.IncomeLine).one()
        line.created_at = "2026-11-01T00:00:00Z"
    second = upload("ridehail_2026-09.png")
    pipeline.process_evidence(second)

    with db.session_scope() as s:
        tiers = {row.evidence_id: (row.tier, row.flags, row.counted) for row in s.query(db.IncomeLine)}
    assert tiers[first] == ("platform_reported", [], True)
    assert tiers[second] == ("flagged", ["duplicate"], False)


def test_real_extraction_result_is_used_when_it_works(temp_app, monkeypatch, clean_listeners):
    monkeypatch.setattr(extraction, "extract_document", lambda file, hint=None: platform_doc())
    monkeypatch.setattr(
        tamper,
        "check_tamper",
        lambda file, hint=None, extracted=None: TamperResult(
            score=0.72, signals=["The total looks pasted in"], flags=["possible_edit"]
        ),
    )
    evidence_id = upload("anything.png")
    pipeline.process_evidence(evidence_id)

    evidence = get_evidence(evidence_id)
    assert evidence.status == "done"
    assert evidence.used_fallback is False
    assert evidence.tamper_score == 0.72
    assert evidence.tamper_notes == ["The total looks pasted in"]
    assert evidence.tamper_flags == ["possible_edit"]
    with db.session_scope() as s:
        line = s.query(db.IncomeLine).one()
        assert line.label == "Noodle delivery app payouts"
        assert line.extraction_confidence == 0.8
        assert line.tier == "flagged"
        assert line.flags == ["possible_edit"]
        assert line.counted is False


def test_extraction_gets_the_file_and_the_hint(temp_app, monkeypatch, clean_listeners):
    seen = {}

    def extract(file, hint=None):
        seen.update(file=file, hint=hint)
        return platform_doc()

    monkeypatch.setattr(extraction, "extract_document", extract)
    monkeypatch.setattr(
        tamper, "check_tamper", lambda file, hint=None, extracted=None: TamperResult(score=0.0)
    )
    pipeline.process_evidence(upload("shot.png", source_type="platform_screenshot"))
    assert seen["file"] == {"bytes": PNG, "mime": "image/png", "filename": "shot.png"}
    assert seen["hint"] == "platform_screenshot"


def test_amount_is_the_sum_of_items_when_there_is_no_stated_total(temp_app, monkeypatch, clean_listeners):
    monkeypatch.setattr(
        extraction, "extract_document", lambda file, hint=None: platform_doc(stated_total_thb=None)
    )
    monkeypatch.setattr(
        tamper, "check_tamper", lambda file, hint=None, extracted=None: TamperResult(score=0.0)
    )
    pipeline.process_evidence(upload("anything.png"))
    with db.session_scope() as s:
        line = s.query(db.IncomeLine).one()
        assert line.amount_thb == 5000
        assert line.tier == "platform_reported"


def test_unreadable_file_with_no_fallback_fails_with_a_clear_message(temp_app, no_ai, clean_listeners):
    evidence_id = upload("holiday_photo.png")
    pipeline.process_evidence(evidence_id)

    evidence = get_evidence(evidence_id)
    assert evidence.status == "failed"
    assert evidence.error == pipeline.MSG_UNREADABLE
    with db.session_scope() as s:
        assert s.query(db.IncomeLine).count() == 0


def test_unexpected_error_fails_the_row_and_saves_nothing_half_done(temp_app, no_ai, monkeypatch, clean_listeners):
    def boom(session, worker_id="demo-worker-1"):
        raise RuntimeError("matching exploded")

    monkeypatch.setattr(pipeline.matching, "run_verification", boom)
    evidence_id = upload("ridehail_2026-09.png")
    pipeline.process_evidence(evidence_id)

    evidence = get_evidence(evidence_id)
    assert evidence.status == "failed"  # never left `processing`
    assert evidence.error == pipeline.MSG_UNEXPECTED
    assert "exploded" not in evidence.error  # internals are logged, not shown
    with db.session_scope() as s:
        assert s.query(db.IncomeLine).count() == 0  # the half-saved line was rolled back


def test_tamper_check_crash_fails_the_row(temp_app, no_ai, monkeypatch, clean_listeners):
    def crash(file, hint=None, extracted=None):
        raise RuntimeError("image library crashed")

    monkeypatch.setattr(tamper, "check_tamper", crash)
    evidence_id = upload("ridehail_2026-09.png")
    pipeline.process_evidence(evidence_id)
    assert get_evidence(evidence_id).status == "failed"


def test_document_with_unreadable_dates_fails(temp_app, monkeypatch, clean_listeners):
    monkeypatch.setattr(
        extraction, "extract_document", lambda file, hint=None: platform_doc(period_end="October")
    )
    evidence_id = upload("anything.png")
    pipeline.process_evidence(evidence_id)
    evidence = get_evidence(evidence_id)
    assert evidence.status == "failed"
    assert "dates" in evidence.error


def test_unknown_evidence_id_is_reported_not_raised(temp_app, no_ai, clean_listeners):
    pipeline.process_evidence("ev_does_not_exist")  # must not raise


def test_listeners_hear_about_done_and_failed_and_cannot_break_anything(temp_app, no_ai, clean_listeners):
    heard = []

    def broken(session, evidence):
        session.add(db.ActivityLog(worker_id="demo-worker-1", kind="half", detail={}, created_at="x"))
        session.flush()
        raise RuntimeError("listener exploded")

    def good(session, evidence):
        heard.append((evidence.filename, evidence.status))
        session.add(db.ActivityLog(worker_id="demo-worker-1", kind="heard", detail={}, created_at="x"))

    clean_listeners.extend([broken, good])
    ok_id = upload("ridehail_2026-09.png")
    bad_id = upload("holiday_photo.png")
    pipeline.process_evidence(ok_id)
    pipeline.process_evidence(bad_id)

    assert heard == [("ridehail_2026-09.png", "done"), ("holiday_photo.png", "failed")]
    assert get_evidence(ok_id).status == "done"
    with db.session_scope() as s:
        kinds = [row.kind for row in s.query(db.ActivityLog)]
    assert kinds == ["heard", "heard"]  # the broken listener's write was rolled back


# --- add_income_line ----------------------------------------------------------


def test_add_income_line_assigns_tiers_by_source(session):
    typed = pipeline.add_income_line(
        session, label="  Tutoring ", amount_thb=3000, earned_on="2026-09-30",
        source_type="self_declared", source_name="Self-declared", raw_text="tutoring 3000",
    )
    paid = pipeline.add_income_line(
        session, label="PromptPay sale", amount_thb=450, earned_on="2026-11-27",
        source_type="promptpay", source_name="PromptPay QR (simulated)",
    )
    tapped = pipeline.add_income_line(
        session, label="Evening check-in", amount_thb=800, earned_on="2026-11-27",
        source_type="checkin", source_name="Evening check-in",
    )
    assert (typed.tier, paid.tier, tapped.tier) == ("self_declared", "payment_verified", "confirmed_estimate")
    assert typed.label == "Tutoring"
    assert typed.raw_text == "tutoring 3000"
    assert all(row.counted and row.flags == [] and row.evidence_id is None for row in (typed, paid, tapped))
    assert typed.created_at.endswith("Z")


@pytest.mark.parametrize(
    "changes",
    [
        {"label": ""},
        {"label": "x" * 81},
        {"amount_thb": 0},
        {"amount_thb": 10_000_001},
        {"amount_thb": 12.5},
        {"amount_thb": True},
        {"earned_on": "2026-02-30"},
        {"earned_on": "yesterday"},
        {"source_type": "bank_statement"},
    ],
)
def test_add_income_line_rejects_bad_input(session, changes):
    fields = dict(
        label="Tutoring", amount_thb=3000, earned_on="2026-09-30",
        source_type="self_declared", source_name="Self-declared",
    )
    fields.update(changes)
    with pytest.raises(pipeline.ValidationError):
        pipeline.add_income_line(session, **fields)
    assert session.query(db.IncomeLine).count() == 0


def test_month_bounds():
    assert pipeline.month_bounds("2026-09") == ("2026-09-01", "2026-09-30")
    assert pipeline.month_bounds("2028-02") == ("2028-02-01", "2028-02-29")
    for bad in ("2026-13", "2026-00", "2026-9", "09-2026", "", None, 202609):
        with pytest.raises(pipeline.ValidationError):
            pipeline.month_bounds(bad)


# --- Passport builder ---------------------------------------------------------


def test_passport_with_no_data_is_valid_and_all_zeros(session):
    result = passport.build_passport(session)
    Passport.model_validate(result)
    assert result["worker"] == {"display_name": "Somchai K."}
    assert result["lines"] == []
    assert result["months"] == []
    assert result["summary"]["counted_total_thb"] == 0
    assert result["summary"]["verified_share"] == 0.0
    assert set(result["summary"]["summary_text"]) == {"th", "en"}
    assert result["generated_at"].endswith("Z")


def test_owner_sees_file_url_and_verifier_never_does(temp_app, no_ai, clean_listeners):
    evidence_id = upload("ridehail_2026-09.png")
    pipeline.process_evidence(evidence_id)
    with db.session_scope() as s:
        pipeline.add_self_declared(s, label="Tutoring", amount_thb=3000, month="2026-09")
        owner = passport.build_passport(s)
        verifier = passport.build_passport(s, for_verifier=True)

    by_label = {row["label"]: row for row in owner["lines"]}
    assert by_label["Ride-hailing app payouts"]["source"]["file_url"] == f"/api/evidence/{evidence_id}/file"
    assert "file_url" not in by_label["Tutoring"]["source"]  # no file, so the key is absent
    assert "file_url" not in json.dumps(verifier)
    assert strip_volatile(owner) == strip_volatile(verifier)


def test_source_names_for_lines_without_a_document(session):
    pipeline.add_self_declared(session, label="Tutoring", amount_thb=3000, month="2026-09")
    pipeline.add_income_line(
        session, label="PromptPay sale", amount_thb=450, earned_on="2026-09-30",
        source_type="promptpay", source_name="anything",
    )
    pipeline.add_income_line(
        session, label="Good day", amount_thb=800, earned_on="2026-09-30",
        source_type="checkin", source_name="anything",
    )
    lines = passport.build_passport(session)["lines"]
    # Same day, so the order is by source name.
    assert [row["source"]["name"] for row in lines] == [
        "Evening check-in", "PromptPay QR (simulated)", "Self-declared",
    ]
    typed = lines[2]
    assert typed["source"]["document"] is None
    assert typed["source"]["uploaded_at"].endswith("Z")
    assert (typed["source"]["period_start"], typed["source"]["period_end"]) == ("2026-09-01", "2026-09-30")
    assert typed["verification"] == {"matched_deposit": None, "reason": None}


def test_summary_failure_uses_the_fixed_sentence(session, monkeypatch):
    def broken(data):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(summary, "generate_summary", broken)
    result = passport.build_passport(session)
    assert result["summary"]["summary_text"] == passport.FALLBACK_SUMMARY_TEXT


def test_summary_gets_numbers_and_months_only(session, monkeypatch):
    seen = {}

    def spy(data):
        seen.update(data)
        return {"th": "สรุป", "en": "Summary"}

    monkeypatch.setattr(summary, "generate_summary", spy)
    pipeline.add_self_declared(session, label="Tutoring", amount_thb=3000, month="2026-09")
    result = passport.build_passport(session)
    assert set(seen) == {"summary", "months"}
    assert seen["summary"]["counted_total_thb"] == 3000
    assert "summary_text" not in seen["summary"]
    assert result["summary"]["summary_text"] == {"th": "สรุป", "en": "Summary"}


# --- The full synthetic set ---------------------------------------------------


def test_synthetic_set_counts(session, no_ai):
    counts = pipeline.load_synthetic_set(session)
    assert counts["evidence"] == 10
    assert counts["lines"] == 8  # seven platform lines and Tutoring
    assert counts["credits"] == 7
    assert counts["failed"] == 0
    assert counts["used_fallback"] == 10
    assert session.query(db.Evidence).filter_by(status="processing").count() == 0
    names = {e.filename for e in session.query(db.Evidence)}
    assert not any(name.endswith(".csv") for name in names)


def test_synthetic_set_structure_without_the_ai_modules(session, no_ai):
    """Everything this workstream decides, with extraction and tamper stubbed out.

    With no tamper signal the doctored courier file is flagged for `total_mismatch`
    only; `possible_edit` comes from the real tamper check (see the next test).
    """
    pipeline.load_synthetic_set(session)
    built = strip_volatile(passport.build_passport(session))
    expected = strip_volatile(
        json.loads((config.EXPECTED_DIR / "passport.json").read_text(encoding="utf-8"))
    )
    for line in expected["lines"]:
        if line["label"] == "Courier app payouts":
            assert line["flags"] == ["possible_edit", "total_mismatch"]
            line["flags"] = ["total_mismatch"]
    assert built == expected


def test_full_synthetic_set_equals_the_expected_passport(session):
    """The contract test: real extraction, real tamper check, real files."""
    pipeline.load_synthetic_set(session)
    built = passport.build_passport(session)
    Passport.model_validate(built)
    expected = json.loads((config.EXPECTED_DIR / "passport.json").read_text(encoding="utf-8"))
    assert strip_volatile(built) == strip_volatile(expected)


def test_loading_twice_flags_the_second_copies_only(session, no_ai):
    pipeline.load_synthetic_set(session)
    for line in session.query(db.IncomeLine):  # make "earlier" unambiguous
        line.created_at = "2026-11-01T00:00:00Z"
    session.flush()
    pipeline.load_synthetic_set(session)

    summary_numbers = passport.build_passport(session)["summary"]
    # Second copies of the seven platform files are flagged; the first courier
    # file was already flagged. The second Tutoring line is the owner's own word.
    assert summary_numbers["flagged_count"] == 8
    assert summary_numbers["counted_total_thb"] == 54000 + 3000
