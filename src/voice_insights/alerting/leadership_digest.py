"""Leadership-focused hourly Telegram digest builder with zero technical jargon.

All funnel, circle, and model metrics are DAY-TO-DATE (start of calling window through
the report hour end) compared against YESTERDAY'S EXACT SAME TIME WINDOW.
"""

from __future__ import annotations

import html
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

# ==============================================================================
# Configurable Leadership Digest Constants & Status Thresholds
# ==============================================================================
LOW_VOLUME_THRESHOLD: int = 20          # Minimum customers-who-spoke for reliable circle/model %
LATENCY_TARGET: float = 1.5             # Target median (P50) voice reply delay in seconds
AUDIO_ALERT_PCT: float = 1.0            # Audio issue % threshold for "⚠️ Investigating."
MODEL_BETTER_GAP_PP: float = 2.0        # Min pp gap between GPT-4.1 and Gemini to flag winner

# Status Logic Thresholds (Step 6)
P0_ZERO_BOOKING_HOURS: int = 2          # P0 if 0 bookings after first N hours of calling
P0_LINK_FAIL_PCT: float = 25.0          # P0 if booking-link failure >= 25% of agreed
P0_CONV_DROP_PP: float = 5.0            # P0 if conv_spoke drop >= 5.0pp vs yesterday
WATCH_CONV_DROP_PP: float = 2.0         # WATCH if conv_spoke drop >= 2.0pp vs yesterday
CONV_TREND_THRESHOLD_PP: float = 1.0    # "up" if >= +1.0pp, "down" if <= -1.0pp, else "steady"
CIRCLE_INSIGHT_MIN_DELTA_PP: float = 2.0

ACTIVE_START_HOUR_IST: int = 9
FIRST_DIGEST_HOUR_IST: int = 10
MAX_TELEGRAM_CHARS: int = 4096

CIRCLE_DISPLAY_NAMES: dict[str, str] = {
    "BHJ": "BHJ",
    "DEL": "Del",
    "HAR": "Har",
    "HP": "HP",
    "JK": "JK",
    "MPCG": "MP",
    "PB": "PB",
    "RAJ": "RJ",
    "UPE": "UPE",
    "UPW": "UPW",
}


@dataclass
class CircleRow:
    code: str
    calls: int
    spoke: int
    bookings: int
    paid: int | None = None
    y_spoke: int | None = None
    y_bookings: int | None = None
    # Optional explicit overrides (e.g. for sample dry-runs where only conv%/deltaPP are provided)
    conv_override: float | None = None
    delta_pp_override: float | None = None


@dataclass
class ModelStats:
    name: str  # "GPT-4.1" or "Gemini"
    calls: int
    spoke: int
    bookings: int
    # Median (P50) LLM reply latency in seconds (same median/P50 latency statistic used everywhere)
    reply_sec: float | None = None
    conv_override: float | None = None
    paid: int | None = None


@dataclass
class LeadershipDigestData:
    report_date: str              # YYYY-MM-DD (IST)
    window_end_hour: int          # e.g. 10 means "till 10:00 IST" (after 09:00–10:00 hour)
    answered: int
    spoke: int
    silent: int
    voicemail: int
    agreed: int
    bookings: int
    drop10s_count: int            # Calls hung up within 10s (base = calls answered)
    bot_accurate_count: int       # Accurate human-spoken calls (base = customers who spoke)
    hallucinations: int
    false_link_claims: int
    cbo_link_fail_counter: int | None = None  # Existing tool failure counter for reconciliation warning
    # Yesterday same-window counts (None when unavailable -> renders "n/a vs Y")
    y_answered: int | None = None
    y_spoke: int | None = None
    y_silent: int | None = None
    y_voicemail: int | None = None
    y_agreed: int | None = None
    y_bookings: int | None = None
    y_drop10s_count: int | None = None
    # Optional TaskManager payment counts (day-to-date & yesterday same window)
    paid: int | None = None
    y_paid: int | None = None
    # Optional explicit overrides for percentage inputs (used when raw counts aren't provided)
    y_conv_spoke_override: float | None = None
    drop10s_pct_override: float | None = None
    bot_accuracy_override: float | None = None
    # Circles & Models
    circles: list[CircleRow] = field(default_factory=list)
    gpt: ModelStats = field(default_factory=lambda: ModelStats("GPT-4.1", 0, 0, 0, None))
    gemini: ModelStats = field(default_factory=lambda: ModelStats("Gemini", 0, 0, 0, None))
    # Median (P50) voice reply delay for the last completed hour in seconds (same P50 statistic used everywhere)
    last_hr_latency_sec: float | None = None
    speech_drops: int = 0
    timeouts: int = 0
    hours_elapsed: int | None = None
    window_end_minute: int = 0    # Non-zero for mid-hour manual runs (e.g. 10:54 IST)
    next_update_hour: int | None = None
    next_update_minute: int = 5
    next_update_is_next_day: bool | None = None


def safe_pct(num: float, den: float) -> float:
    """Compute (num / den) * 100 guarded against zero/NaN/Infinity."""
    if not den or den <= 0 or math.isnan(num) or math.isnan(den):
        return 0.0
    val = (num / den) * 100.0
    return 0.0 if (math.isnan(val) or math.isinf(val)) else val


def format_count_delta(cur: int, prev: int | None, vs_label: str = "") -> str:
    suffix = f" {vs_label}" if vs_label else ""
    if prev is None:
        return f"(n/a{suffix})"
    return f"({cur - prev:+d}{suffix})"


def format_pct_change(cur: int, prev: int | None, vs_label: str = "vs yesterday") -> str:
    """Format count change as a percentage (e.g. (+161% vs yesterday)), guarded against divide-by-zero."""
    suffix = f" {vs_label}" if vs_label else ""
    if prev is None:
        return f"(n/a{suffix})"
    if prev == 0:
        return f"(0%{suffix})" if cur == 0 else f"(+100%{suffix})"
    pct = round(((cur - prev) / prev) * 100.0)
    return f"({pct:+d}%{suffix})"


def format_bookings_vs_y(cur: int, prev: int | None) -> str:
    """Format bookings vs yesterday with delta, %, and yesterday count (e.g. (+49, +98% vs Y:50))."""
    if prev is None:
        return "(n/a vs yesterday)"
    delta = cur - prev
    if prev == 0:
        pct_s = "0%" if cur == 0 else "+100%"
    else:
        pct_s = f"{round(((cur - prev) / prev) * 100.0):+d}%"
    return f"({delta:+d}, {pct_s} vs Y:{prev})"


def format_pp_delta(delta_pp: float | None, vs_label: str = "", unit: str = "pp", decimals: int = 1) -> str:
    suffix = f" {vs_label}" if vs_label else ""
    if delta_pp is None or math.isnan(delta_pp) or math.isinf(delta_pp):
        return f"(n/a{suffix})"
    return f"({delta_pp:+.{decimals}f}{unit}{suffix})"


def format_arrow_delta(delta_pp: float | None) -> str:
    """Format circle/TOTAL vs Y cell: ▲ for positive, ▼ for negative, '–' for zero or missing."""
    if delta_pp is None or math.isnan(delta_pp) or math.isinf(delta_pp):
        return "–"
    rounded = round(delta_pp, 1)
    if rounded > 0:
        return f"▲{abs(rounded):.1f}"
    if rounded < 0:
        return f"▼{abs(rounded):.1f}"
    return "–"


def conv_trend_word(delta_pp: float | None) -> str:
    if delta_pp is None or math.isnan(delta_pp):
        return "steady"
    if delta_pp >= CONV_TREND_THRESHOLD_PP:
        return "up"
    if delta_pp <= -CONV_TREND_THRESHOLD_PP:
        return "down"
    return "steady"


def compute_status(
    bookings: int,
    agreed: int,
    link_fail_count: int,
    conv_spoke_delta_pp: float | None,
    last_hr_latency_sec: float | None,
    hours_elapsed: int,
) -> tuple[str, str, str]:
    """Return (status_emoji, status_label, status_reason) per Step 6 status rules."""
    link_fail_pct = safe_pct(link_fail_count, agreed) if agreed > 0 else 0.0

    # 🔴 P0 checks
    if bookings == 0 and hours_elapsed >= P0_ZERO_BOOKING_HOURS:
        return ("🔴", "P0", f"Zero bookings after {hours_elapsed} hours of calling")
    if agreed > 0 and link_fail_pct >= P0_LINK_FAIL_PCT:
        return (
            "🔴",
            "P0",
            f"Booking-link failures high ({link_fail_count} of {agreed} agreed customers lost)",
        )
    if conv_spoke_delta_pp is not None and conv_spoke_delta_pp <= -P0_CONV_DROP_PP:
        return (
            "🔴",
            "P0",
            f"Conversion dropped {abs(conv_spoke_delta_pp):.1f}pp vs yesterday",
        )

    # 🟠 WATCH checks
    watch_parts: list[str] = []
    if link_fail_count > 0:
        noun = "booking-link failure" if link_fail_count == 1 else "booking-link failures"
        watch_parts.append(f"{link_fail_count} lost to {noun}")
    if conv_spoke_delta_pp is not None and conv_spoke_delta_pp <= -WATCH_CONV_DROP_PP:
        watch_parts.append(f"conversion down {abs(conv_spoke_delta_pp):.1f}pp vs yesterday")
    if last_hr_latency_sec is not None and last_hr_latency_sec > LATENCY_TARGET:
        if not watch_parts:
            watch_parts.append(f"reply delay elevated at {last_hr_latency_sec:.1f}s")

    if watch_parts:
        prefix = "Bookings flowing; " if bookings > 0 else ""
        return ("🟠", "WATCH", prefix + "; ".join(watch_parts))

    # 🟢 HEALTHY
    return ("🟢", "HEALTHY", "Bookings flowing smoothly; all metrics on track")


def _circle_metrics(c: CircleRow) -> dict[str, Any]:
    display = CIRCLE_DISPLAY_NAMES.get(c.code, c.code)
    low_vol = c.spoke < LOW_VOLUME_THRESHOLD
    conv = c.conv_override if c.conv_override is not None else safe_pct(c.bookings, c.spoke)
    if c.delta_pp_override is not None:
        delta_pp: float | None = c.delta_pp_override
    elif c.y_spoke is not None and c.y_spoke > 0 and c.y_bookings is not None:
        delta_pp = conv - safe_pct(c.y_bookings, c.y_spoke)
    else:
        delta_pp = None
    return {
        "code": c.code,
        "display": display,
        "label": f"{display}*" if low_vol else display,
        "low_vol": low_vol,
        "calls": c.calls,
        "spoke": c.spoke,
        "bookings": c.bookings,
        "paid": c.paid,
        "conv": conv,
        "delta_pp": delta_pp,
    }


def sort_circles(circles: list[CircleRow]) -> list[dict[str, Any]]:
    """Sort non-low-volume circles first by bookings desc, then calls desc; low-volume after, same order."""
    enriched = [_circle_metrics(c) for c in circles]
    return sorted(
        enriched,
        key=lambda x: (1 if x["low_vol"] else 0, -x["bookings"], -x["calls"], x["display"]),
    )


def build_circle_insights(sorted_circles: list[dict[str, Any]], total_bookings: int) -> list[str]:
    """Build up to 3 plain-English insight bullets (Step 4.7)."""
    insights: list[str] = []
    if not sorted_circles:
        return insights

    # 1. Top circle by bookings and its share of total bookings + conv trend if |delta| >= 2pp
    top_by_bk = max(sorted_circles, key=lambda x: (x["bookings"], x["calls"]))
    covered_top_code: str | None = None
    if top_by_bk["bookings"] > 0 and total_bookings > 0:
        covered_top_code = top_by_bk["code"]
        share = safe_pct(top_by_bk["bookings"], total_bookings)
        line = f"👉 {top_by_bk['display']} leads with {top_by_bk['bookings']} of {total_bookings} bookings ({share:.0f}%)"
        d = top_by_bk["delta_pp"]
        if d is not None and abs(d) >= CIRCLE_INSIGHT_MIN_DELTA_PP:
            if d < 0:
                line += f", but conversion is down {abs(d):.1f}pp vs Y — watch."
            else:
                line += f" and conversion is up {d:.1f}pp vs Y."
        else:
            line += "."
        insights.append(line)

    # 2. Biggest conversion decline among NON-low-volume circles (if not already covered)
    declining_active = [
        x
        for x in sorted_circles
        if not x["low_vol"]
        and x["code"] != covered_top_code
        and x["delta_pp"] is not None
        and x["delta_pp"] < 0
    ]
    if declining_active:
        worst = min(declining_active, key=lambda x: x["delta_pp"])
        insights.append(
            f"👉 {worst['display']} had the biggest drop among high-volume circles ({worst['delta_pp']:+.1f}pp vs Y, {worst['conv']:.1f}% conv)."
        )

    # 3. Circles with zero bookings so far (comma-separated)
    zero_bk = [x["display"] for x in sorted_circles if x["bookings"] == 0]
    if zero_bk:
        insights.append(f"👉 Zero bookings so far: {', '.join(zero_bk)}.")

    return insights[:3]


def render_leadership_digest(data: LeadershipDigestData) -> str:
    """Render the exact leadership Telegram HTML message wrapped in <pre>...</pre>."""
    dt_obj = datetime.strptime(data.report_date, "%Y-%m-%d")
    y_dt_obj = dt_obj - timedelta(days=1)
    report_date_str = dt_obj.strftime("%d-%b-%Y")
    yesterday_date_str = y_dt_obj.strftime("%d-%b")
    window_end_str = f"{data.window_end_hour % 24:02d}:{data.window_end_minute:02d}"
    if data.next_update_hour is not None:
        next_hr = data.next_update_hour
    elif data.window_end_hour >= 21:
        next_hr = FIRST_DIGEST_HOUR_IST
    else:
        next_hr = (data.window_end_hour + 1) % 24

    next_update_is_next_day = (
        data.next_update_is_next_day
        if data.next_update_is_next_day is not None
        else (data.window_end_hour >= 21 or next_hr < data.window_end_hour)
    )
    if next_update_is_next_day:
        next_date_str = (dt_obj + timedelta(days=1)).strftime("%d-%b-%Y")
        next_update_str = f"{next_date_str} {next_hr:02d}:{data.next_update_minute:02d}"
    else:
        next_update_str = f"{next_hr:02d}:{data.next_update_minute:02d}"

    hours_elapsed = (
        data.hours_elapsed
        if data.hours_elapsed is not None
        else max(1, data.window_end_hour - ACTIVE_START_HOUR_IST)
    )

    # Core conversion metrics — computed ONCE and reused in SUMMARY, Funnel, and TOTAL row (Step 3.7)
    conv_spoke = safe_pct(data.bookings, data.spoke)
    conv_all = safe_pct(data.bookings, data.answered)
    spoke_pct = safe_pct(data.spoke, data.answered)

    # Yesterday conversion rates
    if data.y_conv_spoke_override is not None:
        y_conv_spoke: float | None = data.y_conv_spoke_override
    elif data.y_spoke is not None and data.y_spoke > 0 and data.y_bookings is not None:
        y_conv_spoke = safe_pct(data.y_bookings, data.y_spoke)
    else:
        y_conv_spoke = None

    if data.y_answered is not None and data.y_answered > 0 and data.y_bookings is not None:
        y_conv_all: float | None = safe_pct(data.y_bookings, data.y_answered)
    else:
        y_conv_all = None

    # Use rounded-to-1-decimal difference only if raw would disagree with displayed rounded values;
    # here exact difference rounded to 1dp is stored once and shared across all 3 places.
    conv_spoke_delta_pp: float | None = (
        round(conv_spoke - y_conv_spoke, 1) if y_conv_spoke is not None else None
    )
    conv_all_delta_pp: float | None = (
        round(conv_all - y_conv_all, 1) if y_conv_all is not None else None
    )
    trend_word = conv_trend_word(conv_spoke_delta_pp)

    # Booking-link failures = agreed - bookings created (Step 3.4); reconcile against tool failure counter
    link_fail_count = max(0, data.agreed - data.bookings)
    if data.cbo_link_fail_counter is not None and data.cbo_link_fail_counter != link_fail_count:
        logger.warning(
            "Booking-link failure discrepancy: agreed-bookings=%d vs cbo_link_fail_counter=%d (date=%s, end_hr=%d)",
            link_fail_count,
            data.cbo_link_fail_counter,
            data.report_date,
            data.window_end_hour,
        )
    link_fail_pct = safe_pct(link_fail_count, data.agreed)

    # Hung up within 10 sec uses CALLS ANSWERED as the denominator/base (Step 3.5)
    drop10s_pct = (
        data.drop10s_pct_override
        if data.drop10s_pct_override is not None
        else safe_pct(data.drop10s_count, data.answered)
    )
    if data.y_drop10s_count is not None and data.y_answered is not None and data.y_answered > 0:
        y_drop10s_pct = safe_pct(data.y_drop10s_count, data.y_answered)
        drop10s_delta_pp: float | None = round(drop10s_pct - y_drop10s_pct, 1)
    else:
        drop10s_delta_pp = None

    bot_accuracy = (
        data.bot_accuracy_override
        if data.bot_accuracy_override is not None
        else safe_pct(data.bot_accurate_count, data.spoke)
    )

    # Status evaluation (Step 6)
    status_emoji, status_label, status_reason = compute_status(
        bookings=data.bookings,
        agreed=data.agreed,
        link_fail_count=link_fail_count,
        conv_spoke_delta_pp=conv_spoke_delta_pp,
        last_hr_latency_sec=data.last_hr_latency_sec,
        hours_elapsed=hours_elapsed,
    )

    # Circle reconciliation & sorting (Step 3.6 & Step 4)
    circle_calls_sum = sum(c.calls for c in data.circles)
    circle_bk_sum = sum(c.bookings for c in data.circles)
    if data.circles and (circle_calls_sum != data.answered or circle_bk_sum != data.bookings):
        logger.warning(
            "Circle sum differs from funnel TOTAL: circles_calls=%d vs funnel_answered=%d; "
            "circles_bookings=%d vs funnel_bookings=%d (using funnel as single source of truth)",
            circle_calls_sum,
            data.answered,
            circle_bk_sum,
            data.bookings,
        )

    sorted_circs = sort_circles(data.circles)
    has_paid = data.paid is not None
    # Fixed <=35-char width so every Circle row stays on 1 line on iPhone Telegram (<pre> viewport ~36 chars)
    if has_paid:
        def _fit4(label: str) -> str:
            if len(label) <= 4:
                return label
            return (label[:-1][:3] + "*") if label.endswith("*") else label[:4]

        def _fmt_pd_pct(paid_n: int, calls_n: int) -> str:
            pct = safe_pct(paid_n, calls_n)
            return f"{pct:>4.1f}" if pct >= 10.0 else f"{pct:>4.2f}"

        circle_view_title = [
            "🗺️ CIRCLE VIEW",
            "(C%=Bk÷Spoke, Pd%=Pd÷Call)",
        ]
        circle_header = f"{'Cir.':<4s} {'Call':>4s} {'Bk':>3s} {'Pd':>2s} {'Pd%':>4s} {'C%':>4s} {'vs Y':>6s}"
        circle_rows_lines = [
            f"{_fit4(c['label']):<4s} {c['calls']:>4d} {c['bookings']:>3d} {int(c['paid'] or 0):>2d} {_fmt_pd_pct(int(c['paid'] or 0), c['calls'])} {c['conv']:>4.1f} {format_arrow_delta(c['delta_pp']):>6s}"
            for c in sorted_circs
        ]
        circle_total_line = f"{'TOT.':<4s} {data.answered:>4d} {data.bookings:>3d} {int(data.paid or 0):>2d} {_fmt_pd_pct(int(data.paid or 0), data.answered)} {conv_spoke:>4.1f} {format_arrow_delta(conv_spoke_delta_pp):>6s}"
    else:
        circle_view_title = ["🗺️ CIRCLE VIEW (Conv% = Bk÷Spoke)"]
        circle_header = f"{'Cir.':<6s} {'Call':>4s} {'Bk':>3s} {'Conv%':>5s} {'vs Y':>6s}"
        circle_rows_lines = [
            f"{c['label']:<6s} {c['calls']:>4d} {c['bookings']:>3d} {c['conv']:>5.1f} {format_arrow_delta(c['delta_pp']):>6s}"
            for c in sorted_circs
        ]
        circle_total_line = f"{'TOT.':<6s} {data.answered:>4d} {data.bookings:>3d} {conv_spoke:>5.1f} {format_arrow_delta(conv_spoke_delta_pp):>6s}"
    circle_insight_lines = build_circle_insights(sorted_circs, data.bookings)

    # Model section (Step 5) — median (P50) latency statistic used consistently everywhere
    gpt_conv = data.gpt.conv_override if data.gpt.conv_override is not None else safe_pct(data.gpt.bookings, data.gpt.spoke)
    gem_conv = data.gemini.conv_override if data.gemini.conv_override is not None else safe_pct(data.gemini.bookings, data.gemini.spoke)

    better_model_flag = ""
    if (
        data.gpt.spoke >= LOW_VOLUME_THRESHOLD
        and data.gemini.spoke >= LOW_VOLUME_THRESHOLD
        and abs(gpt_conv - gem_conv) >= MODEL_BETTER_GAP_PP
    ):
        winner = "Gemini" if gem_conv > gpt_conv else "GPT-4.1"
        better_model_flag = f"✅ {winner} better"

    lat_gpt_str = f"{data.gpt.reply_sec:.1f}s" if data.gpt.reply_sec is not None else "n/a"
    lat_gem_str = f"{data.gemini.reply_sec:.1f}s" if data.gemini.reply_sec is not None else "n/a"

    if data.last_hr_latency_sec is not None:
        delay_lines = [f"Last-hr delay: {data.last_hr_latency_sec:.1f}s (<{LATENCY_TARGET:.1f}s goal)"]
        if data.last_hr_latency_sec > LATENCY_TARGET:
            delay_lines.append("  → customers hear pauses")
    else:
        delay_lines = [f"Last-hr delay: n/a (<{LATENCY_TARGET:.1f}s goal)"]

    # Audio section (Step 5.5)
    audio_issue_calls = data.speech_drops + data.timeouts
    audio_pct = safe_pct(audio_issue_calls, data.answered)
    if audio_issue_calls == 0:
        audio_pct_label = "0%"
    elif audio_pct < 1.0:
        audio_pct_label = "<1%"
    else:
        audio_pct_label = f"{round(audio_pct)}%"
    audio_action = "No action needed." if audio_pct < AUDIO_ALERT_PCT else "⚠️ Investigating."

    link_fail_icon = "🔴" if (data.agreed > 0 and link_fail_pct >= P0_LINK_FAIL_PCT) else ("🟠" if link_fail_count > 0 else "🟢")
    bookings_y_summary = format_bookings_vs_y(data.bookings, data.y_bookings)
    conv_delta_pct = format_pp_delta(conv_spoke_delta_pp, unit="%")

    paid_in_one_line: list[str] = []
    paid_funnel_line: list[str] = []
    paid_rate_line: list[str] = []
    if has_paid:
        paid_val = int(data.paid or 0)
        paid_of_bk_pct = safe_pct(paid_val, data.bookings)
        y_paid_of_bk_pct = (
            safe_pct(data.y_paid, data.y_bookings)
            if (data.y_paid is not None and data.y_bookings is not None and data.y_bookings > 0)
            else None
        )
        paid_of_bk_delta_pp = (paid_of_bk_pct - y_paid_of_bk_pct) if y_paid_of_bk_pct is not None else None

        paid_of_ans_pct = safe_pct(paid_val, data.answered)
        y_paid_of_ans_pct = (
            safe_pct(data.y_paid, data.y_answered)
            if (data.y_paid is not None and data.y_answered is not None and data.y_answered > 0)
            else None
        )
        paid_of_ans_delta_pp = (
            round(paid_of_ans_pct - y_paid_of_ans_pct, 2)
            if y_paid_of_ans_pct is not None
            else None
        )

        paid_in_one_line = [
            f"{paid_val} paid {format_count_delta(paid_val, data.y_paid, 'vs Y')}",
            f"   {paid_of_bk_pct:.1f}% of bk | {paid_of_ans_pct:.2f}% of ans",
        ]
        paid_funnel_line = [
            f"Paid ........ {paid_val:>4d} {format_count_delta(paid_val, data.y_paid)}"
        ]
        paid_rate_line = [
            f"Paid/Booked:   {paid_of_bk_pct:>4.1f}% {format_pp_delta(paid_of_bk_delta_pp)}",
            f"Paid/Answered: {paid_of_ans_pct:>4.2f}% {format_pp_delta(paid_of_ans_delta_pp, decimals=2)}",
        ]

    model_lines = [
        f"{'':<14s}{'GPT-4.1':>8s}  {'Gemini':>7s}",
        f"{'Calls':<14s}{data.gpt.calls:>8d}  {data.gemini.calls:>7d}",
        f"{'Bookings':<14s}{data.gpt.bookings:>8d}  {data.gemini.bookings:>7d}",
        f"{'Conversion':<14s}{gpt_conv:>7.1f}%  {gem_conv:>6.1f}%",
        f"{'Avg reply':<14s}{lat_gpt_str:>8s}  {lat_gem_str:>7s}",
    ]
    if better_model_flag:
        model_lines.append(f"Winner: {better_model_flag}")

    body_lines: list[str] = [
        "📊 Wi-Fi Voice Bot — Hourly Update",
        f"🕙 {report_date_str} | Till {window_end_str} IST",
        f"   (Day-to-date vs {yesterday_date_str} same time)",
        f"Status: {status_emoji} {status_label}",
        f"  {status_reason}",
        "",
        "🧭 SUMMARY",
        f"{data.bookings} bookings {bookings_y_summary}",
        *paid_in_one_line,
        f"Conversion {trend_word}: {conv_spoke:.1f}% {conv_delta_pct}",
        f"{link_fail_icon} Link failed: {link_fail_count} of {data.agreed} ({link_fail_pct:.0f}%)",
        f"   Impact: {link_fail_count} bookings lost today",
        f"🟢 Bot accuracy: {bot_accuracy:.1f}%",
        f"   Wrong info: {data.hallucinations} | Fake link: {data.false_link_claims}",
        "",
        "━━━━━━━━━━━━━━━━━━━━",
        "📞 CALL FUNNEL (vs Y same time)",
        f"Answered .... {data.answered:>4d} {format_count_delta(data.answered, data.y_answered)}",
        f" ├ Spoke .... {data.spoke:>4d} ({spoke_pct:.0f}%) {format_count_delta(data.spoke, data.y_spoke)}",
        f" ├ Silent ... {data.silent:>4d} {format_count_delta(data.silent, data.y_silent)}",
        f" └ Voicemail  {data.voicemail:>4d} {format_count_delta(data.voicemail, data.y_voicemail)}",
        f"Agreed ...... {data.agreed:>4d} {format_count_delta(data.agreed, data.y_agreed)}",
        f"Bookings .... {data.bookings:>4d} {format_count_delta(data.bookings, data.y_bookings)}",
        *paid_funnel_line,
        "",
        f"Conv (spoke):  {conv_spoke:>4.1f}% {format_pp_delta(conv_spoke_delta_pp)}",
        f"Conv (all):    {conv_all:>4.1f}% {format_pp_delta(conv_all_delta_pp)}",
        *paid_rate_line,
        f"Drop <10 sec:  {drop10s_pct:>4.1f}% {format_pp_delta(drop10s_delta_pp)}",
        "",
        "━━━━━━━━━━━━━━━━━━━━",
        *circle_view_title,
        circle_header,
        *circle_rows_lines,
        circle_total_line,
        f"* Low vol (<{LOW_VOLUME_THRESHOLD} spoke)",
        *circle_insight_lines,
        "",
        "━━━━━━━━━━━━━━━━━━━━",
        "🤖 AI MODEL COMPARISON",
        *model_lines,
        *delay_lines,
        f"🎧 Audio issues: {audio_issue_calls} of {data.answered} ({audio_pct_label})",
        f"   {data.speech_drops} audio cut-off, {data.timeouts} long {'pause' if data.timeouts == 1 else 'pauses'}",
        f"   {audio_action}",
        "",
        f"Next update: {next_update_str} IST",
    ]

    plain_body = "\n".join(body_lines)
    # HTML-escape &, <, > across the entire dynamic text inside <pre>...</pre> (Step 2)
    wrapped = f"<pre>{html.escape(plain_body, quote=False)}</pre>"
    if len(wrapped) > MAX_TELEGRAM_CHARS:
        logger.warning("Rendered leadership digest exceeds %d chars (%d chars)", MAX_TELEGRAM_CHARS, len(wrapped))
    return wrapped
