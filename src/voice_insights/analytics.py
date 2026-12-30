"""Domain-specific analytics engine for outbound Wi-Fi lead qualification voice calls."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import median
from typing import Any

from .models import (
    CallRecord,
    DailyMetric,
    FunnelStage,
    HourlyMetric,
    InsightsReport,
    ReleaseMetric,
)

# Dispositions prioritized for outbound Wi-Fi sales voice agents
POSITIVE_DISPOSITIONS = {"Qualified Lead", "Callback Requested"}

COMPETITOR_PATTERNS: dict[str, re.Pattern[str]] = {
    "Airtel Xstream": re.compile(r"\bairtel\b", re.IGNORECASE),
    "JioFiber / AirFiber": re.compile(r"\bjio\s*(?:fiber|air\s*fiber)?\b", re.IGNORECASE),
    "ACT Fibernet": re.compile(r"\bact\s*(?:fiber|fibernet)?\b", re.IGNORECASE),
    "BSNL Bharat Fiber": re.compile(r"\bbsnl\b", re.IGNORECASE),
    "Hathway": re.compile(r"\bhathway\b", re.IGNORECASE),
    "Excitel": re.compile(r"\bexcitel\b", re.IGNORECASE),
    "Spectra": re.compile(r"\bspectra\b", re.IGNORECASE),
    "Tata Play Fiber": re.compile(r"\btata\s*(?:play|sky|fiber)\b", re.IGNORECASE),
    "Local Cable / ISP": re.compile(r"\blocal\s*(?:cable|broadband|isp|operator|wifi)\b", re.IGNORECASE),
    "Xfinity / Comcast": re.compile(r"\b(?:xfinity|comcast)\b", re.IGNORECASE),
    "AT&T / Verizon": re.compile(r"\b(?:at&t|verizon|fios|spectrum)\b", re.IGNORECASE),
}

OBJECTION_PATTERNS: dict[str, re.Pattern[str]] = {
    "Happy with Current Wi-Fi": re.compile(
        r"\b(?:already have|happy with|satisfied with|working fine|no issues with|stick with|not switching)\b",
        re.IGNORECASE,
    ),
    "Price / Too Expensive": re.compile(
        r"\b(?:expensive|too much|costly|cheaper|budget|high price|rate is high|discount|less price)\b",
        re.IGNORECASE,
    ),
    "Busy / Bad Time": re.compile(
        r"\b(?:busy|driving|in a meeting|at work|call later|call me back|not a good time|occupied)\b",
        re.IGNORECASE,
    ),
    "Contract / Lock-in": re.compile(
        r"\b(?:contract|annual plan|yearly plan|prepaid|already paid|lock[- ]?in|months left)\b",
        re.IGNORECASE,
    ),
    "Coverage / Reliability Doubt": re.compile(
        r"\b(?:network issue|signal|downtime|disconnection|slow speed|not available|poor service|reviews)\b",
        re.IGNORECASE,
    ),
    "Not Decision Maker": re.compile(
        r"\b(?:ask my|talk to my|husband|wife|father|parents|owner|landlord|office decides|check with family)\b",
        re.IGNORECASE,
    ),
    "Do Not Call / Spam Concern": re.compile(
        r"\b(?:do not call|stop calling|remove my number|dnd|dnc|spam|scam|how did you get my number)\b",
        re.IGNORECASE,
    ),
}

SLOT_PATTERNS: dict[str, re.Pattern[str]] = {
    "Pincode / Location": re.compile(
        r"\b(?:\d{6}|\d{5}|pincode|pin code|zip code|area|locality|sector|apartment|society|address)\b",
        re.IGNORECASE,
    ),
    "Current ISP": re.compile(
        r"\b(?:airtel|jio|act|bsnl|hathway|excitel|spectra|tata|broadband|current provider|using .* wifi|xfinity|verizon|at&t)\b",
        re.IGNORECASE,
    ),
    "Plan / Speed / Price": re.compile(
        r"\b(?:\d+\s*mbps|gbps|unlimited|monthly|plan|tariff|rupees|rs\.?|₹|\$|installation|router|ott)\b",
        re.IGNORECASE,
    ),
    "Callback / Visit Time": re.compile(
        r"\b(?:tomorrow|evening|morning|afternoon|weekend|\d{1,2}\s*(?:am|pm)|o'clock|schedule|callback|call back|visit)\b",
        re.IGNORECASE,
    ),
}

DISPOSITION_NORMALIZATION: dict[str, str] = {
    "qualified": "Qualified Lead",
    "qualified_lead": "Qualified Lead",
    "hot_lead": "Qualified Lead",
    "interested": "Qualified Lead",
    "converted": "Qualified Lead",
    "installation_booked": "Qualified Lead",
    "callback": "Callback Requested",
    "callback_requested": "Callback Requested",
    "follow_up": "Callback Requested",
    "scheduled_callback": "Callback Requested",
    "not_interested": "Not Interested",
    "rejected": "Not Interested",
    "declined": "Not Interested",
    "already_has_wifi": "Already Has Wi-Fi",
    "existing_customer": "Already Has Wi-Fi",
    "unserviceable": "Unserviceable / Wrong Location",
    "out_of_coverage": "Unserviceable / Wrong Location",
    "wrong_number": "Unserviceable / Wrong Location",
    "voicemail": "No Answer / Voicemail / Short Drop",
    "no_answer": "No Answer / Voicemail / Short Drop",
    "short_drop": "No Answer / Voicemail / Short Drop",
    "hangup": "No Answer / Voicemail / Short Drop",
    "dnc": "DNC / Do Not Call",
    "do_not_call": "DNC / Do Not Call",
    "dnd": "DNC / Do Not Call",
    "error": "Technical / Bot Error",
    "failed": "Technical / Bot Error",
}


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    k = (len(ordered) - 1) * (pct / 100.0)
    low = int(k)
    high = min(low + 1, len(ordered) - 1)
    frac = k - low
    return round(ordered[low] + (ordered[high] - ordered[low]) * frac, 1)


def _normalize_disposition_label(raw: Any) -> str | None:
    if raw is None:
        return None
    key = re.sub(r"[^a-z0-9]+", "_", str(raw).strip().lower()).strip("_")
    if key in DISPOSITION_NORMALIZATION:
        return DISPOSITION_NORMALIZATION[key]
    for k, target in DISPOSITION_NORMALIZATION.items():
        if k in key:
            return target
    return None


def enrich_call(call: CallRecord) -> None:
    """Populate domain disposition, qualification slots, objections, and competitors."""
    transcript = call.full_transcript
    user_text = " ".join(t.text for t in call.turns if t.role == "user")
    combined = f"{transcript}\n{user_text}"

    # 1. Competitors mentioned
    competitors: list[str] = []
    for name, pattern in COMPETITOR_PATTERNS.items():
        if pattern.search(combined):
            competitors.append(name)
    call.competitors_mentioned = competitors

    # 2. Objections detected (primarily from prospect utterances)
    objections: list[str] = []
    search_target = user_text if user_text.strip() else combined
    for label, pattern in OBJECTION_PATTERNS.items():
        if pattern.search(search_target):
            objections.append(label)
    call.objections = objections

    # 3. Qualification slots captured
    slots: dict[str, str] = {}
    for slot_name, pattern in SLOT_PATTERNS.items():
        match = pattern.search(combined)
        if match:
            slots[slot_name] = match.group(0)
    # Also check explicit metadata fields
    for meta_key, slot_name in (
        ("pincode", "Pincode / Location"),
        ("zip_code", "Pincode / Location"),
        ("location", "Pincode / Location"),
        ("current_isp", "Current ISP"),
        ("isp", "Current ISP"),
        ("plan", "Plan / Speed / Price"),
        ("callback_time", "Callback / Visit Time"),
    ):
        if call.metadata.get(meta_key):
            slots[slot_name] = str(call.metadata[meta_key])
    call.qualification_slots = slots

    # 4. Disposition priority: LLM evaluation > Langfuse score/metadata > tool calls > rules
    if call.llm_evaluation and call.llm_evaluation.get("disposition"):
        mapped = _normalize_disposition_label(call.llm_evaluation["disposition"])
        if mapped:
            call.disposition = mapped
            return

    for source in (call.scores, call.metadata):
        for key in ("disposition", "call_disposition", "outcome", "call_outcome", "lead_status", "qualification_status"):
            if key in source and source[key] is not None:
                mapped = _normalize_disposition_label(source[key])
                if mapped:
                    call.disposition = mapped
                    return

    # Check tool calls for strong booking/qualification signals
    tools_joined = " ".join(call.tool_calls).lower()
    if any(k in tools_joined for k in ("qualify_lead", "book_installation", "create_lead", "submit_lead", "transfer_sales")):
        call.disposition = "Qualified Lead"
        return
    if any(k in tools_joined for k in ("schedule_callback", "book_callback", "set_followup")):
        call.disposition = "Callback Requested"
        return
    if any(k in tools_joined for k in ("mark_dnc", "opt_out", "do_not_call")):
        call.disposition = "DNC / Do Not Call"
        return

    # Deterministic rule-based classification
    if call.error_count > 0 and call.turn_count <= 2:
        call.disposition = "Technical / Bot Error"
        return

    if re.search(r"\b(?:voicemail|leave a message|beep|not reachable|switched off)\b", combined, re.IGNORECASE):
        call.disposition = "No Answer / Voicemail / Short Drop"
        return

    if (call.duration_sec > 0 and call.duration_sec < 15.0) or call.user_turn_count == 0:
        call.disposition = "No Answer / Voicemail / Short Drop"
        return

    if "Do Not Call / Spam Concern" in objections:
        call.disposition = "DNC / Do Not Call"
        return

    if re.search(
        r"\b(?:not serviceable|not available in your area|wrong number|don't live there|shifted|moved out)\b",
        combined,
        re.IGNORECASE,
    ):
        call.disposition = "Unserviceable / Wrong Location"
        return

    # Strong positive signals in transcript
    if re.search(
        r"\b(?:book(?:ed)?|confirm(?:ed)?|install(?:ation)?|interested in|sign me up|go ahead|yes please|send technician|share the plan|sounds good|let's do it)\b",
        combined,
        re.IGNORECASE,
    ) and len(slots) >= 2:
        call.disposition = "Qualified Lead"
        return

    if re.search(
        r"\b(?:call(?:ing)? (?:me )?back|call later|call tomorrow|evening|callback|reschedule|free at \d)\b",
        user_text or combined,
        re.IGNORECASE,
    ):
        call.disposition = "Callback Requested"
        return

    if "Happy with Current Wi-Fi" in objections:
        call.disposition = "Already Has Wi-Fi"
        return

    if re.search(
        r"\b(?:not interested|no thanks|no thank you|don't need|do not need|don't want|cancel|no need)\b",
        user_text or combined,
        re.IGNORECASE,
    ):
        call.disposition = "Not Interested"
        return

    call.disposition = "Unclassified / Partial"


def compute_insights(
    calls: list[CallRecord],
    period_label: str = "Selected Period",
) -> InsightsReport:
    """Compute executive KPIs, funnel, telemetry, economics, and leadership takeaways."""
    for call in calls:
        enrich_call(call)

    total_calls = len(calls)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    if total_calls == 0:
        return _empty_report(now_iso, period_label)

    dated_calls = [c for c in calls if c.started_at is not None]
    if dated_calls:
        date_start = min(c.started_at for c in dated_calls if c.started_at).strftime("%Y-%m-%d")
        date_end = max(c.started_at for c in dated_calls if c.started_at).strftime("%Y-%m-%d")
    else:
        date_start = date_end = "N/A"

    # Outcomes & funnel counts
    dispositions = Counter(c.disposition for c in calls)
    qualified_count = dispositions.get("Qualified Lead", 0)
    callback_count = dispositions.get("Callback Requested", 0)
    positive_count = qualified_count + callback_count

    engaged_calls = [
        c
        for c in calls
        if (c.duration_sec >= 15.0 and c.turn_count >= 2)
        or c.disposition in POSITIVE_DISPOSITIONS
    ]
    qualification_engaged = [
        c
        for c in engaged_calls
        if len(c.qualification_slots) >= 1 or c.disposition in POSITIVE_DISPOSITIONS
    ]
    positive_calls = [c for c in qualification_engaged if c.disposition in POSITIVE_DISPOSITIONS]
    qualified_calls = [c for c in positive_calls if c.disposition == "Qualified Lead"]
    early_dropoffs = [
        c for c in calls
        if c.disposition == "No Answer / Voicemail / Short Drop"
        or (c.duration_sec > 0 and c.duration_sec < 15.0)
        or c.user_turn_count == 0
    ]

    funnel_raw = [
        ("Connected Calls", total_calls),
        ("Engaged (>15s & >=2 turns)", len(engaged_calls)),
        ("Qualification Info Captured", len(qualification_engaged)),
        ("Positive Outcome (Qualified + Callback)", len(positive_calls)),
        ("Qualified Leads", len(qualified_calls)),
    ]
    funnel: list[FunnelStage] = []
    prev_count = total_calls
    for stage_name, count in funnel_raw:
        pct_total = round((count / total_calls) * 100.0, 1)
        conv_prev = round((count / prev_count) * 100.0, 1) if prev_count > 0 else 0.0
        funnel.append(
            FunnelStage(
                name=stage_name,
                count=count,
                pct_of_total=pct_total,
                conversion_from_prev_pct=conv_prev,
            )
        )
        prev_count = count

    # Duration & turns
    durations = [c.duration_sec for c in calls if c.duration_sec >= 0]
    avg_duration = round(sum(durations) / len(durations), 1) if durations else 0.0
    med_duration = round(median(durations), 1) if durations else 0.0
    avg_turns = round(sum(c.turn_count for c in calls) / total_calls, 1)

    duration_buckets = {
        "< 15s (Instant Drop)": sum(1 for c in calls if c.duration_sec < 15),
        "15–45s (Brief)": sum(1 for c in calls if 15 <= c.duration_sec < 45),
        "45–120s (Standard)": sum(1 for c in calls if 45 <= c.duration_sec < 120),
        "120–240s (Engaged)": sum(1 for c in calls if 120 <= c.duration_sec < 240),
        "> 240s (Deep)": sum(1 for c in calls if c.duration_sec >= 240),
    }

    turn_dropoff_buckets = {
        "0–1 turns": sum(1 for c in calls if c.turn_count <= 1),
        "2–3 turns": sum(1 for c in calls if 2 <= c.turn_count <= 3),
        "4–6 turns": sum(1 for c in calls if 4 <= c.turn_count <= 6),
        "7–10 turns": sum(1 for c in calls if 7 <= c.turn_count <= 10),
        "11+ turns": sum(1 for c in calls if c.turn_count >= 11),
    }

    # Latency & reliability
    all_llm_lat = [ms for c in calls for ms in c.llm_latencies_ms]
    all_ttft = [ms for c in calls for ms in c.ttft_latencies_ms]
    all_stt = [ms for c in calls for ms in c.stt_latencies_ms]
    all_tts = [ms for c in calls for ms in c.tts_latencies_ms]

    slow_turns = sum(1 for ms in all_llm_lat if ms > 2000.0)
    slow_turn_rate = round((slow_turns / len(all_llm_lat)) * 100.0, 1) if all_llm_lat else 0.0
    calls_with_errors = sum(1 for c in calls if c.error_count > 0)
    error_rate = round((calls_with_errors / total_calls) * 100.0, 1)

    # Cost economics
    total_cost = round(sum(c.total_cost_usd for c in calls), 4)
    avg_cost = round(total_cost / total_calls, 5)
    cost_per_qualified = round(total_cost / qualified_count, 4) if qualified_count > 0 else None
    cost_per_positive = round(total_cost / positive_count, 4) if positive_count > 0 else None
    total_tokens = sum(c.total_tokens for c in calls)

    # Objections, competitors, slots, tools, scores
    objections = Counter(obj for c in calls for obj in c.objections)
    competitors = Counter(comp for c in calls for comp in c.competitors_mentioned)
    top_tools = Counter(tool for c in calls for tool in c.tool_calls)

    slot_capture_rates: dict[str, float] = {}
    for slot_name in SLOT_PATTERNS.keys():
        captured = sum(1 for c in calls if slot_name in c.qualification_slots)
        slot_capture_rates[slot_name] = round((captured / total_calls) * 100.0, 1)

    numeric_scores: dict[str, list[float]] = defaultdict(list)
    for c in calls:
        for s_name, s_val in c.scores.items():
            if isinstance(s_val, (int, float)) and not isinstance(s_val, bool):
                numeric_scores[s_name].append(float(s_val))
    score_averages = {
        name: round(sum(vals) / len(vals), 3) for name, vals in sorted(numeric_scores.items())
    }

    # LLM qualitative evaluation rollup (if --with-llm was run)
    llm_scores = [
        float(c.llm_evaluation["bot_quality_score"])
        for c in calls
        if c.llm_evaluation and isinstance(c.llm_evaluation.get("bot_quality_score"), (int, float))
    ]
    llm_avg_quality = round(sum(llm_scores) / len(llm_scores), 2) if llm_scores else None
    llm_failures = Counter(
        fm
        for c in calls
        if c.llm_evaluation and isinstance(c.llm_evaluation.get("failure_modes"), list)
        for fm in c.llm_evaluation["failure_modes"]
        if fm and str(fm).lower() != "none"
    )

    # Daily breakdown
    daily_groups: dict[str, list[CallRecord]] = defaultdict(list)
    for c in dated_calls:
        if c.started_at:
            daily_groups[c.started_at.strftime("%Y-%m-%d")].append(c)
    daily_metrics: list[DailyMetric] = []
    for day in sorted(daily_groups.keys()):
        group = daily_groups[day]
        q_cnt = sum(1 for c in group if c.disposition == "Qualified Lead")
        cb_cnt = sum(1 for c in group if c.disposition == "Callback Requested")
        pos_rate = round(((q_cnt + cb_cnt) / len(group)) * 100.0, 1)
        avg_d = round(sum(c.duration_sec for c in group) / len(group), 1)
        day_cost = round(sum(c.total_cost_usd for c in group), 4)
        daily_metrics.append(
            DailyMetric(
                date=day,
                total_calls=len(group),
                qualified_calls=q_cnt,
                callback_calls=cb_cnt,
                positive_rate_pct=pos_rate,
                avg_duration_sec=avg_d,
                total_cost_usd=day_cost,
            )
        )

    # Hourly breakdown & best outbound calling window
    hourly_groups: dict[int, list[CallRecord]] = defaultdict(list)
    for c in dated_calls:
        if c.started_at:
            hourly_groups[c.started_at.hour].append(c)
    hourly_metrics: list[HourlyMetric] = []
    for hour in sorted(hourly_groups.keys()):
        group = hourly_groups[hour]
        eng_cnt = sum(1 for c in group if c.duration_sec >= 15 and c.turn_count >= 2)
        pos_cnt = sum(1 for c in group if c.disposition in POSITIVE_DISPOSITIONS)
        hourly_metrics.append(
            HourlyMetric(
                hour=hour,
                label=f"{hour:02d}:00",
                total_calls=len(group),
                engaged_calls=eng_cnt,
                positive_calls=pos_cnt,
                positive_rate_pct=round((pos_cnt / len(group)) * 100.0, 1),
            )
        )

    best_window = None
    eligible_hours = [h for h in hourly_metrics if h.total_calls >= max(3, int(total_calls * 0.03))]
    if eligible_hours:
        best_h = max(eligible_hours, key=lambda h: (h.positive_rate_pct, h.total_calls))
        next_h = (best_h.hour + 1) % 24
        best_window = (
            f"{best_h.hour:02d}:00–{next_h:02d}:00 UTC "
            f"({best_h.positive_rate_pct:.1f}% positive across {best_h.total_calls} calls)"
        )

    # Release / version breakdown
    release_groups: dict[str, list[CallRecord]] = defaultdict(list)
    for c in calls:
        release_groups[c.release or "unversioned"].append(c)
    release_metrics: list[ReleaseMetric] = []
    for rel, group in sorted(release_groups.items(), key=lambda kv: len(kv[1]), reverse=True):
        pos_cnt = sum(1 for c in group if c.disposition in POSITIVE_DISPOSITIONS)
        rel_lats = [ms for c in group for ms in c.llm_latencies_ms]
        rel_errs = sum(1 for c in group if c.error_count > 0)
        release_metrics.append(
            ReleaseMetric(
                release=rel,
                total_calls=len(group),
                positive_calls=pos_cnt,
                positive_rate_pct=round((pos_cnt / len(group)) * 100.0, 1),
                avg_duration_sec=round(sum(c.duration_sec for c in group) / len(group), 1),
                p95_latency_ms=percentile(rel_lats, 95),
                error_rate_pct=round((rel_errs / len(group)) * 100.0, 1),
                avg_cost_usd=round(sum(c.total_cost_usd for c in group) / len(group), 5),
            )
        )

    report = InsightsReport(
        generated_at=now_iso,
        period_label=period_label,
        date_start=date_start,
        date_end=date_end,
        total_calls=total_calls,
        qualified_count=qualified_count,
        callback_count=callback_count,
        positive_outcome_count=positive_count,
        positive_outcome_rate_pct=round((positive_count / total_calls) * 100.0, 1),
        qualified_rate_pct=round((qualified_count / total_calls) * 100.0, 1),
        engaged_calls_count=len(engaged_calls),
        engaged_rate_pct=round((len(engaged_calls) / total_calls) * 100.0, 1),
        early_dropoff_count=len(early_dropoffs),
        early_dropoff_rate_pct=round((len(early_dropoffs) / total_calls) * 100.0, 1),
        avg_duration_sec=avg_duration,
        median_duration_sec=med_duration,
        avg_turns=avg_turns,
        duration_buckets=duration_buckets,
        turn_dropoff_buckets=turn_dropoff_buckets,
        p50_llm_latency_ms=percentile(all_llm_lat, 50),
        p90_llm_latency_ms=percentile(all_llm_lat, 90),
        p95_llm_latency_ms=percentile(all_llm_lat, 95),
        p50_ttft_ms=percentile(all_ttft, 50),
        p95_ttft_ms=percentile(all_ttft, 95),
        p50_stt_latency_ms=percentile(all_stt, 50),
        p50_tts_latency_ms=percentile(all_tts, 50),
        slow_turn_count=slow_turns,
        slow_turn_rate_pct=slow_turn_rate,
        calls_with_errors=calls_with_errors,
        error_rate_pct=error_rate,
        total_cost_usd=total_cost,
        avg_cost_per_call_usd=avg_cost,
        cost_per_qualified_lead_usd=cost_per_qualified,
        cost_per_positive_outcome_usd=cost_per_positive,
        total_tokens=total_tokens,
        funnel=funnel,
        dispositions=dict(dispositions.most_common()),
        objections=dict(objections.most_common()),
        competitors=dict(competitors.most_common()),
        slot_capture_rates=slot_capture_rates,
        score_averages=score_averages,
        daily_metrics=daily_metrics,
        hourly_metrics=hourly_metrics,
        release_metrics=release_metrics,
        top_tools=dict(top_tools.most_common(10)),
        executive_takeaways=[],
        recommendations=[],
        best_calling_window=best_window,
        llm_avg_quality_score=llm_avg_quality,
        llm_failure_modes=dict(llm_failures.most_common(8)),
        calls=calls,
    )

    report.executive_takeaways = _build_takeaways(report)
    report.recommendations = _build_recommendations(report)
    return report


def _build_takeaways(r: InsightsReport) -> list[str]:
    takeaways: list[str] = [
        (
            f"Analyzed {r.total_calls:,} outbound Wi-Fi calls ({r.date_start} to {r.date_end}): "
            f"{r.positive_outcome_rate_pct:.1f}% positive outcome rate "
            f"({r.qualified_count:,} Qualified Leads + {r.callback_count:,} Callbacks)."
        )
    ]

    if r.early_dropoff_rate_pct >= 25.0:
        takeaways.append(
            f"Early drop-off is significant at {r.early_dropoff_rate_pct:.1f}% ({r.early_dropoff_count:,} calls "
            "ending under 15s or voicemail/no-response), indicating opportunity to sharpen the opening 5-second hook."
        )
    else:
        takeaways.append(
            f"Strong opening engagement: {r.engaged_rate_pct:.1f}% of connected calls progressed beyond 15 seconds "
            f"(avg duration {r.avg_duration_sec:.0f}s, {r.avg_turns:.1f} turns/call)."
        )

    if r.objections:
        top_obj, top_cnt = next(iter(r.objections.items()))
        pct = round((top_cnt / r.total_calls) * 100.0, 1)
        comp_note = ""
        if r.competitors:
            top_comp, comp_cnt = next(iter(r.competitors.items()))
            comp_note = f" Most frequently cited incumbent ISP: {top_comp} ({comp_cnt} mentions)."
        takeaways.append(
            f"Top sales objection is '{top_obj}' ({pct:.1f}% of calls).{comp_note}"
        )

    if r.p95_llm_latency_ms is not None:
        health = "within real-time voice SLA" if r.p95_llm_latency_ms <= 1500 else "above ideal 1.5s voice SLA"
        takeaways.append(
            f"Voice response latency is {r.p50_llm_latency_ms:.0f}ms P50 / {r.p95_llm_latency_ms:.0f}ms P95 ({health}), "
            f"with {r.error_rate_pct:.1f}% call error rate."
        )

    if r.cost_per_qualified_lead_usd is not None and r.total_cost_usd > 0:
        takeaways.append(
            f"Unit economics: ${r.total_cost_usd:.2f} total LLM spend "
            f"(${r.avg_cost_per_call_usd:.4f}/call, ${r.cost_per_qualified_lead_usd:.2f} per Qualified Lead)."
        )

    if r.best_calling_window:
        takeaways.append(f"Peak outbound performance window: {r.best_calling_window}.")

    return takeaways[:5]


def _build_recommendations(r: InsightsReport) -> list[dict[str, str]]:
    recs: list[dict[str, str]] = []

    if r.early_dropoff_rate_pct >= 20.0:
        recs.append(
            {
                "priority": "P0 — High",
                "area": "Opening Script & Hook",
                "action": (
                    f"{r.early_dropoff_rate_pct:.1f}% of calls drop before 15s. Shorten the greeting to <6 seconds, "
                    "lead with high-speed Wi-Fi offer/savings, and add voicemail/AMD detection."
                ),
                "impact": "+5–10% engaged call rate",
            }
        )

    if r.objections:
        top_obj, _ = next(iter(r.objections.items()))
        recs.append(
            {
                "priority": "P0 — High",
                "area": "Objection Handling Playbook",
                "action": (
                    f"Add a concise, 2-sentence rebuttal branch specifically for '{top_obj}'"
                    + (
                        f" with competitive battle-cards against {next(iter(r.competitors.keys()))}."
                        if r.competitors
                        else "."
                    )
                ),
                "impact": "Higher qualification conversion",
            }
        )

    if r.p95_llm_latency_ms is not None and r.p95_llm_latency_ms > 1500:
        recs.append(
            {
                "priority": "P1 — Medium",
                "area": "Voice Latency Optimization",
                "action": (
                    f"P95 generation latency is {r.p95_llm_latency_ms:.0f}ms ({r.slow_turn_rate_pct:.1f}% turns >2s). "
                    "Trim system prompt tokens, enable streaming TTS, or evaluate a faster model for routing turns."
                ),
                "impact": "Lower mid-call hang-ups",
            }
        )

    if r.error_rate_pct >= 3.0:
        recs.append(
            {
                "priority": "P0 — High",
                "area": "Reliability & Fallbacks",
                "action": (
                    f"{r.error_rate_pct:.1f}% of calls hit errors ({r.calls_with_errors} calls). "
                    "Inspect failed spans via `voice-insights call <id>` and add graceful retry/fallback audio."
                ),
                "impact": "Recover lost leads",
            }
        )

    low_slots = [k for k, v in r.slot_capture_rates.items() if v < 35.0]
    if low_slots:
        recs.append(
            {
                "priority": "P1 — Medium",
                "area": "Qualification Slot Capture",
                "action": (
                    f"Capture rate is low for {', '.join(low_slots[:2])}. "
                    "Move pincode/serviceability verification earlier and log structured tool outputs to Langfuse."
                ),
                "impact": "Cleaner CRM lead handoff",
            }
        )

    if r.best_calling_window:
        recs.append(
            {
                "priority": "P2 — Optimize",
                "area": "Dialer Scheduling",
                "action": (
                    f"Concentrate outbound dialer campaigns around peak window ({r.best_calling_window}) "
                    "and auto-schedule callbacks during prospect-preferred hours."
                ),
                "impact": "Better connect & callback conversion",
            }
        )

    if not recs:
        recs.append(
            {
                "priority": "P1 — Optimize",
                "area": "A/B Prompt Experimentation",
                "action": (
                    "Tag prompt releases in Langfuse `release` metadata to run structured A/B tests "
                    "on Wi-Fi pricing anchors and callback booking flows."
                ),
                "impact": "Continuous conversion lift",
            }
        )

    return recs[:5]


def _empty_report(now_iso: str, period_label: str) -> InsightsReport:
    return InsightsReport(
        generated_at=now_iso,
        period_label=period_label,
        date_start="N/A",
        date_end="N/A",
        total_calls=0,
        qualified_count=0,
        callback_count=0,
        positive_outcome_count=0,
        positive_outcome_rate_pct=0.0,
        qualified_rate_pct=0.0,
        engaged_calls_count=0,
        engaged_rate_pct=0.0,
        early_dropoff_count=0,
        early_dropoff_rate_pct=0.0,
        avg_duration_sec=0.0,
        median_duration_sec=0.0,
        avg_turns=0.0,
        duration_buckets={},
        turn_dropoff_buckets={},
        p50_llm_latency_ms=None,
        p90_llm_latency_ms=None,
        p95_llm_latency_ms=None,
        p50_ttft_ms=None,
        p95_ttft_ms=None,
        p50_stt_latency_ms=None,
        p50_tts_latency_ms=None,
        slow_turn_count=0,
        slow_turn_rate_pct=0.0,
        calls_with_errors=0,
        error_rate_pct=0.0,
        total_cost_usd=0.0,
        avg_cost_per_call_usd=0.0,
        cost_per_qualified_lead_usd=None,
        cost_per_positive_outcome_usd=None,
        total_tokens=0,
        funnel=[],
        dispositions={},
        objections={},
        competitors={},
        slot_capture_rates={},
        score_averages={},
        daily_metrics=[],
        hourly_metrics=[],
        release_metrics=[],
        top_tools={},
        executive_takeaways=["No calls found in the selected timeframe."],
        recommendations=[],
        calls=[],
    )
