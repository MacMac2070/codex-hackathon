"""Check extraction against the synthetic set.

Run from the repo root:  python scripts/eval_extraction.py

For every file in `data/synthetic/` this runs `extract_document` and compares
the result with `data/synthetic/expected/<file>.json`. A line is right when its
label, amount and date all match the expected line.

The report is honest about how each file was read:
- "code"   parsed by plain code (CSV bank statements), no model involved
- "model"  read by the configured model (only when an LLM key is set)
- "fixture fallback"  not read at all here; the app would load the expected
  JSON instead, so no accuracy is claimed for it

It also prints the tamper score for every image.
"""
from __future__ import annotations

import json
import mimetypes
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import config  # noqa: E402
from lib.extraction import extract_document, sniff_kind  # noqa: E402
from lib.tamper import check_tamper  # noqa: E402
from lib.types import ExtractedDocument, ExtractionError  # noqa: E402


def line_key(line: dict) -> tuple:
    return (line["label"].strip(), int(line["amount_thb"]), line["date"])


def compare(expected: dict, actual: dict) -> tuple[int, list[str]]:
    """Returns (number of expected lines found, notes on what differs)."""
    wanted = [line_key(line) for line in expected["lines"]]
    got = [line_key(line) for line in actual["lines"]]
    remaining = list(got)
    hits = 0
    notes = []
    for key in wanted:
        if key in remaining:
            remaining.remove(key)
            hits += 1
        else:
            notes.append(f"missing {key[0]!r} {key[1]:,} on {key[2]}")
    notes += [f"unexpected {key[0]!r} {key[1]:,} on {key[2]}" for key in remaining]
    for field in ("document_kind", "source_name", "period_start", "period_end", "stated_total_thb"):
        if expected[field] != actual[field]:
            notes.append(f"{field}: expected {expected[field]!r}, got {actual[field]!r}")
    return hits, notes


def main() -> int:
    files = sorted(p for p in config.SYNTHETIC_DIR.iterdir() if p.is_file() and not p.name.startswith("."))
    if not files:
        print("No synthetic files found. Run scripts/make_synthetic.py first.")
        return 1
    key_set = config.llm_enabled()
    print(f"LLM key: {'set, model ' + config.OPENAI_MODEL if key_set else 'not set'}")
    print()

    rows = []
    totals = {"code": [0, 0], "model": [0, 0]}  # method -> [lines right, lines expected]
    exact = {"code": [0, 0], "model": [0, 0]}  # method -> [files fully right, files]
    fallback_files = []
    details = []
    for path in files:
        expected_path = config.EXPECTED_DIR / f"{path.name}.json"
        if not expected_path.exists():
            rows.append((path.name, "no expected file", "", "", ""))
            continue
        expected = json.loads(expected_path.read_text(encoding="utf-8"))
        file = {
            "bytes": path.read_bytes(),
            "mime": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            "filename": path.name,
        }
        kind = sniff_kind(file)
        method = "code" if kind == "text" else "model"
        n_expected = len(expected["lines"])
        doc = None
        try:
            doc = extract_document(file)
        except ExtractionError as exc:
            if not key_set and kind != "text":
                fallback_files.append(path.name)
                rows.append((path.name, "fixture fallback", f"-/{n_expected}", "not evaluated", _tamper(file, expected)))
            else:
                totals[method][1] += n_expected
                exact[method][1] += 1
                rows.append((path.name, method, f"0/{n_expected}", f"FAILED: {exc}", _tamper(file, expected)))
            continue
        actual = doc.model_dump()
        hits, notes = compare(expected, actual)
        totals[method][0] += hits
        totals[method][1] += n_expected
        exact[method][1] += 1
        if not notes:
            exact[method][0] += 1
        status = "match" if not notes else f"{len(notes)} difference(s)"
        rows.append((path.name, method, f"{hits}/{n_expected}", status, _tamper(file, doc)))
        details += [f"  {path.name}: {note}" for note in notes]

    headers = ("file", "read by", "lines right", "result", "tamper score")
    widths = [max(len(str(row[i])) for row in rows + [headers]) for i in range(len(headers))]
    for row in [headers, tuple("-" * w for w in widths)] + rows:
        print("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)))
    if details:
        print("\nDifferences:")
        print("\n".join(details))

    print()
    for method, label in (("code", "Parsed by plain code"), ("model", f"Read by the model ({config.OPENAI_MODEL})")):
        right, wanted = totals[method]
        if exact[method][1] == 0:
            continue
        share = f"{right / wanted:.0%}" if wanted else "n/a"
        print(
            f"{label}: {right} of {wanted} income lines right (label, amount and date) = {share}; "
            f"{exact[method][0]} of {exact[method][1]} files match the expected JSON exactly."
        )
    if fallback_files:
        print(
            f"Fixture fallback: {len(fallback_files)} file(s) need a model and no LLM key is set, so they were "
            "not read here. In the app they load their expected JSON. This is not a measure of model accuracy."
        )
        print("  " + ", ".join(fallback_files))
    if not key_set:
        print("Set LLM_API_KEY (and optionally OPENAI_MODEL, OPENAI_BASE_URL) to measure the model on images and PDFs.")
    return 0


def _tamper(file: dict, extracted) -> str:
    """Tamper score for images. `extracted` is the document read, or the expected JSON."""
    if sniff_kind(file) != "image":
        return ""
    if isinstance(extracted, dict):
        extracted = ExtractedDocument.model_validate(extracted)
    result = check_tamper(file, extracted=extracted)
    return f"{result.score:.2f}" + (" possible_edit" if "possible_edit" in result.flags else "")


if __name__ == "__main__":
    sys.exit(main())
