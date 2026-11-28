"""Extraction: CSV parsing by plain code, helpers, type detection, and the model
route with a mocked transport. Nothing here touches the network."""
from __future__ import annotations

import json

import httpx
import pytest

from lib import config, extraction, llm
from lib.extraction import (
    be_to_gregorian,
    detect_source_type,
    extract_document,
    normalise_date,
    normalise_model_output,
    parse_amount,
    parse_bank_csv,
    pdf_to_text,
    thai_digits_to_arabic,
)
from lib.types import ExtractedDocument, ExtractionError

SYNTHETIC = config.SYNTHETIC_DIR
EXPECTED = config.EXPECTED_DIR
CSV_NAMES = ["bank_statement_2026-09.csv", "bank_statement_2026-10.csv", "bank_statement_2026-11.csv"]
TEST_KEY = "test-key-do-not-log-1234"


def load(name: str, mime: str = "") -> dict:
    path = SYNTHETIC / name
    assert path.exists(), f"{name} is missing: run scripts/make_synthetic.py"
    return {"bytes": path.read_bytes(), "mime": mime, "filename": name}


def expected(name: str) -> dict:
    return json.loads((EXPECTED / f"{name}.json").read_text(encoding="utf-8"))


def chat_reply(content) -> httpx.Response:
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}}]})


@pytest.fixture()
def no_key(monkeypatch):
    """No key, and a transport that fails the test if anything tries the network."""
    def refuse(request):
        raise AssertionError("the network must not be called without a key")

    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(refuse))


@pytest.fixture()
def fake_model(monkeypatch):
    """A key plus a scripted transport. Returns (replies, calls): fill `replies` in the test."""
    replies: list = []
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        reply = replies[min(len(calls), len(replies)) - 1]
        return reply if isinstance(reply, httpx.Response) else chat_reply(reply)

    monkeypatch.setattr(config, "LLM_API_KEY", TEST_KEY)
    monkeypatch.setattr(config, "OPENAI_BASE_URL", "https://llm.invalid/v1")
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(handler))
    return replies, calls


# --- CSV by plain code -----------------------------------------------------------


@pytest.mark.parametrize("name", CSV_NAMES)
def test_every_synthetic_csv_equals_its_expected_json(name, no_key):
    doc = extract_document(load(name, "text/csv"))
    assert doc.model_dump() == expected(name)


@pytest.mark.parametrize("name", CSV_NAMES)
def test_csv_needs_no_mime_or_hint(name, no_key):
    file = load(name)
    file["filename"] = "export"  # no extension either: the content decides
    assert extract_document(file).model_dump() == expected(name)


def test_october_csv_really_is_thai_and_buddhist_era():
    text = (SYNTHETIC / "bank_statement_2026-10.csv").read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    assert lines[0] == "Account,Bank acct ****1234"
    assert lines[1] == "Period,01/10/2569,31/10/2569"
    assert lines[2] == "วันที่,รายการ,ถอน,ฝาก,คงเหลือ"
    assert "02/10/2569" in text and "2026" not in text


def test_english_csv_header_and_iso_dates():
    lines = (SYNTHETIC / "bank_statement_2026-09.csv").read_text(encoding="utf-8").splitlines()
    assert lines[:3] == [
        "Account,Bank acct ****1234",
        "Period,2026-09-01,2026-09-30",
        "date,description,withdrawal,deposit,balance",
    ]


def test_csv_with_thai_digits_semicolons_and_no_period_line():
    data = (
        "วันที่;รายการ;ถอน;ฝาก;คงเหลือ\n"
        "๐๑/๑๐/๒๕๖๙;ยอดยกมา;;;๑,๐๐๐.๐๐\n"
        "๐๒/๑๐/๒๕๖๙;เงินโอนเข้า;;๙,๘๐๐.๕๐;๑๐,๘๐๐.๕๐\n"
        "๐๕/๑๐/๒๕๖๙;ถอนเงินสด;๒,๐๐๐.๐๐;;๘,๘๐๐.๕๐\n"
    ).encode("utf-8")
    doc = parse_bank_csv(data)
    assert doc.document_kind == "bank_statement"
    assert (doc.period_start, doc.period_end) == ("2026-10-01", "2026-10-05")
    assert [(line.label, line.amount_thb, line.date, line.line_ref) for line in doc.lines] == [
        ("เงินโอนเข้า", 9801, "2026-10-02", "row 1")
    ]


def test_csv_credits_only_and_signed_amount_column():
    data = b"Date,Details,Amount\n2026-09-02,Payout,\"9,400.00\"\n2026-09-05,ATM,-1500.00\n"
    doc = parse_bank_csv(data)
    assert [(line.label, line.amount_thb) for line in doc.lines] == [("Payout", 9400)]


def test_csv_masks_a_full_account_number():
    data = b"Account,123-4-56789-0\ndate,description,withdrawal,deposit,balance\n2026-09-02,Payout,,100.00,100.00\n"
    assert parse_bank_csv(data).source_name == "Bank acct ****7890"


def test_csv_without_statement_columns_is_an_error(no_key):
    with pytest.raises(ExtractionError, match="statement columns"):
        extract_document({"bytes": b"hello,world\n1,2\n", "mime": "text/csv", "filename": "x.csv"})


def test_empty_file_is_an_error(no_key):
    with pytest.raises(ExtractionError, match="empty"):
        extract_document({"bytes": b"", "mime": "text/csv", "filename": "x.csv"})


# --- helpers ---------------------------------------------------------------------


def test_thai_digits():
    assert thai_digits_to_arabic("๐๑๒๓๔๕๖๗๘๙") == "0123456789"
    assert thai_digits_to_arabic("ยอด ๙,๔๐๐ บาท") == "ยอด 9,400 บาท"
    assert thai_digits_to_arabic("plain 42") == "plain 42"


def test_buddhist_era_year():
    assert be_to_gregorian(2569) == 2026
    assert be_to_gregorian(2500) == 1957
    assert be_to_gregorian(2026) == 2026  # already Gregorian


@pytest.mark.parametrize(
    "raw, iso",
    [
        ("2026-09-02", "2026-09-02"),
        ("2569-10-02", "2026-10-02"),
        ("02/10/2569", "2026-10-02"),
        ("๐๒/๑๐/๒๕๖๙", "2026-10-02"),
        ("02/10/69", "2026-10-02"),
        ("02/10/26", "2026-10-02"),
        ("2 ต.ค. 2569", "2026-10-02"),
        ("2 ตุลาคม 2569", "2026-10-02"),
        ("02 Sep 2026", "2026-09-02"),
        ("Sep 2, 2026", "2026-09-02"),
        ("02/10/2569 14:03", "2026-10-02"),
        ("31/02/2026", None),
        ("not a date", None),
        ("", None),
        (None, None),
    ],
)
def test_normalise_date(raw, iso):
    assert normalise_date(raw) == iso


@pytest.mark.parametrize(
    "raw, baht",
    [
        ("9,400.00", 9400),
        ("฿9,400", 9400),
        ("๙,๔๐๐", 9400),
        ("480.00 บาท", 480),
        ("1,234.50", 1235),
        (9400.0, 9400),
        (7480, 7480),
        ("(500.00)", -500),
        ("-1500", -1500),
        ("", None),
        ("-", None),
        (None, None),
        (True, None),
    ],
)
def test_parse_amount(raw, baht):
    assert parse_amount(raw) == baht


# --- type detection --------------------------------------------------------------

PNG_HEAD = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG_HEAD = b"\xff\xd8\xff\xe0" + b"\x00" * 16


@pytest.mark.parametrize(
    "file, source_type",
    [
        ({"bytes": b"date,deposit\n", "mime": "text/csv", "filename": "s.csv"}, "bank_statement"),
        ({"bytes": b"%PDF-1.4\n", "mime": "application/pdf", "filename": "s.pdf"}, "bank_statement"),
        ({"bytes": b"some notes", "mime": "text/plain", "filename": "s.txt"}, "bank_statement"),
        ({"bytes": PNG_HEAD, "mime": "image/png", "filename": "a.png"}, "platform_screenshot"),
        ({"bytes": JPEG_HEAD, "mime": "image/jpeg", "filename": "a.jpg"}, "platform_screenshot"),
        # magic bytes win over a wrong mime type and a wrong name
        ({"bytes": PNG_HEAD, "mime": "text/csv", "filename": "export.csv"}, "platform_screenshot"),
        ({"bytes": b"%PDF-1.7\n", "mime": "image/png", "filename": "photo.png"}, "bank_statement"),
        ({"bytes": JPEG_HEAD, "mime": "", "filename": "upload"}, "platform_screenshot"),
        # no bytes to sniff: fall back to the mime type, then the name
        ({"bytes": b"", "mime": "image/webp", "filename": "x"}, "platform_screenshot"),
        ({"bytes": b"", "mime": "", "filename": "IMG_0042.JPEG"}, "platform_screenshot"),
        ({"bytes": b"", "mime": "", "filename": "statement.pdf"}, "bank_statement"),
    ],
)
def test_detect_source_type(file, source_type):
    assert detect_source_type(file) == source_type


def test_detect_source_type_on_the_synthetic_set():
    for path in SYNTHETIC.iterdir():
        if path.is_file() and path.suffix in (".png", ".pdf", ".csv"):
            want = "platform_screenshot" if path.suffix == ".png" else "bank_statement"
            assert detect_source_type({"bytes": path.read_bytes(), "mime": "", "filename": ""}) == want, path.name


# --- no key ----------------------------------------------------------------------


@pytest.mark.parametrize("name", ["ridehail_2026-08.png", "courier_2026-09_doctored.png", "bank_statement_2026-09.pdf"])
def test_no_key_extraction_of_image_or_pdf_raises(name, no_key):
    with pytest.raises(ExtractionError, match="no LLM key configured"):
        extract_document(load(name))


def test_llm_client_raises_unavailable_without_a_key(no_key):
    with pytest.raises(llm.LLMUnavailable):
        llm.complete_json("hello")
    with pytest.raises(llm.LLMUnavailable):
        llm.complete_text("hello")
    with pytest.raises(llm.LLMUnavailable):
        llm.transcribe(b"\x00\x01", "audio/m4a")
    assert issubclass(llm.LLMUnavailable, llm.LLMError)


# --- the LLM client with a mocked transport ----------------------------------------


def test_llm_client_sends_images_as_data_urls_and_asks_for_json(fake_model):
    replies, calls = fake_model
    replies.append({"ok": True})
    out = llm.complete_json("read this", system="be careful", file={"bytes": PNG_HEAD, "mime": "", "filename": "a"})
    assert out == {"ok": True}
    request = calls[0]
    assert request.url == "https://llm.invalid/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {TEST_KEY}"
    body = json.loads(request.content)
    assert body["model"] == config.OPENAI_MODEL
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0] == {"role": "system", "content": "be careful"}
    parts = body["messages"][1]["content"]
    assert parts[0] == {"type": "text", "text": "read this"}
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_llm_client_text_and_transcription(fake_model):
    replies, calls = fake_model
    replies.append("  plain words  ")
    assert llm.complete_text("say something") == "plain words"
    assert "response_format" not in json.loads(calls[0].content)
    replies[:] = [httpx.Response(200, json={"text": " สวัสดี "})] * 2
    assert llm.transcribe(b"\x01\x02\x03", "audio/webm;codecs=opus") == "สวัสดี"
    assert calls[1].url.path.endswith("/audio/transcriptions")


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(500, text="upstream broke"),
        httpx.Response(401, text=f"bad key {TEST_KEY}"),
        httpx.Response(200, text="not json at all"),
        httpx.Response(200, json={"choices": []}),
        "this is not a JSON object",
        "[1, 2, 3]",
    ],
)
def test_llm_client_failures_raise_llm_error_without_the_key(fake_model, reply):
    replies, _ = fake_model
    replies.append(reply)
    with pytest.raises(llm.LLMError) as caught:
        llm.complete_json("hello")
    assert not isinstance(caught.value, llm.LLMUnavailable)
    assert TEST_KEY not in str(caught.value)


def test_llm_client_timeout_raises_llm_error(monkeypatch):
    def slow(request):
        raise httpx.ReadTimeout("too slow", request=request)

    monkeypatch.setattr(config, "LLM_API_KEY", TEST_KEY)
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(slow))
    with pytest.raises(llm.LLMError, match="did not answer"):
        llm.complete_text("hello", timeout=1)


def test_llm_client_rejects_non_image_attachments(fake_model):
    with pytest.raises(llm.LLMError, match="only image"):
        llm.complete_json("x", file={"bytes": b"%PDF-1.4", "mime": "application/pdf", "filename": "a.pdf"})


# --- the model route ---------------------------------------------------------------

MODEL_REPLY_THAI = {
    "document_kind": "platform_earnings",
    "source_name": "Ride-hailing app",
    "period_start": "๐๑/๐๘/๒๕๖๙",
    "period_end": "2569-08-31",
    "stated_total_thb": "๙,๔๐๐",
    "lines": [
        {"label": "Week 1", "amount_thb": "2,300", "date": "07/08/2569", "page_ref": 1, "line_ref": "row 1", "confidence": 0.99},
        {"label": "Week 2", "amount_thb": 2450, "date": "2026-08-14", "page_ref": 1, "line_ref": "row 2", "confidence": 0.98},
        {"label": "Week 3", "amount_thb": 2250.0, "date": "21 ส.ค. 2569", "page_ref": 1, "line_ref": "row 3", "confidence": 0.97},
        {"label": "Week 4", "amount_thb": "฿2,400", "date": "2569-08-31", "page_ref": 1, "line_ref": "row 4", "confidence": 0.98},
    ],
}


def test_model_reply_is_normalised_in_code(fake_model):
    replies, calls = fake_model
    replies.append(MODEL_REPLY_THAI)
    doc = extract_document(load("ridehail_2026-08.png", "image/png"), hint="platform_screenshot")
    assert doc.model_dump() == expected("ridehail_2026-08.png")
    assert len(calls) == 1
    body = json.loads(calls[0].content)
    assert "Return only values that are visible" in body["messages"][0]["content"]  # prompts/extraction.md
    assert body["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_pdf_is_sent_as_text(fake_model):
    replies, calls = fake_model
    replies.append(expected("bank_statement_2026-10.pdf"))
    doc = extract_document(load("bank_statement_2026-10.pdf", "application/pdf"))
    assert doc.model_dump() == expected("bank_statement_2026-10.pdf")
    user = json.loads(calls[0].content)["messages"][1]["content"]
    assert isinstance(user, str)  # text, not an image
    assert "เงินโอนเข้า: อื่น ๆ" in user and "02/10/2569" in user and "9,800.00" in user


def test_invalid_reply_is_retried_once_with_the_error(fake_model):
    replies, calls = fake_model
    bad = {**MODEL_REPLY_THAI, "document_kind": "invoice"}
    replies.extend([bad, MODEL_REPLY_THAI])
    doc = extract_document(load("ridehail_2026-08.png", "image/png"))
    assert doc.stated_total_thb == 9400
    assert len(calls) == 2
    retry_prompt = json.loads(calls[1].content)["messages"][1]["content"][0]["text"]
    assert "rejected by validation" in retry_prompt and "document_kind" in retry_prompt


def test_two_invalid_replies_raise_extraction_error(fake_model):
    replies, calls = fake_model
    replies.append({"document_kind": "platform_earnings", "source_name": "App", "lines": []})
    with pytest.raises(ExtractionError, match="after one retry"):
        extract_document(load("ridehail_2026-08.png", "image/png"))
    assert len(calls) == 2  # one try, one retry, no more


def test_model_failure_becomes_extraction_error_without_retry(fake_model):
    replies, calls = fake_model
    replies.append(httpx.Response(503, text="busy"))
    with pytest.raises(ExtractionError, match="model call failed"):
        extract_document(load("ridehail_2026-08.png", "image/png"))
    assert len(calls) == 1


def test_normalise_drops_unreadable_amounts_and_marks_undated_lines():
    doc = normalise_model_output(
        {
            "document_kind": "platform_earnings",
            "source_name": "Delivery app",
            "period_start": "2026-08-01",
            "period_end": "2026-08-31",
            "stated_total_thb": 6900,
            "lines": [
                {"label": "Week 1", "amount_thb": None, "date": "2026-08-07", "confidence": 0.2},
                {"label": "Week 2", "amount_thb": 1750, "date": None, "confidence": 0.9},
                {"label": "Week 3", "amount_thb": 1650, "date": "2026-08-21", "confidence": 1.7},
            ],
        }
    )
    assert isinstance(doc, ExtractedDocument)
    assert [(line.label, line.date, line.confidence) for line in doc.lines] == [
        ("Week 2", "2026-08-31", 0.5),  # no date read: period end, capped confidence
        ("Week 3", "2026-08-21", 1.0),
    ]


def test_normalise_bank_statement_has_no_total_and_a_masked_account():
    doc = normalise_model_output(
        {
            "document_kind": "bank_statement",
            "source_name": "Account 123-4-56789-0",
            "period_start": "01/10/2569",
            "period_end": "31/10/2569",
            "stated_total_thb": 17700,
            "lines": [
                {"label": "เงินโอนเข้า", "amount_thb": "9,800.00", "date": "02/10/2569", "confidence": 0.98},
                {"label": "ถอนเงินสด", "amount_thb": -2000, "date": "05/10/2569", "confidence": 0.98},
            ],
        }
    )
    assert doc.source_name == "Bank acct ****7890"
    assert doc.stated_total_thb is None
    assert [(line.amount_thb, line.date) for line in doc.lines] == [(9800, "2026-10-02")]


# --- PDF text ----------------------------------------------------------------------


def test_pdf_text_keeps_thai_wording_and_columns():
    text = pdf_to_text((SYNTHETIC / "bank_statement_2026-10.pdf").read_bytes())
    assert "--- page 1 ---" in text
    assert "เงินโอนเข้า: อื่น ๆ" in text
    assert "วันที่ รายการ ถอน ฝาก คงเหลือ" in text
    assert "Bank acct ****1234" in text and "2569" in text


def test_pdf_without_text_is_an_error():
    with pytest.raises(ExtractionError):
        pdf_to_text(b"%PDF-1.4\nthis is not really a pdf")
