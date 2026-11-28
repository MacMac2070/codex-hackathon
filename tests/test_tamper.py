"""Tamper support check: scores on the synthetic set, each signal on its own,
and the wording. Nothing here touches the network."""
from __future__ import annotations

import io
import json
import struct

import httpx
import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from lib import config, llm
from lib.tamper import check_tamper
from lib.types import TAMPER_THRESHOLD, ExtractedDocument

SYNTHETIC = config.SYNTHETIC_DIR
EXPECTED = config.EXPECTED_DIR
DOCTORED = "courier_2026-09_doctored.png"
CLEAN_PNGS = sorted(p.name for p in SYNTHETIC.glob("*.png") if p.name != DOCTORED)


def load(name: str) -> dict:
    return {"bytes": (SYNTHETIC / name).read_bytes(), "mime": "image/png", "filename": name}


def expected_doc(name: str) -> ExtractedDocument:
    return ExtractedDocument.model_validate(json.loads((EXPECTED / f"{name}.json").read_text(encoding="utf-8")))


def png_text_chunks(data: bytes) -> dict[str, str]:
    """Read tEXt chunks straight from the bytes, without Pillow."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    found, offset = {}, 8
    while offset < len(data):
        length, kind = struct.unpack(">I4s", data[offset:offset + 8])
        body = data[offset + 8:offset + 8 + length]
        if kind in (b"tEXt", b"iTXt", b"zTXt"):
            key, _, value = body.partition(b"\x00")
            found[key.decode("latin-1")] = value.decode("latin-1")
        offset += 12 + length
    return found


def make_image(fmt: str = "PNG", software: str | None = None, exif_software: str | None = None) -> bytes:
    img = Image.new("RGB", (120, 200), (250, 250, 250))
    buf = io.BytesIO()
    kwargs = {}
    if software:
        info = PngInfo()
        info.add_text("Software", software)
        kwargs["pnginfo"] = info
    if exif_software:
        exif = Image.Exif()
        exif[0x0131] = exif_software
        kwargs["exif"] = exif
    img.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


def mismatched_doc() -> ExtractedDocument:
    return expected_doc(DOCTORED)  # 2,150 + 1,800 + 1,650 = 5,600 but the total says 6,500


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    def refuse(request):
        raise AssertionError("the network must not be called without a key")

    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(refuse))


# --- the synthetic set (no key) -----------------------------------------------------


def test_there_are_six_clean_screens_and_one_doctored():
    assert len(CLEAN_PNGS) == 6
    assert (SYNTHETIC / DOCTORED).exists()


def test_doctored_file_scores_high_with_the_extracted_document():
    result = check_tamper(load(DOCTORED), hint="platform_screenshot", extracted=expected_doc(DOCTORED))
    assert result.score >= 0.6
    assert result.flags == ["possible_edit"]
    assert any("editing software" in s for s in result.signals)
    assert any("5,600" in s and "6,500" in s for s in result.signals)


def test_doctored_file_scores_high_on_metadata_alone():
    result = check_tamper(load(DOCTORED))
    assert TAMPER_THRESHOLD == 0.6
    assert result.score >= TAMPER_THRESHOLD
    assert result.flags == ["possible_edit"]


@pytest.mark.parametrize("name", CLEAN_PNGS)
def test_clean_files_score_low(name):
    for extracted in (None, expected_doc(name)):
        result = check_tamper(load(name), extracted=extracted)
        assert result.score < 0.3, name
        assert result.flags == []
        assert result.signals, "a clean file still gets a plain-language reason"


def test_metadata_in_the_synthetic_pngs():
    assert "Software" in png_text_chunks((SYNTHETIC / DOCTORED).read_bytes())
    for name in CLEAN_PNGS:
        assert png_text_chunks((SYNTHETIC / name).read_bytes()) == {}, name


def test_doctored_total_really_disagrees_with_its_lines():
    doc = expected_doc(DOCTORED)
    assert sum(line.amount_thb for line in doc.lines) == 5600 and doc.stated_total_thb == 6500


# --- each signal on its own -----------------------------------------------------------


def test_empty_bytes_are_handled():
    result = check_tamper({"bytes": b"", "mime": "image/png", "filename": "empty.png"})
    assert result.score == 0
    assert result.flags == []
    assert len(result.signals) == 1 and "could not be checked" in result.signals[0]


@pytest.mark.parametrize(
    "file",
    [
        {"bytes": b"\x00\x01\x02 not an image", "mime": "image/png", "filename": "broken.png"},
        {"bytes": b"\x00\x01\x02\x03", "mime": "", "filename": "mystery"},
        {"bytes": b"\x89PNG\r\n\x1a\n truncated", "mime": "image/png", "filename": "cut.png"},
        {"bytes": None, "mime": "", "filename": ""},
    ],
)
def test_unreadable_bytes_score_zero_and_say_so(file):
    result = check_tamper(file)
    assert result.score == 0 and result.flags == []
    assert any("could not be" in s for s in result.signals)


@pytest.mark.parametrize("fmt, mime, name", [("PNG", "image/png", "shot.png"), ("JPEG", "image/jpeg", "photo.jpg")])
def test_missing_metadata_is_not_a_penalty(fmt, mime, name):
    result = check_tamper({"bytes": make_image(fmt), "mime": mime, "filename": name})
    assert result.score == 0 and result.flags == []


@pytest.mark.parametrize("software", ["Adobe Photoshop 25.0 (Macintosh)", "GIMP 2.10.36", "Example Photo Editor 2.1"])
def test_editor_in_png_text_or_exif_raises_the_score(software):
    for data, mime in (
        (make_image("PNG", software=software), "image/png"),
        (make_image("JPEG", exif_software=software), "image/jpeg"),
    ):
        result = check_tamper({"bytes": data, "mime": mime, "filename": ""})
        assert result.score >= 0.6 and result.flags == ["possible_edit"], (software, mime)
        assert software[:12] in " ".join(result.signals)


def test_phone_firmware_in_exif_is_not_an_editor():
    data = make_image("JPEG", exif_software="G991BXXU5CVJ3")
    result = check_tamper({"bytes": data, "mime": "image/jpeg", "filename": "IMG_0001.jpg"})
    assert result.score < 0.3 and result.flags == []


def test_arithmetic_alone_raises_doubt_but_stays_under_the_threshold():
    result = check_tamper({"bytes": make_image(), "mime": "image/png", "filename": "x.png"}, extracted=mismatched_doc())
    assert 0.3 <= result.score < TAMPER_THRESHOLD
    assert result.flags == []
    assert any("add up to 5,600 baht" in s for s in result.signals)


def test_wrong_file_label_is_only_a_small_signal():
    result = check_tamper({"bytes": make_image("JPEG"), "mime": "image/png", "filename": "shot.png"})
    assert 0 < result.score < 0.3
    assert any("inconsistent" in s for s in result.signals)


@pytest.mark.parametrize("name", ["bank_statement_2026-09.pdf", "bank_statement_2026-10.csv"])
def test_statements_are_checked_without_a_penalty(name):
    file = {"bytes": (SYNTHETIC / name).read_bytes(), "mime": "", "filename": name}
    result = check_tamper(file, hint="bank_statement")
    assert result.score == 0 and result.flags == [] and result.signals


# --- wording --------------------------------------------------------------------------

ACCUSING_WORDS = ("forged", "forgery", "fake", "fraud", "doctored", "tampered", "proves the", "definitely", "certainly")


def all_signals() -> list[str]:
    cases = [
        check_tamper(load(DOCTORED), extracted=expected_doc(DOCTORED)),
        check_tamper(load(CLEAN_PNGS[0]), extracted=expected_doc(CLEAN_PNGS[0])),
        check_tamper({"bytes": make_image("JPEG"), "mime": "image/png", "filename": "shot.png"}),
        check_tamper({"bytes": b"", "mime": "", "filename": ""}),
        check_tamper({"bytes": b"\x00\x01\x02", "mime": "image/png", "filename": "broken.png"}),
        check_tamper({"bytes": (SYNTHETIC / "bank_statement_2026-11.pdf").read_bytes(), "mime": "", "filename": "s.pdf"}),
    ]
    return [signal for result in cases for signal in result.signals]


def test_wording_never_claims_proof():
    signals = all_signals()
    assert len(signals) >= 8
    for signal in signals:
        lowered = signal.lower()
        assert not any(word in lowered for word in ACCUSING_WORDS), signal
        if "raises" in lowered:
            assert "does not prove" in lowered, signal
        if "lowers" in lowered:
            assert "does not prove" in lowered, signal


# --- the vision question (only with a key) ----------------------------------------------


def vision_transport(reply, calls):
    def handler(request):
        calls.append(json.loads(request.content))
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})

    return httpx.MockTransport(handler)


def test_vision_signal_is_used_only_with_a_key(monkeypatch):
    calls: list = []
    reply = {"looks_inconsistent": True, "confidence": 0.9, "reason": "The total uses a different typeface."}
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(llm, "_transport", vision_transport(reply, calls))
    clean_image = {"bytes": make_image(), "mime": "image/png", "filename": "x.png"}

    result = check_tamper(clean_image)
    assert len(calls) == 1
    assert calls[0]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert result.score == pytest.approx(0.45)
    assert any("visual check" in s and "does not prove" in s.lower() for s in result.signals)

    with_everything = check_tamper(load(DOCTORED), extracted=expected_doc(DOCTORED))
    assert with_everything.score > 0.82 and with_everything.flags == ["possible_edit"]

    check_tamper({"bytes": (SYNTHETIC / "bank_statement_2026-09.csv").read_bytes(), "mime": "text/csv", "filename": "s.csv"})
    assert len(calls) == 2  # a CSV is never sent to the vision model


def test_vision_reply_that_sees_nothing_does_not_raise_the_score(monkeypatch):
    calls: list = []
    reply = {"looks_inconsistent": False, "confidence": 0.8, "reason": "Everything lines up."}
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(llm, "_transport", vision_transport(reply, calls))
    result = check_tamper(load(CLEAN_PNGS[0]), extracted=expected_doc(CLEAN_PNGS[0]))
    assert result.score == 0 and result.flags == []


def test_vision_failure_is_reported_not_hidden(monkeypatch):
    calls: list = []
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(llm, "_transport", vision_transport(httpx.Response(500, text="down"), calls))
    result = check_tamper(load(DOCTORED), extracted=expected_doc(DOCTORED))
    assert result.score >= 0.6 and result.flags == ["possible_edit"]  # the other signals still stand
    assert any("visual check could not be run" in s for s in result.signals)
