"""Word (.docx) and PDF exports of a report, generated on the server (offline).

Generic professional layout until NHA provides a template: logos and title,
an executive summary, then one numbered section per block with the figure,
its chart, a compact table, what the metric measures, the analysis and any
data notes; page numbers and the AI disclaimer in the footer. Every figure is
the block's computed data (exports recompute from the report spec).
"""
from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path

from app.reports import charts
from app.reports.facts import display

ASSETS = Path(__file__).resolve().parent / "assets"
NAVY = (0x26, 0x44, 0x88)
DISCLAIMER = ("AI-generated analysis may contain inaccuracies. Please verify the results before taking actions. "
              "All figures are computed from ABDM data.")
DISCLAIMER_SHORT = "AI-generated analysis may contain inaccuracies. Please verify the results before taking actions."
TABLE_ROWS = 15
LIST_COLS = 6  # a saved metric's plain table: at most this many columns in print


def _pretty(col: str) -> str:
    return {"value": "Value", "period": "Period", "state": "State", "district": "District",
            "ownership": "Ownership", "facility_type": "Facility type", "professional_type": "Professional type",
            "document_type": "Document type", "bridge": "Bridge", "facility": "Facility",
            "payment_status": "Payment status", "service_type": "Service type", "status": "Status"}.get(
        col, col.replace("_", " ").capitalize())


def _headline(b: dict) -> tuple[str, str]:
    """(big figure, comparison line) for a value block."""
    f = b.get("facts") or {}
    big = f.get("value_display", "—")
    line = f.get("label") or ""  # a saved metric's "which state …": whose figure it is
    if f.get("previous_display"):
        d = f.get("direction")
        ch = f.get("change_pct_display") or f.get("change_display")
        line = (f"{'▲' if d == 'up' else '▼' if d == 'down' else '■'} {ch} vs {f['previous_period']} "
                f"({f['previous_display']})") if d != "unchanged" else f"Unchanged vs {f['previous_period']}"
    return big, line


def _cell(v) -> str:
    from app.reports.facts import indian

    if v is None:
        return "—"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        return indian(v, 0 if float(v).is_integer() else 2)
    s = str(v)
    return s if len(s) <= 60 else s[:59] + "…"


def _list_table(b: dict) -> tuple[list[str], list[list[str]], str | None]:
    """A saved metric's result shown as it is: columns as returned, nothing derived."""
    cols, rows = b.get("columns") or [], b.get("rows") or []
    show = cols[:LIST_COLS]
    body = [[_cell(r.get(c)) for c in show] for r in rows[:TABLE_ROWS]]
    more = [f"{len(rows) - TABLE_ROWS} more rows" if len(rows) > TABLE_ROWS else "",
            f"{len(cols) - LIST_COLS} more columns" if len(cols) > LIST_COLS else ""]
    more = [m for m in more if m]
    return [_pretty(c) for c in show], body, ("and " + " and ".join(more) + " (see the app)") if more else None


def _table(b: dict) -> tuple[list[str], list[list[str]], str | None]:
    """Header, body rows and an optional 'and N more' note, formatted for print."""
    cols = b.get("columns") or []
    rows = b.get("rows") or []
    unit = b["metric"]["unit"]
    if not cols or b["metric"]["shape"] == "value":
        return [], [], None
    if b["metric"]["shape"] == "list":
        return _list_table(b)
    lab = cols[0]
    additive = b["metric"].get("additive", True)
    total = sum(float(r.get("value") or 0) for r in rows) or 0
    shares = (b["metric"]["shape"] in ("ranking", "mix") and additive and not b["metric"].get("top_n")
              and total > 0)
    head = [b["metric"].get("label_name") or _pretty(lab), b["metric"]["measure"] or "Value"] + \
        (["Share"] if shares else [])
    body = []
    for r in rows[:TABLE_ROWS]:
        v = float(r.get("value") or 0)
        body.append([str(r.get(lab)), display(v, unit)] + ([f"{v / total * 100:.1f}%"] if shares else []))
    more = f"and {len(rows) - TABLE_ROWS} more" if len(rows) > TABLE_ROWS else None
    if b["metric"]["shape"] != "trend" and additive and not b["metric"].get("top_n") and len(rows) > 1:
        body.append(["Total", display(total, unit)] + (["100%"] if shares else []))
    return head, body, more


def _notes(b: dict) -> list[str]:
    out = []
    if (b.get("coverage") or {}).get("note"):
        out.append(b["coverage"]["note"])
    if b.get("comparison_note"):
        out.append(b["comparison_note"])
    if b["metric"].get("top_n"):
        out.append(f"Top {b['metric']['top_n']} shown.")
    return out


# =========================================================================== PDF (ReportLab)
def to_pdf(report: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.platypus import (Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table,
                                    TableStyle)

    import matplotlib

    fdir = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    if "DejaVu" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("DejaVu", str(fdir / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(fdir / "DejaVuSans-Bold.ttf")))
        pdfmetrics.registerFont(TTFont("DejaVu-Oblique", str(fdir / "DejaVuSans-Oblique.ttf")))
        from reportlab.lib.fonts import addMapping

        addMapping("DejaVu", 0, 0, "DejaVu")
        addMapping("DejaVu", 1, 0, "DejaVu-Bold")
        addMapping("DejaVu", 0, 1, "DejaVu-Oblique")
        addMapping("DejaVu", 1, 1, "DejaVu-Bold")
    navy = colors.Color(*(c / 255 for c in NAVY))
    ink, muted, line = colors.HexColor("#111827"), colors.HexColor("#4b5563"), colors.HexColor("#e5e7eb")
    st = {
        "title": ParagraphStyle("t", fontName="DejaVu-Bold", fontSize=22, leading=27, textColor=ink, spaceAfter=4),
        "sub": ParagraphStyle("s", fontName="DejaVu", fontSize=11, leading=15, textColor=muted),
        "h1": ParagraphStyle("h1", fontName="DejaVu-Bold", fontSize=14, leading=18, textColor=navy,
                             spaceBefore=14, spaceAfter=6),
        "h2": ParagraphStyle("h2", fontName="DejaVu-Bold", fontSize=12, leading=16, textColor=ink,
                             spaceBefore=12, spaceAfter=4),
        "body": ParagraphStyle("b", fontName="DejaVu", fontSize=9.5, leading=14, textColor=ink, alignment=TA_LEFT),
        "muted": ParagraphStyle("m", fontName="DejaVu", fontSize=8.5, leading=12, textColor=muted),
        "note": ParagraphStyle("n", fontName="DejaVu-Oblique", fontSize=8, leading=11, textColor=muted),
        "big": ParagraphStyle("big", fontName="DejaVu-Bold", fontSize=20, leading=24, textColor=navy),
        "cell": ParagraphStyle("c", fontName="DejaVu", fontSize=8, leading=10, textColor=ink),
        "cell_h": ParagraphStyle("ch", fontName="DejaVu-Bold", fontSize=8, leading=10, textColor=navy),
        "bullet": ParagraphStyle("bl", fontName="DejaVu", fontSize=9.5, leading=14, textColor=ink, leftIndent=12,
                                 bulletIndent=2),
    }

    def esc(s: str) -> str:
        return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    class Numbered(rl_canvas.Canvas):
        """Two passes so the footer can say 'Page X of Y'."""

        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for p in self._pages:
                self.__dict__.update(p)
                w, h = A4
                self.setStrokeColor(line)
                self.line(2 * cm, 1.75 * cm, w - 2 * cm, 1.75 * cm)
                self.setFont("DejaVu", 7)
                self.setFillColor(muted)
                self.drawString(2 * cm, 1.35 * cm, DISCLAIMER_SHORT)
                self.drawString(2 * cm, 1.0 * cm, "All figures are computed from ABDM data.")
                self.drawRightString(w - 2 * cm, 1.0 * cm, f"Page {self._pageNumber} of {total}")
                if self._pageNumber > 1:
                    self.drawString(2 * cm, h - 1.3 * cm, report.get("title", "Report"))
                    self.drawRightString(w - 2 * cm, h - 1.3 * cm, "NHA Analytics Co-Pilot")
                super().showPage()
            super().save()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=2 * cm,
                            bottomMargin=2.2 * cm, title=report.get("title", "Report"), author="NHA Analytics Co-Pilot")
    width = A4[0] - 4 * cm
    story = []
    logo_row = Table([[Image(str(ASSETS / "nha.png"), width=3.4 * cm, height=1.48 * cm),
                       Image(str(ASSETS / "abdm-emblem.png"), width=1.5 * cm, height=1.27 * cm),
                       Image(str(ASSETS / "abdm-wordmark.png"), width=4.6 * cm, height=1.28 * cm)]],
                     colWidths=[3.8 * cm, 1.8 * cm, 5 * cm], hAlign="LEFT")
    logo_row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [logo_row, Spacer(1, 0.9 * cm), Paragraph(esc(report.get("title", "Report")), st["title"]),
              Paragraph(esc(report.get("subtitle", "")), st["sub"]),
              Paragraph(f"Generated {esc(report.get('generated', ''))} · NHA Analytics Co-Pilot", st["muted"]),
              Spacer(1, 0.3 * cm)]
    summ = report.get("summary") or {}
    if summ.get("summary") or summ.get("highlights"):
        story.append(Paragraph("Executive summary", st["h1"]))
        if summ.get("summary"):
            story.append(Paragraph(esc(summ["summary"]), st["body"]))
        for h in summ.get("highlights") or []:
            story.append(Paragraph(esc(h), st["bullet"], bulletText="•"))
    for i, item in enumerate(report.get("blocks") or [], 1):
        b = item["block"]
        parts = [Paragraph(f"{i}. {esc(b['metric']['title'])}", st["h2"]),
                 Paragraph(esc(f"{b.get('period_label', '')} · {b.get('place') or 'All India'}"), st["muted"]),
                 Spacer(1, 4)]
        if b.get("error"):
            parts.append(Paragraph(esc(b["error"]), st["note"]))
            story.append(KeepTogether(parts))
            continue
        if b["metric"]["shape"] == "value":
            big, comp = _headline(b)
            parts.append(Paragraph(esc(big), st["big"]))
            if comp:
                parts.append(Paragraph(esc(comp), st["muted"]))
        png = charts.render(b, item.get("chart") or b["metric"]["charts"][0])
        if png:
            img = Image(io.BytesIO(png))
            ratio = img.imageHeight / img.imageWidth
            img.drawWidth, img.drawHeight = width, width * ratio
            parts.append(img)  # the heading never ends a page without its chart
        story.append(KeepTogether(parts))
        head, body, more = _table(b)
        if png and b["metric"]["shape"] == "trend":
            body = []  # the chart carries a trend; the table view shows every point
        if body:
            plain = b["metric"]["shape"] == "list"
            data = ([[Paragraph(esc(c), st["cell_h"]) for c in head]] +
                    [[Paragraph(esc(c), st["cell"]) for c in row] for row in body]) if plain else [head] + body
            t = Table(data, colWidths=[width / len(head)] * len(head) if plain else None, hAlign="LEFT",
                      repeatRows=1)
            t.setStyle(TableStyle([
                ("FONT", (0, 0), (-1, 0), "DejaVu-Bold", 8.5), ("FONT", (0, 1), (-1, -1), "DejaVu", 8.5),
                ("TEXTCOLOR", (0, 0), (-1, 0), navy), ("LINEBELOW", (0, 0), (-1, 0), 0.8, navy),
                ("LINEBELOW", (0, 1), (-1, -1), 0.3, line), ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]))
            if body and body[-1][0] == "Total":
                t.setStyle(TableStyle([("FONT", (0, len(body)), (-1, len(body)), "DejaVu-Bold", 8.5),
                                       ("LINEABOVE", (0, len(body)), (-1, len(body)), 0.8, ink)]))
            story += [Spacer(1, 4), t]
            if more:
                story.append(Paragraph(esc(more), st["note"]))
        story += [Spacer(1, 5), Paragraph(f"<b>What this measures.</b> {esc(b['metric']['explainer'])}", st["body"])]
        an = item.get("analysis") or {}
        if an.get("text"):
            story.append(Paragraph(f"<b>Analysis.</b> {esc(an['text'])}", st["body"]))
        for n in _notes(b):
            story.append(Paragraph(esc(n), st["note"]))
    doc.build(story, canvasmaker=Numbered)
    return buf.getvalue()


# =========================================================================== Word (python-docx)
def to_docx(report: dict) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    navy = RGBColor(*NAVY)
    muted = RGBColor(0x4B, 0x55, 0x63)
    d = Document()
    for s in d.sections:
        s.left_margin = s.right_margin = Cm(2)
        s.top_margin, s.bottom_margin = Cm(2), Cm(2)
    base = d.styles["Normal"]
    base.font.name, base.font.size = "Calibri", Pt(10.5)

    def field(par, code: str):
        r = par.add_run()
        for tag, text in (("begin", None), (None, code), ("end", None)):
            if tag:
                el = OxmlElement("w:fldChar")
                el.set(qn("w:fldCharType"), tag)
            else:
                el = OxmlElement("w:instrText")
                el.set(qn("xml:space"), "preserve")
                el.text = text
            r._r.append(el)
        return r

    sec = d.sections[0]
    fp = sec.footer.paragraphs[0]
    fp.text = ""
    run = fp.add_run(DISCLAIMER + "   Page ")
    run.font.size, run.font.color.rgb = Pt(7.5), muted
    field(fp, "PAGE")
    r2 = fp.add_run(" of ")
    r2.font.size = Pt(7.5)
    field(fp, "NUMPAGES")
    hp = sec.header.paragraphs[0]
    hp.text = f"{report.get('title', 'Report')}  ·  NHA Analytics Co-Pilot"
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for rr in hp.runs:
        rr.font.size, rr.font.color.rgb = Pt(8), muted

    logos = d.add_paragraph()
    logos.add_run().add_picture(str(ASSETS / "nha.png"), height=Cm(1.5))
    logos.add_run("      ")
    logos.add_run().add_picture(str(ASSETS / "abdm-emblem.png"), height=Cm(1.3))
    logos.add_run("  ")
    logos.add_run().add_picture(str(ASSETS / "abdm-wordmark.png"), height=Cm(1.3))
    t = d.add_paragraph()
    tr = t.add_run(report.get("title", "Report"))
    tr.bold, tr.font.size = True, Pt(22)
    sp = d.add_paragraph()
    sr = sp.add_run(report.get("subtitle", ""))
    sr.font.size, sr.font.color.rgb = Pt(11.5), muted
    gp = d.add_paragraph()
    gr = gp.add_run(f"Generated {report.get('generated', '')} · NHA Analytics Co-Pilot")
    gr.font.size, gr.font.color.rgb = Pt(9), muted

    def heading(text: str, size: float, color=None):
        p = d.add_paragraph()
        p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(12), Pt(4)
        p.paragraph_format.keep_with_next = True
        r = p.add_run(text)
        r.bold, r.font.size = True, Pt(size)
        if color:
            r.font.color.rgb = color
        return p

    summ = report.get("summary") or {}
    if summ.get("summary") or summ.get("highlights"):
        heading("Executive summary", 14, navy)
        if summ.get("summary"):
            d.add_paragraph(summ["summary"])
        for h in summ.get("highlights") or []:
            d.add_paragraph(h, style="List Bullet")
    for i, item in enumerate(report.get("blocks") or [], 1):
        b = item["block"]
        heading(f"{i}. {b['metric']['title']}", 12.5)
        mp = d.add_paragraph()
        mr = mp.add_run(f"{b.get('period_label', '')} · {b.get('place') or 'All India'}")
        mr.font.size, mr.font.color.rgb = Pt(9), muted
        if b.get("error"):
            d.add_paragraph(b["error"])
            continue
        if b["metric"]["shape"] == "value":
            big, comp = _headline(b)
            bp = d.add_paragraph()
            br = bp.add_run(big)
            br.bold, br.font.size, br.font.color.rgb = True, Pt(20), navy
            if comp:
                cp = d.add_paragraph()
                cr = cp.add_run(comp)
                cr.font.size, cr.font.color.rgb = Pt(9.5), muted
        png = charts.render(b, item.get("chart") or b["metric"]["charts"][0])
        if png:
            d.add_picture(io.BytesIO(png), width=Cm(16.5))
        head, body, more = _table(b)
        if png and b["metric"]["shape"] == "trend":
            body = []  # the chart carries a trend
        if body:
            tbl = d.add_table(rows=1, cols=len(head))
            tbl.style = "Light List Accent 1"
            for j, h in enumerate(head):
                tbl.rows[0].cells[j].text = h
            for row in body:
                cells = tbl.add_row().cells
                for j, v in enumerate(row):
                    cells[j].text = v
                    if j > 0:
                        cells[j].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
            if more:
                np_ = d.add_paragraph()
                nr = np_.add_run(more)
                nr.italic, nr.font.size = True, Pt(8.5)
        wp = d.add_paragraph()
        wp.add_run("What this measures. ").bold = True
        wp.add_run(b["metric"]["explainer"])
        an = item.get("analysis") or {}
        if an.get("text"):
            ap = d.add_paragraph()
            ap.add_run("Analysis. ").bold = True
            ap.add_run(an["text"])
        for n in _notes(b):
            np_ = d.add_paragraph()
            nr = np_.add_run(n)
            nr.italic, nr.font.size, nr.font.color.rgb = True, Pt(8.5), muted
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def now_label() -> str:
    return datetime.now().strftime("%d %b %Y, %I:%M %p")
