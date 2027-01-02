"""Executive Scorecard Telegram renderer for senior leadership updates."""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .leadership_digest import (
    ACTIVE_START_HOUR_IST,
    CIRCLE_DISPLAY_NAMES,
    LOW_VOLUME_THRESHOLD,
    MAX_TELEGRAM_CHARS,
    CircleRow,
    safe_pct,
)

logger = logging.getLogger(__name__)

SCORECARD_LINE_WIDTH: int = 27
SCORECARD_SEP: str = "-" * 33


@dataclass
class ExecutiveScorecardData:
    report_date: str              # YYYY-MM-DD (IST)
    window_end_hour: int          # e.g. 12 means "Till 12:00 IST"
    answered: int
    spoke: int
    engaged: int
    agreed: int
    cbo_triggered: int
    bookings: int
    hard_halluc: int
    halluc_links: int
    stt_errors: int
    llm_timeouts: int
    paid: int | None = None
    circles: list[CircleRow] = field(default_factory=list)
    # Rolling 3-day stability aggregates
    three_day_start_date: str = ""
    three_day_end_date: str = ""
    three_day_calls: int = 0
    three_day_conversations: int = 0
    three_day_bookings: int = 0
    three_day_stt_errors: int = 0
    three_day_llm_timeouts: int = 0
    three_day_hard_halluc: int = 0
    window_end_minute: int = 0
    hours_elapsed: int | None = None


def _dot_line(label: str, value: str, width: int = SCORECARD_LINE_WIDTH) -> str:
    """Format `Label ..... value` right-aligned to `width` characters."""
    dots_count = max(1, width - len(label) - len(value) - 2)
    return f"{label} {'.' * dots_count} {value}"


def _compute_scorecard_status(
    answered: int,
    spoke: int,
    cbo_triggered: int,
    bookings: int,
    voice_stability: float,
    factual_accuracy: float,
    booking_success: float,
    hours_elapsed: int,
) -> tuple[str, str]:
    """Return (emoji, status_label) for the Executive Scorecard banner."""
    if bookings == 0 and hours_elapsed >= 2:
        return ("🔴", "Action Needed")
    if (
        (cbo_triggered >= 5 and booking_success < 75.0)
        or (answered >= 20 and voice_stability < 95.0)
        or (spoke >= 20 and factual_accuracy < 95.0)
    ):
        return ("🔴", "Action Needed")
    if (
        (cbo_triggered >= 5 and booking_success < 90.0)
        or (answered >= 20 and voice_stability < 99.0)
        or (spoke >= 20 and factual_accuracy < 98.5)
    ):
        return ("🟠", "Watch")
    return ("🟢", "Stable & Healthy")


def _select_top_circles(circles: list[CircleRow], limit: int = 5) -> list[dict[str, Any]]:
    """Select top performing circles sorted by conversion % desc (tie-broken by bookings desc)."""
    enriched: list[dict[str, Any]] = []
    for c in circles:
        display = CIRCLE_DISPLAY_NAMES.get(c.code, c.code)
        conv = c.conv_override if c.conv_override is not None else safe_pct(c.bookings, c.spoke)
        if c.delta_pp_override is not None:
            delta_pp: float | None = c.delta_pp_override
        elif c.y_spoke is not None and c.y_spoke > 0 and c.y_bookings is not None:
            delta_pp = conv - safe_pct(c.y_bookings, c.y_spoke)
        else:
            delta_pp = None
        enriched.append(
            {
                "code": c.code,
                "display": display,
                "calls": c.calls,
                "spoke": c.spoke,
                "bookings": c.bookings,
                "low_vol": c.spoke < LOW_VOLUME_THRESHOLD,
                "conv": conv,
                "conv_1dp": round(conv, 1),
                "delta_pp": delta_pp,
            }
        )

    # Prefer active non-low-volume circles with bookings; fall back if fewer than `limit`
    ranked = sorted(
        enriched,
        key=lambda x: (
            0 if (not x["low_vol"] and x["bookings"] > 0) else (1 if x["bookings"] > 0 else 2),
            -x["conv_1dp"],
            -x["bookings"],
            -x["calls"],
            x["display"],
        ),
    )
    top = ranked[:limit]
    max_bk = max((x["bookings"] for x in enriched), default=0)

    for idx, row in enumerate(top):
        d = row["delta_pp"]
        if row["bookings"] > 0 and row["bookings"] == max_bk and (d is None or d <= 0):
            note = "#1 Vol."
        elif d is not None and d >= 1.0:
            note = f"+{d:.1f}pp"
        elif idx == 0 and row["bookings"] > 0 and (d is None or d <= -5.0):
            note = "#1 Conv."
        elif d is not None and d <= -5.0:
            note = f"{d:.1f}pp"
        else:
            note = "Steady"
        row["note"] = note
    return top


def _format_three_day_range(start_date: str, end_date: str) -> str:
    if not start_date or not end_date:
        return ""
    s_dt = datetime.strptime(start_date, "%Y-%m-%d")
    e_dt = datetime.strptime(end_date, "%Y-%m-%d")
    if s_dt.month == e_dt.month and s_dt.year == e_dt.year:
        return f"{s_dt.day:02d}–{e_dt.day:02d} {e_dt.strftime('%b')}"
    return f"{s_dt.strftime('%d %b')}–{e_dt.strftime('%d %b')}"


def render_executive_scorecard(data: ExecutiveScorecardData) -> str:
    """Render the Executive Scorecard Telegram HTML message wrapped in <pre>...</pre>."""
    dt_obj = datetime.strptime(data.report_date, "%Y-%m-%d")
    report_date_str = dt_obj.strftime("%d-%b-%Y")
    window_end_str = f"{data.window_end_hour % 24:02d}:{data.window_end_minute:02d}"
    hours_elapsed = (
        data.hours_elapsed
        if data.hours_elapsed is not None
        else max(1, data.window_end_hour - ACTIVE_START_HOUR_IST)
    )

    audio_issues = data.stt_errors + data.llm_timeouts
    voice_stability = safe_pct(max(0, data.answered - audio_issues), data.answered)
    factual_accuracy = safe_pct(max(0, data.spoke - data.hard_halluc), data.spoke)
    link_accuracy = safe_pct(max(0, data.spoke - data.halluc_links), data.spoke)

    booking_denom = data.cbo_triggered if data.cbo_triggered > 0 else data.agreed
    booking_success = safe_pct(data.bookings, booking_denom) if booking_denom > 0 else 100.0

    conv_engaged = safe_pct(data.bookings, data.engaged)
    conv_spoke = safe_pct(data.bookings, data.spoke)

    status_emoji, status_label = _compute_scorecard_status(
        answered=data.answered,
        spoke=data.spoke,
        cbo_triggered=booking_denom,
        bookings=data.bookings,
        voice_stability=voice_stability,
        factual_accuracy=factual_accuracy,
        booking_success=booking_success,
        hours_elapsed=hours_elapsed,
    )

    top_circles = _select_top_circles(data.circles, limit=5)

    funnel_lines = [
        _dot_line("Answered", f"{data.answered:>5,d}"),
        _dot_line("Spoke", f"{data.spoke:>5,d}"),
        _dot_line("Engaged", f"{data.engaged:>5,d}"),
        _dot_line("Bookings", f"{data.bookings:>5,d}"),
    ]
    if data.paid is not None:
        funnel_lines.append(_dot_line("Paid", f"{data.paid:>5,d}"))

    conv_engaged_str = f"{conv_engaged:>5.1f}%"
    conv_spoke_str = f"{conv_spoke:>4.1f}%"

    circle_lines = [
        f"{c['display']:<4s} {c['calls']:>5d} {c['bookings']:>3d} {c['conv']:>8.1f}% {c['note']:>8s}"
        for c in top_circles
    ]

    three_day_audio_issues = data.three_day_stt_errors + data.three_day_llm_timeouts
    three_day_voice_stab = safe_pct(
        max(0, data.three_day_calls - three_day_audio_issues),
        data.three_day_calls,
    )
    three_day_factual_acc = safe_pct(
        max(0, data.three_day_conversations - data.three_day_hard_halluc),
        data.three_day_conversations,
    )
    range_label = _format_three_day_range(data.three_day_start_date, data.three_day_end_date)
    three_day_header = f"📈 3-DAY STABILITY ({range_label})" if range_label else "📈 3-DAY STABILITY"

    booking_line = _dot_line("Booking success", f"{booking_success:.1f}%")
    if booking_denom > 0:
        booking_line = f"{booking_line} {data.bookings}/{booking_denom}"

    body_lines: list[str] = [
        "📊 Wi-Fi Voice Bot — Executive Scorecard",
        f"🗓️ {report_date_str} | Till {window_end_str} IST",
        f"Status: {status_emoji} {status_label}",
        "",
        "✅ QUALITY & RELIABILITY",
        SCORECARD_SEP,
        _dot_line("Voice stability", f"{voice_stability:.1f}%"),
        _dot_line("Factual accuracy", f"{factual_accuracy:.1f}%"),
        _dot_line("Link accuracy", f"{link_accuracy:.1f}%"),
        booking_line,
        "",
        "📞 CALL & BOOKING FUNNEL",
        SCORECARD_SEP,
        *funnel_lines,
        "",
        f"Conversion (engaged) {conv_engaged_str}",
        _dot_line("Conversion (spoke)", conv_spoke_str),
        "",
        "🏆 TOP PERFORMING CIRCLES",
        SCORECARD_SEP,
        f"{'Cir.':<4s} {'Calls':>5s} {'Bk':>3s}  {'Conversion':>10s} {'Note':>6s}",
        SCORECARD_SEP,
        *circle_lines,
        "",
        three_day_header,
        SCORECARD_SEP,
        _dot_line("Calls handled", f"{data.three_day_calls:>5,d}"),
        _dot_line("Conversations", f"{data.three_day_conversations:>5,d}"),
        _dot_line("Bookings created", f"{data.three_day_bookings:>5,d}"),
        _dot_line("Voice stability", f"{three_day_voice_stab:.1f}%"),
        _dot_line("Factual accuracy", f"{three_day_factual_acc:.1f}%"),
    ]

    plain_body = "\n".join(body_lines)
    wrapped = f"<pre>{html.escape(plain_body, quote=False)}</pre>"
    if len(wrapped) > MAX_TELEGRAM_CHARS:
        logger.warning("Rendered executive scorecard exceeds %d chars (%d chars)", MAX_TELEGRAM_CHARS, len(wrapped))
    return wrapped
