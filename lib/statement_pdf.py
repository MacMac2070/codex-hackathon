"""Monthly income statement as a PDF (reportlab).

The statement is built from the same lines as the Passport. Flagged lines are
listed separately and never added to the totals. The body is in English with
Thai headings: reportlab does not fully shape Thai, so Thai text is kept to
short headings in the bundled Sarabun font.
"""
from __future__ import annotations

import calendar
import io
import logging
from typing import Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy.orm import Session

from lib import clock, config, db, messages
from lib.types import DEMO_WORKER_ID, VERIFIED_TIERS

logger = logging.getLogger("tangtua.statement")

FOOTER = "Prototype, synthetic data, not a credit decision."
_fonts: Optional[tuple[str, str]] = None


class StatementError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _font_names() -> tuple[str, str]:
    """Register Sarabun once. Falls back to Helvetica (English only) if it is missing."""
    global _fonts
    if _fonts is None:
        folder = config.ROOT / "app" / "static" / "fonts"
        regular, bold = folder / "Sarabun-Regular.ttf", folder / "Sarabun-Bold.ttf"
        try:
            pdfmetrics.registerFont(TTFont("Sarabun", str(regular)))
            pdfmetrics.registerFont(TTFont("Sarabun-Bold", str(bold)))
            _fonts = ("Sarabun", "Sarabun-Bold")
        except Exception:  # noqa: BLE001 - the statement still renders, in English
            logger.warning("Sarabun font not available; the statement will use Helvetica without Thai headings")
            _fonts = ("Helvetica", "Helvetica-Bold")
    return _fonts


def month_bounds(month: str) -> tuple[str, str]:
    try:
        year, number = int(month[:4]), int(month[5:7])
        if len(month) != 7 or month[4] != "-" or not 1 <= number <= 12:
            raise ValueError
        last = calendar.monthrange(year, number)[1]
    except (ValueError, IndexError) as exc:
        raise StatementError(422, "The month must look like 2026-10.") from exc
    return f"{month}-01", f"{month}-{last:02d}"


def _baht(amount: int) -> str:
    return f"{int(amount):,}"


def build_statement(session: Session, month: str, worker_id: str = DEMO_WORKER_ID) -> bytes:
    """Return the PDF bytes for one month. Raises StatementError when there is nothing to show."""
    start, end = month_bounds(month)
    worker = session.get(db.Worker, worker_id)
    lines = (
        session.query(db.IncomeLine)
        .filter(db.IncomeLine.worker_id == worker_id, db.IncomeLine.earned_on >= start, db.IncomeLine.earned_on <= end)
        .order_by(db.IncomeLine.earned_on, db.IncomeLine.label, db.IncomeLine.id)
        .all()
    )
    if not lines:
        raise StatementError(404, f"There is no income recorded for {month}.")

    regular, bold = _font_names()
    thai = regular == "Sarabun"
    title_style = ParagraphStyle("title", fontName=bold, fontSize=18, leading=24, spaceAfter=2)
    sub_style = ParagraphStyle("sub", fontName=regular, fontSize=10.5, leading=15, textColor=colors.HexColor("#444444"))
    head_style = ParagraphStyle("head", fontName=bold, fontSize=12, leading=18, spaceBefore=10, spaceAfter=4)
    small_style = ParagraphStyle("small", fontName=regular, fontSize=8.5, leading=12, textColor=colors.HexColor("#555555"))

    counted = [line for line in lines if line.counted]
    flagged = [line for line in lines if line.tier == "flagged"]
    total = sum(line.amount_thb for line in counted)
    verified = sum(line.amount_thb for line in counted if line.tier in VERIFIED_TIERS)
    share = round(verified * 100 / total) if total else 0
    month_name = f"{calendar.month_name[int(month[5:7])]} {month[:4]}"
    in_progress = clock.today_bkk(session).strftime("%Y-%m") == month

    def table(rows: list[list[str]], widths: list[float], total_row: bool = False) -> Table:
        tbl = Table(rows, colWidths=widths, repeatRows=1)
        style = [
            ("FONTNAME", (0, 0), (-1, 0), bold),
            ("FONTNAME", (0, 1), (-1, -1), regular),
            ("FONTSIZE", (0, 0), (-1, -1), 9.5),
            ("LEADING", (0, 0), (-1, -1), 13),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EEF3F0")),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#8AA095")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAFAFA")]),
            ("ALIGN", (-1, 0), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
        if total_row:
            style += [("FONTNAME", (0, -1), (-1, -1), bold), ("LINEABOVE", (0, -1), (-1, -1), 0.6, colors.HexColor("#8AA095"))]
        tbl.setStyle(TableStyle(style))
        return tbl

    story = [
        Paragraph("Monthly income statement" + (" · ใบสรุปรายได้รายเดือน" if thai else ""), title_style),
        Paragraph(f"{worker.display_name} · {month_name}" + (" (month in progress)" if in_progress else ""), sub_style),
        Paragraph(f"Issued {clock.today_bkk(session).isoformat()} by TangTua AI. {FOOTER}", sub_style),
        Spacer(1, 6),
        Paragraph("Summary" + (" · สรุป" if thai else ""), head_style),
        table(
            [
                ["Item", "Baht"],
                ["Counted income", _baht(total)],
                ["Of which verified (bank deposit or payment record)", _baht(verified)],
                ["Verified share", f"{share}%"],
                [f"Possible issues, not counted ({len(flagged)} line{'s' if len(flagged) != 1 else ''})", _baht(sum(l.amount_thb for l in flagged))],
            ],
            [130 * mm, 40 * mm],
        ),
        # Thai headings avoid stacked marks (a tone mark above a vowel), which reportlab
        # cannot position: "แหล่งรายได้" rather than "รายได้ตามแหล่งที่มา".
        Paragraph("Income by source" + (" · แหล่งรายได้" if thai else ""), head_style),
    ]

    groups: dict[tuple[str, str], list[db.IncomeLine]] = {}
    for line in counted:
        groups.setdefault((line.label, line.tier), []).append(line)
    rows = [["Source", "How it was checked", "Lines", "Baht"]]
    for (label, tier), group in sorted(groups.items(), key=lambda kv: -sum(l.amount_thb for l in kv[1])):
        rows.append([label, messages.TIER_LABELS[tier]["en"], str(len(group)), _baht(sum(l.amount_thb for l in group))])
    rows.append(["Total counted", "", str(len(counted)), _baht(total)])
    story.append(table(rows, [62 * mm, 58 * mm, 18 * mm, 32 * mm], total_row=True))

    story.append(Paragraph("Every line" + (" · ทุกรายการ" if thai else ""), head_style))
    rows = [["Date", "Source", "How it was checked", "Baht"]]
    for line in lines:
        amount = _baht(line.amount_thb)
        if line.tier == "flagged":
            amount = f"({amount}) not counted"
        rows.append([line.earned_on, line.label, messages.TIER_LABELS[line.tier]["en"], amount])
    story.append(table(rows, [26 * mm, 58 * mm, 52 * mm, 34 * mm]))

    story.append(Spacer(1, 8))
    story.append(
        Paragraph(
            "How to read this: bank-verified lines match a deposit in a bank statement; payment-verified lines came "
            "from payment records with no manual entry; platform-reported lines come from an app's earnings record with "
            "no matching deposit yet; confirmed estimates were confirmed by the owner with one tap; self-declared lines "
            "were typed by the owner. A line marked as a possible issue is not counted and is not an accusation.",
            small_style,
        )
    )
    snapshot = (
        session.query(db.PassportSnapshot)
        .filter_by(worker_id=worker_id)
        .order_by(db.PassportSnapshot.created_at.desc())
        .first()
    )
    if snapshot is not None:
        story.append(
            Paragraph(
                f"Signed Financial Passport: {snapshot.id} (SHA-256 {snapshot.sha256[:16]}…). "
                f"Check it at {config.BASE_URL}/verify/{snapshot.id}",
                small_style,
            )
        )

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(regular, 8)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawString(20 * mm, 12 * mm, f"TangTua AI · {FOOTER}")
        canvas.drawRightString(A4[0] - 20 * mm, 12 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=20 * mm,
        title=f"Income statement {month}", author="TangTua AI (prototype)",
    )
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def list_statements(session: Session, worker_id: str = DEMO_WORKER_ID) -> list[dict]:
    totals: dict[str, int] = {}
    for line in session.query(db.IncomeLine).filter_by(worker_id=worker_id):
        month = line.earned_on[:7]
        totals.setdefault(month, 0)
        if line.counted:
            totals[month] += line.amount_thb
    current = clock.today_bkk(session).strftime("%Y-%m")
    return [
        {"month": month, "counted_thb": amount, "url": f"/api/statement/{month}.pdf", "in_progress": month == current}
        for month, amount in sorted(totals.items(), reverse=True)
    ]
