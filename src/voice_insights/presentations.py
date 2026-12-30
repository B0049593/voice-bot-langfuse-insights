"""Leadership-ready PowerPoint (.pptx) deck generator with native editable charts."""

from __future__ import annotations

from pathlib import Path

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

from .models import InsightsReport

# Executive color palette
NAVY = RGBColor(15, 23, 42)        # #0F172A
SLATE_DARK = RGBColor(30, 41, 59)  # #1E293B
SLATE_MID = RGBColor(71, 85, 105)  # #475569
SLATE_LIGHT = RGBColor(148, 163, 184)
CANVAS = RGBColor(248, 250, 252)   # #F8FAFC
WHITE = RGBColor(255, 255, 255)
BORDER = RGBColor(226, 232, 240)   # #E2E8F0

BLUE = RGBColor(37, 99, 235)       # #2563EB
TEAL = RGBColor(13, 148, 136)      # #0D9488
AMBER = RGBColor(217, 119, 6)      # #D97706
RED = RGBColor(220, 38, 38)        # #DC2626
INDIGO = RGBColor(79, 70, 229)     # #4F46E5

FONT_FAMILY = "Calibri"


def generate_pptx_presentation(report: InsightsReport, output_path: Path | str) -> Path:
    """Create an 8-slide widescreen leadership PowerPoint presentation."""
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    _build_title_slide(prs, blank_layout, report)
    _build_executive_summary_slide(prs, blank_layout, report)
    _build_funnel_and_dispositions_slide(prs, blank_layout, report)
    _build_engagement_dropoff_slide(prs, blank_layout, report)
    _build_objections_and_competitors_slide(prs, blank_layout, report)
    _build_operations_and_latency_slide(prs, blank_layout, report)
    _build_economics_and_releases_slide(prs, blank_layout, report)
    _build_action_plan_slide(prs, blank_layout, report)

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out))
    return out


def _set_bg(slide, color: RGBColor) -> None:
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = color


def _add_slide_header(slide, title: str, subtitle: str, slide_num: int) -> None:
    _set_bg(slide, CANVAS)

    # Top accent bar
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.08))
    bar.fill.solid()
    bar.fill.fore_color.rgb = BLUE
    bar.line.fill.background()

    # Title
    tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.28), Inches(11.5), Inches(0.55))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_top = tf.margin_right = tf.margin_bottom = 0
    p = tf.paragraphs[0]
    p.text = title
    p.font.name = FONT_FAMILY
    p.font.size = Pt(24)
    p.font.bold = True
    p.font.color.rgb = NAVY

    # Subtitle
    stb = slide.shapes.add_textbox(Inches(0.6), Inches(0.80), Inches(11.5), Inches(0.32))
    stf = stb.text_frame
    stf.word_wrap = True
    stf.margin_left = stf.margin_top = stf.margin_right = stf.margin_bottom = 0
    sp = stf.paragraphs[0]
    sp.text = subtitle
    sp.font.name = FONT_FAMILY
    sp.font.size = Pt(12)
    sp.font.color.rgb = SLATE_MID

    # Divider line
    div = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.6), Inches(1.18), Inches(12.133), Inches(0.015))
    div.fill.solid()
    div.fill.fore_color.rgb = BORDER
    div.line.fill.background()

    # Footer
    ftb = slide.shapes.add_textbox(Inches(0.6), Inches(7.12), Inches(10.5), Inches(0.25))
    ftf = ftb.text_frame
    fp = ftf.paragraphs[0]
    fp.text = "Outbound Wi-Fi Lead Qualification Voice Bot  |  Langfuse Call Insights"
    fp.font.name = FONT_FAMILY
    fp.font.size = Pt(9)
    fp.font.color.rgb = SLATE_LIGHT

    ntb = slide.shapes.add_textbox(Inches(11.8), Inches(7.12), Inches(0.933), Inches(0.25))
    np = ntb.text_frame.paragraphs[0]
    np.alignment = PP_ALIGN.RIGHT
    np.text = f"{slide_num} / 8"
    np.font.name = FONT_FAMILY
    np.font.size = Pt(9)
    np.font.color.rgb = SLATE_LIGHT


def _add_card(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    accent: RGBColor | None = None,
) -> None:
    card = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE,
        Inches(left),
        Inches(top),
        Inches(width),
        Inches(height),
    )
    card.adjustments[0] = 0.04
    card.fill.solid()
    card.fill.fore_color.rgb = WHITE
    card.line.color.rgb = BORDER
    card.line.width = Pt(1)

    if accent:
        strip = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(left),
            Inches(top),
            Inches(width),
            Inches(0.07),
        )
        strip.fill.solid()
        strip.fill.fore_color.rgb = accent
        strip.line.fill.background()


def _add_kpi_card(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    label: str,
    value: str,
    subtext: str,
    accent: RGBColor,
) -> None:
    _add_card(slide, left, top, width, height, accent=accent)

    tb = slide.shapes.add_textbox(Inches(left + 0.18), Inches(top + 0.18), Inches(width - 0.36), Inches(height - 0.28))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0

    p1 = tf.paragraphs[0]
    p1.text = label.upper()
    p1.font.name = FONT_FAMILY
    p1.font.size = Pt(9.5)
    p1.font.bold = True
    p1.font.color.rgb = SLATE_MID

    p2 = tf.add_paragraph()
    p2.text = value
    p2.space_before = Pt(6)
    p2.font.name = FONT_FAMILY
    p2.font.size = Pt(26)
    p2.font.bold = True
    p2.font.color.rgb = NAVY

    p3 = tf.add_paragraph()
    p3.text = subtext
    p3.space_before = Pt(4)
    p3.font.name = FONT_FAMILY
    p3.font.size = Pt(10)
    p3.font.color.rgb = SLATE_MID


def _style_table_cell(cell, text: str, font_size: int = 10.5, bold: bool = False, color: RGBColor = SLATE_DARK, fill: RGBColor | None = None, align=PP_ALIGN.LEFT) -> None:
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    cell.margin_left = Inches(0.10)
    cell.margin_right = Inches(0.10)
    cell.margin_top = Inches(0.05)
    cell.margin_bottom = Inches(0.05)
    if fill:
        cell.fill.solid()
        cell.fill.fore_color.rgb = fill
    p = cell.text_frame.paragraphs[0]
    p.alignment = align
    p.text = text
    p.font.name = FONT_FAMILY
    p.font.size = Pt(font_size)
    p.font.bold = bold
    p.font.color.rgb = color


def _build_title_slide(prs: Presentation, layout, report: InsightsReport) -> None:
    slide = prs.slides.add_slide(layout)
    _set_bg(slide, NAVY)

    # Decorative vertical accent bar
    accent = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.8), Inches(1.4), Inches(0.10), Inches(4.5))
    accent.fill.solid()
    accent.fill.fore_color.rgb = TEAL
    accent.line.fill.background()

    # Tagline pill
    pill = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(1.2), Inches(1.45), Inches(3.8), Inches(0.42))
    pill.adjustments[0] = 0.5
    pill.fill.solid()
    pill.fill.fore_color.rgb = BLUE
    pill.line.fill.background()
    ptf = pill.text_frame
    pp = ptf.paragraphs[0]
    pp.alignment = PP_ALIGN.CENTER
    pp.text = "LEADERSHIP PERFORMANCE REVIEW"
    pp.font.name = FONT_FAMILY
    pp.font.size = Pt(11)
    pp.font.bold = True
    pp.font.color.rgb = WHITE

    # Main Title
    tb = slide.shapes.add_textbox(Inches(1.2), Inches(2.15), Inches(11.0), Inches(1.8))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "Outbound Wi-Fi Voice Bot\nCall Insights & Qualification Analytics"
    p.font.name = FONT_FAMILY
    p.font.size = Pt(38)
    p.font.bold = True
    p.font.color.rgb = WHITE

    # Subtitle
    stb = slide.shapes.add_textbox(Inches(1.2), Inches(4.15), Inches(10.5), Inches(1.1))
    stf = stb.text_frame
    stf.word_wrap = True
    sp = stf.paragraphs[0]
    sp.text = (
        f"Analysis Window: {report.date_start} to {report.date_end} ({report.period_label})\n"
        f"Calls Analyzed: {report.total_calls:,}   |   Positive Outcome Rate: {report.positive_outcome_rate_pct:.1f}%   |   "
        f"Qualified Leads: {report.qualified_count:,}"
    )
    sp.font.name = FONT_FAMILY
    sp.font.size = Pt(15)
    sp.font.color.rgb = RGBColor(203, 213, 225)

    # Bottom metadata
    mtb = slide.shapes.add_textbox(Inches(1.2), Inches(6.55), Inches(10.5), Inches(0.4))
    mp = mtb.text_frame.paragraphs[0]
    mp.text = f"Data Source: Intranet Langfuse Telemetry  |  Generated: {report.generated_at}"
    mp.font.name = FONT_FAMILY
    mp.font.size = Pt(11)
    mp.font.color.rgb = SLATE_LIGHT


def _build_executive_summary_slide(prs: Presentation, layout, report: InsightsReport) -> None:
    slide = prs.slides.add_slide(layout)
    _add_slide_header(
        slide,
        "Executive Summary & Headline KPIs",
        f"Outbound Wi-Fi lead qualification performance across {report.total_calls:,} calls ({report.date_start} to {report.date_end})",
        slide_num=2,
    )

    p95_str = f"{report.p95_llm_latency_ms:.0f} ms" if report.p95_llm_latency_ms is not None else "N/A"
    p50_sub = f"P50: {report.p50_llm_latency_ms:.0f} ms" if report.p50_llm_latency_ms is not None else "No latency spans"
    cpql_str = (
        f"${report.cost_per_qualified_lead_usd:.2f}"
        if report.cost_per_qualified_lead_usd is not None and report.total_cost_usd > 0
        else "N/A"
    )
    cost_sub = f"Total spend: ${report.total_cost_usd:.2f}" if report.total_cost_usd > 0 else "Cost not logged"

    kpis = [
        ("Total Calls", f"{report.total_calls:,}", f"{report.engaged_rate_pct:.1f}% engaged (>15s)", BLUE),
        (
            "Positive Outcome",
            f"{report.positive_outcome_rate_pct:.1f}%",
            f"{report.qualified_count:,} Qualified + {report.callback_count:,} Callbacks",
            TEAL,
        ),
        (
            "Avg Call Duration",
            f"{report.avg_duration_sec:.0f}s",
            f"Median {report.median_duration_sec:.0f}s | {report.avg_turns:.1f} turns",
            INDIGO,
        ),
        (
            "P95 Bot Latency",
            p95_str,
            f"{p50_sub} | {report.error_rate_pct:.1f}% errors",
            AMBER if (report.p95_llm_latency_ms or 0) > 1500 else TEAL,
        ),
        ("Cost / Qualified Lead", cpql_str, cost_sub, NAVY),
    ]

    card_w = 2.28
    gap = 0.18
    start_x = 0.6
    for i, (label, val, sub, accent) in enumerate(kpis):
        _add_kpi_card(
            slide,
            left=start_x + i * (card_w + gap),
            top=1.42,
            width=card_w,
            height=1.55,
            label=label,
            value=val,
            subtext=sub,
            accent=accent,
        )

    # Takeaways panel
    _add_card(slide, left=0.6, top=3.22, width=12.133, height=3.65, accent=NAVY)
    tb = slide.shapes.add_textbox(Inches(0.85), Inches(3.42), Inches(11.6), Inches(3.3))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0

    hdr = tf.paragraphs[0]
    hdr.text = "Key Leadership Takeaways"
    hdr.font.name = FONT_FAMILY
    hdr.font.size = Pt(16)
    hdr.font.bold = True
    hdr.font.color.rgb = NAVY

    for item in report.executive_takeaways:
        p = tf.add_paragraph()
        p.text = f"•  {item}"
        p.space_before = Pt(11)
        p.font.name = FONT_FAMILY
        p.font.size = Pt(13)
        p.font.color.rgb = SLATE_DARK


def _build_funnel_and_dispositions_slide(prs: Presentation, layout, report: InsightsReport) -> None:
    slide = prs.slides.add_slide(layout)
    _add_slide_header(
        slide,
        "Lead Qualification Funnel & Call Dispositions",
        "Conversion progression from connected outbound dial to qualified Wi-Fi sales lead",
        slide_num=3,
    )

    # Left card: Visual funnel bars
    _add_card(slide, left=0.6, top=1.42, width=5.95, height=5.45, accent=BLUE)
    ftitle = slide.shapes.add_textbox(Inches(0.85), Inches(1.62), Inches(5.4), Inches(0.4))
    fp = ftitle.text_frame.paragraphs[0]
    fp.text = "Outbound Qualification Funnel"
    fp.font.name = FONT_FAMILY
    fp.font.size = Pt(15)
    fp.font.bold = True
    fp.font.color.rgb = NAVY

    bar_colors = [NAVY, BLUE, INDIGO, TEAL, RGBColor(16, 185, 129), RGBColor(5, 150, 105)]
    max_bar_w = 5.35
    y = 2.18
    for idx, stage in enumerate(report.funnel):
        # Stage label
        lbl = slide.shapes.add_textbox(Inches(0.85), Inches(y), Inches(5.4), Inches(0.28))
        lp = lbl.text_frame.paragraphs[0]
        lp.text = f"{stage.name}"
        lp.font.name = FONT_FAMILY
        lp.font.size = Pt(11)
        lp.font.bold = True
        lp.font.color.rgb = SLATE_DARK

        # Background track
        track = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.85), Inches(y + 0.28), Inches(max_bar_w), Inches(0.32))
        track.adjustments[0] = 0.25
        track.fill.solid()
        track.fill.fore_color.rgb = RGBColor(241, 245, 249)
        track.line.fill.background()

        # Filled bar
        fill_w = max(0.35, max_bar_w * (stage.pct_of_total / 100.0))
        bar = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.85), Inches(y + 0.28), Inches(fill_w), Inches(0.32))
        bar.adjustments[0] = 0.25
        bar.fill.solid()
        bar.fill.fore_color.rgb = bar_colors[idx % len(bar_colors)]
        bar.line.fill.background()

        # Metric text right-aligned on track
        val_tb = slide.shapes.add_textbox(Inches(0.95), Inches(y + 0.29), Inches(5.15), Inches(0.30))
        vp = val_tb.text_frame.paragraphs[0]
        vp.alignment = PP_ALIGN.RIGHT
        vp.text = f"{stage.count:,}  ({stage.pct_of_total:.1f}%)"
        vp.font.name = FONT_FAMILY
        vp.font.size = Pt(10.5)
        vp.font.bold = True
        vp.font.color.rgb = WHITE if stage.pct_of_total >= 65 else NAVY

        y += 0.76

    # Right card: Native editable bar chart of call dispositions
    _add_card(slide, left=6.78, top=1.42, width=5.95, height=5.45, accent=TEAL)
    ctitle = slide.shapes.add_textbox(Inches(7.02), Inches(1.62), Inches(5.4), Inches(0.4))
    cp = ctitle.text_frame.paragraphs[0]
    cp.text = "Call Outcome Breakdown (Editable Chart)"
    cp.font.name = FONT_FAMILY
    cp.font.size = Pt(15)
    cp.font.bold = True
    cp.font.color.rgb = NAVY

    disp_items = list(report.dispositions.items())[:8]
    if disp_items:
        chart_data = CategoryChartData()
        chart_data.categories = [k for k, _ in disp_items]
        chart_data.add_series("Calls", [v for _, v in disp_items])
        chart = slide.shapes.add_chart(
            XL_CHART_TYPE.BAR_CLUSTERED,
            Inches(6.95),
            Inches(2.10),
            Inches(5.6),
            Inches(4.55),
            chart_data,
        ).chart
        chart.has_legend = False
        plot = chart.plots[0]
        plot.has_data_labels = True
        plot.data_labels.font.size = Pt(10)
        plot.data_labels.font.color.rgb = SLATE_DARK
        series = chart.series[0]
        series.format.fill.solid()
        series.format.fill.fore_color.rgb = TEAL
        chart.category_axis.tick_labels.font.size = Pt(10)
        chart.value_axis.tick_labels.font.size = Pt(9)


def _build_engagement_dropoff_slide(prs: Presentation, layout, report: InsightsReport) -> None:
    slide = prs.slides.add_slide(layout)
    _add_slide_header(
        slide,
        "Engagement Depth & Drop-Off Diagnostics",
        "Identifying where prospects hang up across call duration and conversational turn depth",
        slide_num=4,
    )

    # Left: Duration Buckets chart
    _add_card(slide, left=0.6, top=1.42, width=5.95, height=4.45, accent=INDIGO)
    t1 = slide.shapes.add_textbox(Inches(0.85), Inches(1.60), Inches(5.4), Inches(0.35))
    p1 = t1.text_frame.paragraphs[0]
    p1.text = "Call Duration Distribution"
    p1.font.name = FONT_FAMILY
    p1.font.size = Pt(15)
    p1.font.bold = True
    p1.font.color.rgb = NAVY

    if report.duration_buckets:
        c1_data = CategoryChartData()
        c1_data.categories = list(report.duration_buckets.keys())
        c1_data.add_series("Calls", list(report.duration_buckets.values()))
        c1 = slide.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED,
            Inches(0.75),
            Inches(2.05),
            Inches(5.65),
            Inches(3.65),
            c1_data,
        ).chart
        c1.has_legend = False
        c1.plots[0].has_data_labels = True
        c1.plots[0].data_labels.font.size = Pt(10)
        c1.series[0].format.fill.solid()
        c1.series[0].format.fill.fore_color.rgb = INDIGO
        c1.category_axis.tick_labels.font.size = Pt(9.5)

    # Right: Turn Drop-Off chart
    _add_card(slide, left=6.78, top=1.42, width=5.95, height=4.45, accent=BLUE)
    t2 = slide.shapes.add_textbox(Inches(7.02), Inches(1.60), Inches(5.4), Inches(0.35))
    p2 = t2.text_frame.paragraphs[0]
    p2.text = "Conversation Length (Turn Depth)"
    p2.font.name = FONT_FAMILY
    p2.font.size = Pt(15)
    p2.font.bold = True
    p2.font.color.rgb = NAVY

    if report.turn_dropoff_buckets:
        c2_data = CategoryChartData()
        c2_data.categories = list(report.turn_dropoff_buckets.keys())
        c2_data.add_series("Calls", list(report.turn_dropoff_buckets.values()))
        c2 = slide.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED,
            Inches(6.93),
            Inches(2.05),
            Inches(5.65),
            Inches(3.65),
            c2_data,
        ).chart
        c2.has_legend = False
        c2.plots[0].has_data_labels = True
        c2.plots[0].data_labels.font.size = Pt(10)
        c2.series[0].format.fill.solid()
        c2.series[0].format.fill.fore_color.rgb = BLUE
        c2.category_axis.tick_labels.font.size = Pt(9.5)

    # Bottom insight callout banner
    _add_card(slide, left=0.6, top=6.05, width=12.133, height=0.88, accent=AMBER)
    btb = slide.shapes.add_textbox(Inches(0.85), Inches(6.20), Inches(11.6), Inches(0.62))
    btf = btb.text_frame
    btf.word_wrap = True
    bp = btf.paragraphs[0]
    bp.text = (
        f"Drop-Off Insight: {report.early_dropoff_count:,} calls ({report.early_dropoff_rate_pct:.1f}%) ended under 15s "
        f"or without prospect engagement. Calls reaching >=4 turns average much higher qualification capture; "
        f"optimizing the first 10 seconds yields the highest leverage."
    )
    bp.font.name = FONT_FAMILY
    bp.font.size = Pt(12)
    bp.font.color.rgb = SLATE_DARK


def _build_objections_and_competitors_slide(prs: Presentation, layout, report: InsightsReport) -> None:
    slide = prs.slides.add_slide(layout)
    _add_slide_header(
        slide,
        "Voice of the Customer: Objections & Competitor ISPs",
        "Primary barriers to Wi-Fi conversion, incumbent providers mentioned, and qualification slot capture",
        slide_num=5,
    )

    # Left: Objections chart
    _add_card(slide, left=0.6, top=1.42, width=6.5, height=5.45, accent=AMBER)
    ot = slide.shapes.add_textbox(Inches(0.85), Inches(1.60), Inches(6.0), Inches(0.35))
    op = ot.text_frame.paragraphs[0]
    op.text = "Top Prospect Objections Detected"
    op.font.name = FONT_FAMILY
    op.font.size = Pt(15)
    op.font.bold = True
    op.font.color.rgb = NAVY

    obj_items = list(report.objections.items())[:7]
    if obj_items:
        cd = CategoryChartData()
        cd.categories = [k for k, _ in obj_items]
        cd.add_series("Mentions", [v for _, v in obj_items])
        ch = slide.shapes.add_chart(
            XL_CHART_TYPE.BAR_CLUSTERED,
            Inches(0.75),
            Inches(2.08),
            Inches(6.2),
            Inches(4.55),
            cd,
        ).chart
        ch.has_legend = False
        ch.plots[0].has_data_labels = True
        ch.plots[0].data_labels.font.size = Pt(10)
        ch.series[0].format.fill.solid()
        ch.series[0].format.fill.fore_color.rgb = AMBER
        ch.category_axis.tick_labels.font.size = Pt(10)
    else:
        ntb = slide.shapes.add_textbox(Inches(0.9), Inches(3.2), Inches(5.8), Inches(1.0))
        np = ntb.text_frame.paragraphs[0]
        np.text = "No recurring objection patterns matched in transcripts yet."
        np.font.name = FONT_FAMILY
        np.font.size = Pt(12)
        np.font.color.rgb = SLATE_MID

    # Right top: Qualification slot capture rates
    _add_card(slide, left=7.32, top=1.42, width=5.41, height=2.62, accent=TEAL)
    st = slide.shapes.add_textbox(Inches(7.55), Inches(1.58), Inches(4.9), Inches(0.35))
    sp = st.text_frame.paragraphs[0]
    sp.text = "Qualification Slot Capture Rate"
    sp.font.name = FONT_FAMILY
    sp.font.size = Pt(14)
    sp.font.bold = True
    sp.font.color.rgb = NAVY

    sy = 2.02
    for slot_name, pct in list(report.slot_capture_rates.items())[:4]:
        lbl = slide.shapes.add_textbox(Inches(7.55), Inches(sy), Inches(3.0), Inches(0.24))
        lp = lbl.text_frame.paragraphs[0]
        lp.text = slot_name
        lp.font.name = FONT_FAMILY
        lp.font.size = Pt(10.5)
        lp.font.color.rgb = SLATE_DARK

        val = slide.shapes.add_textbox(Inches(11.35), Inches(sy), Inches(1.1), Inches(0.24))
        vp = val.text_frame.paragraphs[0]
        vp.alignment = PP_ALIGN.RIGHT
        vp.text = f"{pct:.1f}%"
        vp.font.name = FONT_FAMILY
        vp.font.size = Pt(10.5)
        vp.font.bold = True
        vp.font.color.rgb = TEAL

        track = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(7.55), Inches(sy + 0.25), Inches(4.9), Inches(0.14))
        track.adjustments[0] = 0.5
        track.fill.solid()
        track.fill.fore_color.rgb = RGBColor(241, 245, 249)
        track.line.fill.background()

        bar = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(7.55),
            Inches(sy + 0.25),
            Inches(max(0.12, 4.9 * (pct / 100.0))),
            Inches(0.14),
        )
        bar.adjustments[0] = 0.5
        bar.fill.solid()
        bar.fill.fore_color.rgb = TEAL
        bar.line.fill.background()
        sy += 0.48

    # Right bottom: Competitor ISP table
    _add_card(slide, left=7.32, top=4.22, width=5.41, height=2.65, accent=NAVY)
    ct = slide.shapes.add_textbox(Inches(7.55), Inches(4.38), Inches(4.9), Inches(0.35))
    cp = ct.text_frame.paragraphs[0]
    cp.text = "Top Incumbent ISPs Mentioned"
    cp.font.name = FONT_FAMILY
    cp.font.size = Pt(14)
    cp.font.bold = True
    cp.font.color.rgb = NAVY

    comp_items = list(report.competitors.items())[:5]
    if comp_items:
        rows = len(comp_items) + 1
        table = slide.shapes.add_table(rows, 3, Inches(7.55), Inches(4.80), Inches(4.95), Inches(1.85)).table
        table.columns[0].width = Inches(2.55)
        table.columns[1].width = Inches(1.15)
        table.columns[2].width = Inches(1.25)
        _style_table_cell(table.cell(0, 0), "Competitor ISP", bold=True, color=WHITE, fill=NAVY)
        _style_table_cell(table.cell(0, 1), "Mentions", bold=True, color=WHITE, fill=NAVY, align=PP_ALIGN.RIGHT)
        _style_table_cell(table.cell(0, 2), "% of Calls", bold=True, color=WHITE, fill=NAVY, align=PP_ALIGN.RIGHT)
        for r_idx, (comp, cnt) in enumerate(comp_items, start=1):
            bg = CANVAS if r_idx % 2 == 1 else WHITE
            pct = (cnt / report.total_calls) * 100.0 if report.total_calls else 0.0
            _style_table_cell(table.cell(r_idx, 0), comp, fill=bg)
            _style_table_cell(table.cell(r_idx, 1), f"{cnt:,}", fill=bg, align=PP_ALIGN.RIGHT)
            _style_table_cell(table.cell(r_idx, 2), f"{pct:.1f}%", fill=bg, align=PP_ALIGN.RIGHT)
    else:
        ntb = slide.shapes.add_textbox(Inches(7.55), Inches(5.1), Inches(4.9), Inches(0.8))
        np = ntb.text_frame.paragraphs[0]
        np.text = "No competitor ISPs explicitly mentioned in sampled transcripts."
        np.font.name = FONT_FAMILY
        np.font.size = Pt(11)
        np.font.color.rgb = SLATE_MID


def _build_operations_and_latency_slide(prs: Presentation, layout, report: InsightsReport) -> None:
    slide = prs.slides.add_slide(layout)
    _add_slide_header(
        slide,
        "Operational Health: Daily Volume, Latency & Calling Windows",
        "Voice responsiveness SLA, error stability, and daily call volume trends",
        slide_num=6,
    )

    # Left: Daily trend chart
    _add_card(slide, left=0.6, top=1.42, width=7.1, height=5.45, accent=BLUE)
    dt = slide.shapes.add_textbox(Inches(0.85), Inches(1.60), Inches(6.5), Inches(0.35))
    dp = dt.text_frame.paragraphs[0]
    dp.text = "Daily Call Volume & Positive Outcomes"
    dp.font.name = FONT_FAMILY
    dp.font.size = Pt(15)
    dp.font.bold = True
    dp.font.color.rgb = NAVY

    daily = report.daily_metrics[-14:]
    if daily:
        cd = CategoryChartData()
        cd.categories = [d.date[5:] for d in daily]
        cd.add_series("Total Calls", [d.total_calls for d in daily])
        cd.add_series("Qualified + Callback", [d.qualified_calls + d.callback_calls for d in daily])
        ch = slide.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED,
            Inches(0.75),
            Inches(2.05),
            Inches(6.8),
            Inches(4.6),
            cd,
        ).chart
        ch.has_legend = True
        ch.legend.position = XL_LEGEND_POSITION.TOP
        ch.legend.font.size = Pt(10)
        ch.series[0].format.fill.solid()
        ch.series[0].format.fill.fore_color.rgb = BLUE
        ch.series[1].format.fill.solid()
        ch.series[1].format.fill.fore_color.rgb = TEAL
        ch.category_axis.tick_labels.font.size = Pt(9.5)

    # Right top: Latency & Reliability table
    _add_card(slide, left=7.92, top=1.42, width=4.81, height=3.68, accent=INDIGO)
    lt = slide.shapes.add_textbox(Inches(8.15), Inches(1.58), Inches(4.4), Inches(0.35))
    lp = lt.text_frame.paragraphs[0]
    lp.text = "Voice Pipeline Latency & Reliability"
    lp.font.name = FONT_FAMILY
    lp.font.size = Pt(14)
    lp.font.bold = True
    lp.font.color.rgb = NAVY

    def _fmt_ms(v: float | None) -> str:
        return f"{v:.0f} ms" if v is not None else "Not logged"

    metrics_rows = [
        ("LLM Latency (P50 / P95)", f"{_fmt_ms(report.p50_llm_latency_ms)} / {_fmt_ms(report.p95_llm_latency_ms)}"),
        ("Time to First Token (P50)", _fmt_ms(report.p50_ttft_ms)),
        ("STT / TTS Median Latency", f"{_fmt_ms(report.p50_stt_latency_ms)} / {_fmt_ms(report.p50_tts_latency_ms)}"),
        ("Slow Turns (> 2,000 ms)", f"{report.slow_turn_count:,} ({report.slow_turn_rate_pct:.1f}%)"),
        ("Calls with Errors", f"{report.calls_with_errors:,} ({report.error_rate_pct:.1f}%)"),
    ]
    tbl = slide.shapes.add_table(len(metrics_rows) + 1, 2, Inches(8.15), Inches(2.02), Inches(4.36), Inches(2.85)).table
    tbl.columns[0].width = Inches(2.42)
    tbl.columns[1].width = Inches(1.94)
    _style_table_cell(tbl.cell(0, 0), "Telemetry Metric", bold=True, color=WHITE, fill=NAVY)
    _style_table_cell(tbl.cell(0, 1), "Observed Value", bold=True, color=WHITE, fill=NAVY, align=PP_ALIGN.RIGHT)
    for idx, (m_name, m_val) in enumerate(metrics_rows, start=1):
        bg = CANVAS if idx % 2 == 1 else WHITE
        _style_table_cell(tbl.cell(idx, 0), m_name, font_size=10, fill=bg)
        _style_table_cell(tbl.cell(idx, 1), m_val, font_size=10, bold=True, fill=bg, align=PP_ALIGN.RIGHT)

    # Right bottom: Best calling window card
    _add_card(slide, left=7.92, top=5.30, width=4.81, height=1.57, accent=TEAL)
    wtb = slide.shapes.add_textbox(Inches(8.15), Inches(5.48), Inches(4.35), Inches(1.25))
    wtf = wtb.text_frame
    wtf.word_wrap = True
    wp1 = wtf.paragraphs[0]
    wp1.text = "PEAK OUTBOUND CALLING WINDOW"
    wp1.font.name = FONT_FAMILY
    wp1.font.size = Pt(10)
    wp1.font.bold = True
    wp1.font.color.rgb = TEAL

    wp2 = wtf.add_paragraph()
    wp2.space_before = Pt(8)
    wp2.text = report.best_calling_window or "Insufficient hourly call spread to rank windows yet."
    wp2.font.name = FONT_FAMILY
    wp2.font.size = Pt(13)
    wp2.font.bold = True
    wp2.font.color.rgb = NAVY


def _build_economics_and_releases_slide(prs: Presentation, layout, report: InsightsReport) -> None:
    slide = prs.slides.add_slide(layout)
    _add_slide_header(
        slide,
        "Unit Economics & Prompt Release Comparison",
        "LLM spend efficiency and performance comparison across bot releases / prompt versions",
        slide_num=7,
    )

    # Top 4 economics cards
    cpql = f"${report.cost_per_qualified_lead_usd:.2f}" if report.cost_per_qualified_lead_usd else "N/A"
    cppo = f"${report.cost_per_positive_outcome_usd:.2f}" if report.cost_per_positive_outcome_usd else "N/A"
    econ_cards = [
        ("Total LLM Spend", f"${report.total_cost_usd:.2f}", f"{report.total_tokens:,} total tokens", NAVY),
        ("Avg Cost / Call", f"${report.avg_cost_per_call_usd:.4f}", f"Across {report.total_calls:,} calls", BLUE),
        ("Cost / Positive Outcome", cppo, "Qualified + Callback", TEAL),
        ("Cost / Qualified Lead", cpql, f"{report.qualified_count:,} qualified leads", INDIGO),
    ]
    cw = 2.88
    gap = 0.20
    for i, (lbl, val, sub, acc) in enumerate(econ_cards):
        _add_kpi_card(slide, 0.6 + i * (cw + gap), 1.42, cw, 1.42, lbl, val, sub, acc)

    # Release comparison table
    _add_card(slide, left=0.6, top=3.08, width=12.133, height=3.80, accent=BLUE)
    rt = slide.shapes.add_textbox(Inches(0.85), Inches(3.26), Inches(11.5), Inches(0.35))
    rp = rt.text_frame.paragraphs[0]
    rp.text = "Performance by Bot Release / Version"
    rp.font.name = FONT_FAMILY
    rp.font.size = Pt(15)
    rp.font.bold = True
    rp.font.color.rgb = NAVY

    rels = report.release_metrics[:6]
    if rels:
        tbl = slide.shapes.add_table(len(rels) + 1, 7, Inches(0.85), Inches(3.72), Inches(11.63), Inches(2.90)).table
        widths = [2.63, 1.25, 1.75, 1.55, 1.55, 1.45, 1.45]
        for idx, w in enumerate(widths):
            tbl.columns[idx].width = Inches(w)

        headers = ["Release / Version", "Calls", "Positive Rate", "Avg Duration", "P95 Latency", "Error Rate", "Avg Cost"]
        for c_idx, h in enumerate(headers):
            _style_table_cell(
                tbl.cell(0, c_idx),
                h,
                bold=True,
                color=WHITE,
                fill=NAVY,
                align=PP_ALIGN.LEFT if c_idx == 0 else PP_ALIGN.RIGHT,
            )

        for r_idx, rm in enumerate(rels, start=1):
            bg = CANVAS if r_idx % 2 == 1 else WHITE
            lat_s = f"{rm.p95_latency_ms:.0f} ms" if rm.p95_latency_ms is not None else "N/A"
            vals = [
                rm.release,
                f"{rm.total_calls:,}",
                f"{rm.positive_rate_pct:.1f}%",
                f"{rm.avg_duration_sec:.0f}s",
                lat_s,
                f"{rm.error_rate_pct:.1f}%",
                f"${rm.avg_cost_usd:.4f}",
            ]
            for c_idx, v in enumerate(vals):
                _style_table_cell(
                    tbl.cell(r_idx, c_idx),
                    v,
                    bold=(c_idx in {0, 2}),
                    fill=bg,
                    align=PP_ALIGN.LEFT if c_idx == 0 else PP_ALIGN.RIGHT,
                )


def _build_action_plan_slide(prs: Presentation, layout, report: InsightsReport) -> None:
    slide = prs.slides.add_slide(layout)
    _add_slide_header(
        slide,
        "Priority Action Plan & Recommended Next Steps",
        "Data-driven initiatives to lift Wi-Fi lead qualification rate and voice experience",
        slide_num=8,
    )

    recs = report.recommendations[:5]
    if not recs:
        return

    tbl = slide.shapes.add_table(len(recs) + 1, 4, Inches(0.6), Inches(1.50), Inches(12.133), Inches(5.15)).table
    tbl.columns[0].width = Inches(1.55)
    tbl.columns[1].width = Inches(2.45)
    tbl.columns[2].width = Inches(5.78)
    tbl.columns[3].width = Inches(2.35)

    for idx, h in enumerate(["Priority", "Focus Area", "Recommended Action", "Expected Impact"]):
        _style_table_cell(tbl.cell(0, idx), h, font_size=11.5, bold=True, color=WHITE, fill=NAVY)

    for r_idx, rec in enumerate(recs, start=1):
        bg = WHITE if r_idx % 2 == 1 else CANVAS
        prio = rec.get("priority", "P1")
        prio_color = RED if "P0" in prio else (AMBER if "P1" in prio else TEAL)
        _style_table_cell(tbl.cell(r_idx, 0), prio, font_size=11, bold=True, color=prio_color, fill=bg)
        _style_table_cell(tbl.cell(r_idx, 1), rec.get("area", ""), font_size=11, bold=True, color=NAVY, fill=bg)
        _style_table_cell(tbl.cell(r_idx, 2), rec.get("action", ""), font_size=10.5, color=SLATE_DARK, fill=bg)
        _style_table_cell(tbl.cell(r_idx, 3), rec.get("impact", ""), font_size=10.5, bold=True, color=TEAL, fill=bg)
