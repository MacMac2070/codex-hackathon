"""Render the synthetic evidence files from the expected JSON documents.

Run from the repo root:  python scripts/make_synthetic.py

`scripts/make_expected.py` is the single source of truth: it writes one
`ExtractedDocument` JSON per evidence file into `data/synthetic/expected/`.
This script only draws those documents as files a person could plausibly upload:

- `*.png`  phone-sized earnings screens for generic platform apps (Pillow)
- `*.pdf`  bank statements (reportlab), the October one partly in Thai with
           Buddhist Era dates
- `*.csv`  the same statements as CSV exports

Everything is invented. No real app, bank, name, layout or account is copied.

Thai text note: neither Pillow (without libraqm) nor reportlab applies the font's
mark-stacking rules, so a tone mark that sits on top of an upper vowel (as in
"ที่") is drawn by hand a little higher. See `split_stacked`.
"""
from __future__ import annotations

import csv
import io
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from PIL.PngImagePlugin import PngInfo
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent
EXPECTED = ROOT / "data" / "synthetic" / "expected"
OUT = ROOT / "data" / "synthetic"
FONT_DIR = ROOT / "app" / "static" / "fonts"

#: Written into the doctored PNG as if an editing tool had re-saved it. The name
#: is made up. `lib/tamper.py` knows it, alongside common real editors.
EDITOR_SOFTWARE = "Example Photo Editor 2.1"

ACCOUNT_HOLDER = "Somchai K."  # the invented demo owner

EN_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# Fallbacks, used for rendering only, when the Sarabun files are missing.
_FALLBACK_THAI_FONTS = [
    "/System/Library/Fonts/Supplemental/Ayuthaya.ttf",
    "/System/Library/Fonts/Supplemental/Tahoma.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
]
# A font that is visibly unlike Sarabun, for the doctored total.
_ODD_FONTS = [
    "/System/Library/Fonts/Supplemental/Courier New Bold.ttf",
    "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    "C:/Windows/Fonts/courbd.ttf",
]


# --- fonts and Thai text -----------------------------------------------------


def font_path(bold: bool) -> Path:
    wanted = FONT_DIR / ("Sarabun-Bold.ttf" if bold else "Sarabun-Regular.ttf")
    if wanted.exists():
        return wanted
    for candidate in _FALLBACK_THAI_FONTS:
        if Path(candidate).exists():
            print(f"WARNING: {wanted.name} is missing, rendering with {candidate}", file=sys.stderr)
            return Path(candidate)
    raise SystemExit(f"No Thai-capable font found. Put Sarabun TTF files in {FONT_DIR}.")


_FONT_CACHE: dict[tuple[bool, int], ImageFont.FreeTypeFont] = {}


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = (bold, size)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = ImageFont.truetype(str(font_path(bold)), size)
    return _FONT_CACHE[key]


def odd_font(size: int) -> ImageFont.ImageFont:
    for candidate in _ODD_FONTS:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    print("WARNING: no contrasting font found, the doctored total uses Pillow's default", file=sys.stderr)
    return ImageFont.load_default(size)


_UPPER_VOWELS = set("\u0e31\u0e34\u0e35\u0e36\u0e37\u0e47")
_TOP_MARKS = set("\u0e48\u0e49\u0e4a\u0e4b\u0e4c")
_MARK_LIFT = 0.28  # of the font size
_MARK_SHIFT = -0.03


def split_stacked(text: str) -> tuple[str, list[tuple[int, str]]]:
    """Take out tone marks that follow an upper vowel.

    Returns the text without them, plus `(index in the remaining text, mark)` for
    each one. Marks have no width, so removing them does not move anything else.
    """
    base: list[str] = []
    marks: list[tuple[int, str]] = []
    for i, ch in enumerate(text):
        if ch in _TOP_MARKS and i > 0 and text[i - 1] in _UPPER_VOWELS:
            marks.append((len(base), ch))
        else:
            base.append(ch)
    return "".join(base), marks


def draw_text(d: ImageDraw.ImageDraw, xy, text: str, f, fill, anchor: str = "l") -> float:
    """Draw one line of Thai or Latin text. `anchor` is 'l', 'r' or 'c'. Returns its width."""
    base, marks = split_stacked(text)
    width = f.getlength(base)
    x, y = xy
    if anchor == "r":
        x -= width
    elif anchor == "c":
        x -= width / 2
    d.text((x, y), base, font=f, fill=fill)
    for index, mark in marks:
        mark_x = x + f.getlength(base[:index]) + f.size * _MARK_SHIFT
        d.text((mark_x, y - f.size * _MARK_LIFT), mark, font=f, fill=fill)
    return width


# --- platform earnings screens ----------------------------------------------

W, H = 750, 1334  # a common phone screenshot size
PAD = 40

THEMES = {
    "Ride-hailing app": {"accent": (37, 99, 160), "caption": "Trip earnings", "caption_th": "รายได้จากการรับส่ง"},
    "Delivery app": {"accent": (196, 98, 28), "caption": "Delivery earnings", "caption_th": "รายได้จากการส่งของ"},
    "Courier app": {"accent": (64, 120, 92), "caption": "Parcel earnings", "caption_th": "รายได้จากการส่งพัสดุ"},
}
INK = (28, 32, 38)
MUTED = (112, 120, 132)
RULE = (228, 231, 236)
PAGE = (243, 245, 248)
CARD = (255, 255, 255)


def baht(amount: int) -> str:
    return f"฿{amount:,}"


def day_month_year(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {EN_MONTHS[d.month - 1]} {d.year}"


def week_range(start: date, end: date) -> str:
    return f"{start.day} to {end.day} {EN_MONTHS[end.month - 1]} {end.year}"


def render_platform_png(doc: dict, path: Path, doctored: bool) -> None:
    theme = THEMES[doc["source_name"]]
    accent = theme["accent"]
    img = Image.new("RGB", (W, H), PAGE)
    d = ImageDraw.Draw(img)

    # Status strip and header.
    d.rectangle((0, 0, W, 250), fill=accent)
    draw_text(d, (PAD, 22), "10:24", font(24, True), (255, 255, 255))
    draw_text(d, (W - PAD, 22), "4G  82%", font(24), (255, 255, 255), anchor="r")
    draw_text(d, (PAD, 84), doc["source_name"], font(50, True), (255, 255, 255))
    draw_text(d, (PAD, 160), "Monthly earnings summary", font(28), (236, 240, 245))
    draw_text(d, (PAD, 198), "สรุปรายได้รายเดือน", font(26), (236, 240, 245))

    # Period card.
    top = 280
    d.rounded_rectangle((PAD - 12, top, W - PAD + 12, top + 130), radius=18, fill=CARD)
    draw_text(d, (PAD + 12, top + 18), "Period  ·  ช่วงเวลา", font(24), MUTED)
    period = f"{day_month_year(doc['period_start'])} to {day_month_year(doc['period_end'])}"
    draw_text(d, (PAD + 12, top + 58), period, font(36, True), INK)

    # Weekly rows.
    lines = doc["lines"]
    row_h = 112
    top = 440
    card_bottom = top + 78 + row_h * len(lines) + 12
    d.rounded_rectangle((PAD - 12, top, W - PAD + 12, card_bottom), radius=18, fill=CARD)
    draw_text(d, (PAD + 12, top + 20), f"{theme['caption']}  ·  {theme['caption_th']}", font(24), MUTED)
    y = top + 78
    week_start = date.fromisoformat(doc["period_start"])
    for i, line in enumerate(lines):
        week_end = date.fromisoformat(line["date"])
        d.line((PAD + 12, y, W - PAD - 12, y), fill=RULE, width=2)
        label_w = draw_text(d, (PAD + 12, y + 16), line["label"], font(34, True), INK)
        draw_text(d, (PAD + 12 + label_w + 16, y + 24), f"สัปดาห์ที่ {i + 1}", font(24), MUTED)
        draw_text(d, (PAD + 12, y + 62), week_range(week_start, week_end), font(24), MUTED)
        draw_text(d, (W - PAD - 12, y + 30), baht(line["amount_thb"]), font(38, True), INK, anchor="r")
        week_start = week_end + timedelta(days=1)
        y += row_h

    # Printed monthly total.
    top = card_bottom + 30
    d.rounded_rectangle((PAD - 12, top, W - PAD + 12, top + 150), radius=18, fill=CARD, outline=accent, width=3)
    draw_text(d, (PAD + 12, top + 24), "Monthly total", font(34, True), INK)
    draw_text(d, (PAD + 12, top + 76), "ยอดรวมทั้งเดือน", font(26), MUTED)
    total = doc["stated_total_thb"]
    if doctored:
        # The pasted-over total: another typeface, a slightly off patch behind it
        # and a baseline that does not line up with the rows above.
        f_odd = odd_font(60)
        digits = f"{total:,}"
        digits_w = d.textlength(digits, font=f_odd)
        right = W - PAD - 6
        d.rectangle((right - digits_w - 14, top + 30, right + 4, top + 118), fill=(249, 248, 241))
        d.text((right - digits_w - 4, top + 44), digits, font=f_odd, fill=(8, 8, 8))
        draw_text(d, (right - digits_w - 22, top + 46), "฿", font(48, True), INK, anchor="r")
    else:
        draw_text(d, (W - PAD - 12, top + 40), baht(total), font(54, True), accent, anchor="r")

    draw_text(d, (W / 2, H - 92), "Synthetic sample for a prototype.", font(22), MUTED, anchor="c")
    draw_text(d, (W / 2, H - 60), "Not a real app, person or account.", font(22), MUTED, anchor="c")

    if doctored:
        info = PngInfo()
        info.add_text("Software", EDITOR_SOFTWARE)
        img.save(path, format="PNG", optimize=True, pnginfo=info)
    else:
        img.save(path, format="PNG", optimize=True)  # no text chunks at all


# --- bank statements ---------------------------------------------------------

# Debit rows per statement: (ISO date, description, amount). Extraction ignores
# these, so they are not in the expected JSON. The opening balance carries on
# from one month to the next.
OPENING_BALANCE = {"2026-09": 3250, "2026-10": 12701, "2026-11": 22322}
DEBITS = {
    "2026-09": [
        ("2026-09-05", "ATM withdrawal", 1500),
        ("2026-09-08", "Card payment: fuel", 450),
        ("2026-09-15", "Transfer out: rent", 3500),
        ("2026-09-22", "Bill payment: mobile phone", 599),
        ("2026-09-28", "ATM withdrawal", 2000),
    ],
    "2026-10": [
        ("2026-10-05", "ถอนเงินสด ATM", 2000),
        ("2026-10-09", "ชำระค่าสินค้า", 480),
        ("2026-10-15", "โอนเงินออก: ค่าเช่า", 3500),
        ("2026-10-21", "ชำระค่าโทรศัพท์", 599),
        ("2026-10-27", "ถอนเงินสด ATM", 1500),
    ],
    "2026-11": [
        ("2026-11-04", "ATM withdrawal", 2000),
        ("2026-11-10", "Card payment: fuel", 520),
        ("2026-11-15", "Transfer out: rent", 3500),
        ("2026-11-20", "Bill payment: mobile phone", 599),
    ],
}
THAI_MONTHS = {"2026-10"}  # statements written partly in Thai, with Buddhist Era dates


def statement_rows(doc: dict) -> tuple[str, list[dict]]:
    """Merge the expected credits with the debit rows, in date order, with balances."""
    month = doc["period_start"][:7]
    rows = [
        {"date": line["date"], "description": line["label"], "withdrawal": None, "deposit": line["amount_thb"], "order": 0}
        for line in doc["lines"]
    ]
    rows += [
        {"date": day, "description": text, "withdrawal": amount, "deposit": None, "order": 1}
        for day, text, amount in DEBITS[month]
    ]
    rows.sort(key=lambda r: (r["date"], r["order"]))
    balance = OPENING_BALANCE[month]
    opening_text = "ยอดยกมา" if month in THAI_MONTHS else "Balance brought forward"
    out = [{"date": doc["period_start"], "description": opening_text, "withdrawal": None, "deposit": None, "balance": balance}]
    for row in rows:
        balance += (row["deposit"] or 0) - (row["withdrawal"] or 0)
        out.append({**row, "balance": balance})
    credits = [(r["date"], r["deposit"]) for r in out if r["deposit"]]
    assert credits == [(line["date"], line["amount_thb"]) for line in doc["lines"]], "credit order changed"
    return month, out


def check_balances_chain() -> None:
    """The closing balance of one statement must be the opening balance of the next."""
    months = sorted(OPENING_BALANCE)
    for this_month, next_month in zip(months, months[1:]):
        doc = json.loads((EXPECTED / f"bank_statement_{this_month}.csv.json").read_text(encoding="utf-8"))
        closing = statement_rows(doc)[1][-1]["balance"]
        if closing != OPENING_BALANCE[next_month]:
            raise SystemExit(
                f"{this_month} closes at {closing} but {next_month} opens at {OPENING_BALANCE[next_month]}"
            )


def be_date(iso: str) -> str:
    """2026-10-02 -> 02/10/2569 (Buddhist Era, day first)."""
    d = date.fromisoformat(iso)
    return f"{d.day:02d}/{d.month:02d}/{d.year + 543}"


def money(amount) -> str:
    return "" if amount is None else f"{amount:,.2f}"


def render_statement_csv(doc: dict, path: Path) -> None:
    month, rows = statement_rows(doc)
    thai = month in THAI_MONTHS
    plain_numbers = month == "2026-09"  # September has no thousands separators
    fmt_date = be_date if thai else (lambda iso: iso)
    fmt_money = (lambda a: "" if a is None else f"{a:.2f}") if plain_numbers else money

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["Account", doc["source_name"]])
    writer.writerow(["Period", fmt_date(doc["period_start"]), fmt_date(doc["period_end"])])
    if thai:
        writer.writerow(["วันที่", "รายการ", "ถอน", "ฝาก", "คงเหลือ"])
    else:
        writer.writerow(["date", "description", "withdrawal", "deposit", "balance"])
    for row in rows:
        writer.writerow(
            [
                fmt_date(row["date"]),
                row["description"],
                fmt_money(row["withdrawal"]),
                fmt_money(row["deposit"]),
                fmt_money(row["balance"]),
            ]
        )
    # The Thai export carries a byte order mark, as spreadsheet exports often do.
    path.write_text(buf.getvalue(), encoding="utf-8-sig" if thai else "utf-8")


_PDF_FONTS_READY = False


def pdf_fonts() -> None:
    global _PDF_FONTS_READY
    if not _PDF_FONTS_READY:
        pdfmetrics.registerFont(TTFont("Sarabun", str(font_path(False)), shapable=False))
        pdfmetrics.registerFont(TTFont("Sarabun-Bold", str(font_path(True)), shapable=False))
        _PDF_FONTS_READY = True


def pdf_text(c: canvas.Canvas, x: float, y: float, text: str, name: str, size: float, anchor: str = "l") -> None:
    """Draw one line in a single text object, so the text stays in reading order
    when extracted. Stacked tone marks are raised with a text rise."""
    base, marks = split_stacked(text)
    width = pdfmetrics.stringWidth(base, name, size)
    if anchor == "r":
        x -= width
    elif anchor == "c":
        x -= width / 2
    t = c.beginText(x, y)
    t.setFont(name, size)
    cursor = 0
    for index, mark in marks:
        t.textOut(base[cursor:index])
        t.setRise(size * _MARK_LIFT)
        t.textOut(mark)
        t.setRise(0)
        cursor = index
    t.textOut(base[cursor:])
    c.drawText(t)


def render_statement_pdf(doc: dict, path: Path) -> None:
    pdf_fonts()
    month, rows = statement_rows(doc)
    thai = month in THAI_MONTHS
    page_w, page_h = A4
    left, right = 48, page_w - 48
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    c.setTitle(f"Statement {month}")
    c.setAuthor("Synthetic sample")

    # Header band.
    c.setFillColorRGB(0.13, 0.22, 0.36)
    c.rect(0, page_h - 96, page_w, 96, stroke=0, fill=1)
    c.setFillColorRGB(1, 1, 1)
    pdf_text(c, left, page_h - 50, "Account statement", "Sarabun-Bold", 22)
    pdf_text(c, left, page_h - 74, "รายการเดินบัญชีเงินฝาก" if thai else "Savings account", "Sarabun", 12)
    pdf_text(c, right, page_h - 50, "Generic bank", "Sarabun-Bold", 13, anchor="r")
    pdf_text(c, right, page_h - 68, "Synthetic sample, not a real bank", "Sarabun", 9, anchor="r")

    # Account block.
    c.setFillColorRGB(0.11, 0.13, 0.15)
    y = page_h - 130
    if thai:
        fmt_date = be_date
        fields = [
            ("บัญชี (Account)", doc["source_name"]),
            ("ชื่อบัญชี (Name)", ACCOUNT_HOLDER),
            ("ช่วงเวลา (Period)", f"{be_date(doc['period_start'])} ถึง {be_date(doc['period_end'])} (พ.ศ.)"),
        ]
        headers = ["วันที่", "รายการ", "ถอน", "ฝาก", "คงเหลือ"]
    else:
        def fmt_date(iso: str) -> str:
            d = date.fromisoformat(iso)
            return f"{d.day:02d} {EN_MONTHS[d.month - 1]} {d.year}"

        fields = [
            ("Account", doc["source_name"]),
            ("Name", ACCOUNT_HOLDER),
            ("Period", f"{fmt_date(doc['period_start'])} to {fmt_date(doc['period_end'])}"),
        ]
        headers = ["Date", "Description", "Withdrawal", "Deposit", "Balance"]
    for label, value in fields:
        c.setFillColorRGB(0.44, 0.47, 0.52)
        pdf_text(c, left, y, label, "Sarabun", 10)
        c.setFillColorRGB(0.11, 0.13, 0.15)
        pdf_text(c, left + 110, y, value, "Sarabun-Bold", 11)
        y -= 20

    # Table.
    col_date, col_desc = left + 6, left + 92
    col_out, col_in, col_bal = left + 330, left + 415, right - 6
    y -= 14
    c.setFillColorRGB(0.92, 0.94, 0.96)
    c.rect(left, y - 8, right - left, 24, stroke=0, fill=1)
    c.setFillColorRGB(0.11, 0.13, 0.15)
    pdf_text(c, col_date, y, headers[0], "Sarabun-Bold", 10.5)
    pdf_text(c, col_desc, y, headers[1], "Sarabun-Bold", 10.5)
    pdf_text(c, col_out, y, headers[2], "Sarabun-Bold", 10.5, anchor="r")
    pdf_text(c, col_in, y, headers[3], "Sarabun-Bold", 10.5, anchor="r")
    pdf_text(c, col_bal, y, headers[4], "Sarabun-Bold", 10.5, anchor="r")
    y -= 28
    c.setStrokeColorRGB(0.89, 0.9, 0.92)
    for row in rows:
        pdf_text(c, col_date, y, fmt_date(row["date"]), "Sarabun", 10.5)
        pdf_text(c, col_desc, y, row["description"], "Sarabun", 10.5)
        pdf_text(c, col_out, y, money(row["withdrawal"]), "Sarabun", 10.5, anchor="r")
        pdf_text(c, col_in, y, money(row["deposit"]), "Sarabun", 10.5, anchor="r")
        pdf_text(c, col_bal, y, money(row["balance"]), "Sarabun", 10.5, anchor="r")
        c.line(left, y - 8, right, y - 8)
        y -= 24

    # Totals line and footer.
    total_in = sum(r["deposit"] or 0 for r in rows)
    total_out = sum(r["withdrawal"] or 0 for r in rows)
    y -= 6
    pdf_text(c, col_desc, y, "รวม (Total)" if thai else "Total", "Sarabun-Bold", 10.5)
    pdf_text(c, col_out, y, money(total_out), "Sarabun-Bold", 10.5, anchor="r")
    pdf_text(c, col_in, y, money(total_in), "Sarabun-Bold", 10.5, anchor="r")
    c.setFillColorRGB(0.44, 0.47, 0.52)
    pdf_text(c, left, 54, "Synthetic sample for a prototype. Not a real bank, person or account.", "Sarabun", 9)
    pdf_text(c, right, 54, "Page 1 of 1", "Sarabun", 9, anchor="r")
    c.showPage()
    c.save()


# --- entry point -------------------------------------------------------------


def main() -> None:
    if not EXPECTED.exists():
        raise SystemExit("Run scripts/make_expected.py first: data/synthetic/expected is missing.")
    OUT.mkdir(parents=True, exist_ok=True)
    check_balances_chain()
    written = 0
    for expected_path in sorted(EXPECTED.glob("*.json")):
        name = expected_path.name[: -len(".json")]  # e.g. ridehail_2026-08.png
        if name == "passport":
            continue
        doc = json.loads(expected_path.read_text(encoding="utf-8"))
        target = OUT / name
        if name.endswith(".png"):
            render_platform_png(doc, target, doctored="doctored" in name)
        elif name.endswith(".pdf"):
            render_statement_pdf(doc, target)
        elif name.endswith(".csv"):
            render_statement_csv(doc, target)
        else:
            raise SystemExit(f"Do not know how to render {name}")
        print(f"wrote {target.relative_to(ROOT)}")
        written += 1
    print(f"{written} synthetic evidence files written to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
