"""Full-spec Voice AI Analytics & Outage Detection pipeline for 29-Dec-2026 till 17:00 IST.

Produces:
  1. reports/2026-12-29_till_1700/calls_analyzed.csv
  2. reports/2026-12-29_till_1700/hourly_trends.csv
  3. data/2026-12-29_till_1700/full_spec_summary.json (for grounded report.md generation)
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Reuse clean parsing & classification primitives from analyze_29dec
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_29dec as a29

IST = timezone(timedelta(hours=5, minutes=30))


def canonical_tool_fingerprint(session_id: str, tool_name: str, inp: Any) -> str:
    """Deterministic unique-request key: session_id + tool_name + normalized JSON input args."""
    parsed = a29.safe_parse_obj(inp)
    if isinstance(parsed, dict):
        # Drop volatile remarks/whitespace on submit_disposition_code? No: keep exact normalized args
        # Sort keys deterministically
        norm = json.dumps(parsed, sort_keys=True, ensure_ascii=False, default=str)
    else:
        norm = str(parsed or "").strip()
    digest = hashlib.sha1(f"{session_id}|{tool_name}|{norm}".encode("utf-8")).hexdigest()[:12]
    return f"{session_id}:{tool_name}:{digest}"


def is_tool_error(tname: str, o: dict[str, Any], out_raw: Any, out_str: str) -> tuple[bool, str]:
    out_low = out_str.lower()
    if tname == "create_booking_order":
        inner = a29.safe_parse_obj(out_raw.get("content")) if isinstance(out_raw, dict) and "content" in out_raw else out_raw
        if isinstance(inner, dict):
            ok = str(inner.get("status") or "").upper() == "SUCCESS"
            if ok:
                return False, ""
            err = str(inner.get("message") or inner.get("error") or out_str[:140])
            return True, err
        return True, out_str[:140]

    is_err = (
        o.get("level") == "ERROR"
        or "error calling tool" in out_low
        or '"status":"error"' in out_low
        or '"status": "error"' in out_low
        or "trigger_event_failed" in out_low
        or "400 client error" in out_low
        or "circleid is required" in out_low
    )
    if not is_err:
        return False, ""
    if "circleid is required" in out_low:
        return True, "circleId is required for fetching prospective plans"
    if "400 client error" in out_low or "trigger_event_failed" in out_low:
        return True, "HTTP 400 Bad Request (trigger_event_failed on d2c-task-manager-service)"
    return True, out_str[:140]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_till_1700")
    parser.add_argument("--out-dir", default="/Users/B0049593/voice-bot-langfuse-insights/reports/2026-12-29_till_1700")
    parser.add_argument("--date", default="2026-12-29")
    parser.add_argument("--start-hour-ist", type=int, default=0)
    parser.add_argument("--end-hour-ist", type=int, default=17)
    args = parser.parse_args()

    day_ist = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=IST)
    win_start_ist = day_ist.replace(hour=args.start_hour_ist, minute=0, second=0)
    win_end_ist = day_ist.replace(hour=args.end_hour_ist, minute=0, second=0)
    win_start_utc = win_start_ist.astimezone(timezone.utc)
    win_end_utc = win_end_ist.astimezone(timezone.utc)

    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    obs = [json.loads(line) for line in (data_dir / "raw_observations.jsonl").open(encoding="utf-8")]
    scores = [json.loads(line) for line in (data_dir / "raw_scores.jsonl").open(encoding="utf-8")]

    trace_to_sess = {o["traceId"]: o["sessionId"] for o in obs if o.get("traceId") and o.get("sessionId")}
    by_sess: dict[str, list[dict[str, Any]]] = defaultdict(list)
    orphan_obs = 0
    for o in obs:
        sid = o.get("sessionId") or trace_to_sess.get(o.get("traceId") or "", "")
        if sid:
            by_sess[sid].append(o)
        else:
            orphan_obs += 1

    calls_out: list[dict[str, Any]] = []
    excluded_outside = 0

    # Global tool tracking: by (tool_name -> fingerprint -> list of invocation dicts)
    global_tool_reqs: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    cbo_payment_5000_raw_count = 0
    cbo_payment_5000_sessions: set[str] = set()
    cbo_other_amounts: Counter[str] = Counter()

    for sid, s_obs in by_sess.items():
        s_obs.sort(key=lambda x: x.get("startTime") or "")
        live_times = [
            a29.parse_ts(o.get("startTime"))
            for o in s_obs
            if (o.get("name") or "").split(" #")[0] in a29.LIVE_VOICE_SPAN_NAMES
            or (o.get("name") or "").startswith("voice-turn")
        ]
        live_times = [t for t in live_times if t is not None]
        all_times = [a29.parse_ts(o.get("startTime")) for o in s_obs]
        all_times = [t for t in all_times if t is not None]
        call_start_utc = min(live_times) if live_times else (min(all_times) if all_times else None)

        if call_start_utc is None or not (win_start_utc <= call_start_utc < win_end_utc):
            excluded_outside += 1
            continue

        call_start_ist = call_start_utc.astimezone(IST)
        primary_trace = next(
            (o.get("traceId") for o in s_obs if o.get("name") in {"call-summary", "voice-call", "voice-turn #1", "voice-turn"}),
            s_obs[0].get("traceId") or "",
        )

        has_gemini_sales = any(o.get("name") == "ChatGoogleGenerativeAI" or o.get("model") == "gemini-3.5-flash" for o in s_obs)
        has_gpt_live = any(o.get("model") == "gpt-4.1-wifi-bot" for o in s_obs)
        has_gpt_disp = any(o.get("model") == "gpt-4.1-2025-04-14" for o in s_obs)

        if has_gemini_sales and not has_gpt_live:
            live_model_family = "Gemini (gemini-3.5-flash)"
        elif has_gpt_live or has_gpt_disp:
            live_model_family = "GPT-4.1 (gpt-4.1-wifi-bot)"
        else:
            live_model_family = "Unknown / Pre-LLM Drop"

        disp_model = (
            "gemini-3.5-flash" if has_gemini_sales and not has_gpt_disp
            else ("gpt-4.1-2025-04-14" if has_gpt_disp else "None")
        )

        # Call summary & duration
        cs_out: dict[str, Any] = {}
        for o in s_obs:
            if o.get("name") == "call-summary":
                p = a29.safe_parse_obj(o.get("output"))
                if isinstance(p, dict):
                    cs_out = p
                    break

        vc_span = next((o for o in s_obs if o.get("name") == "voice-call"), None)
        duration_source = "missing"
        call_duration_s: float | None = None
        if isinstance(cs_out.get("duration_s"), (int, float)):
            call_duration_s = round(float(cs_out["duration_s"]), 2)
            duration_source = "call-summary.duration_s"
        elif vc_span is not None and isinstance(vc_span.get("latency"), (int, float)):
            call_duration_s = round(float(vc_span["latency"]), 2)
            duration_source = "voice-call.latency"
        else:
            live_ends = [
                a29.parse_ts(o.get("endTime") or o.get("startTime"))
                for o in s_obs
                if (o.get("name") or "").split(" #")[0] in a29.LIVE_VOICE_SPAN_NAMES
                or (o.get("name") or "").startswith("voice-turn")
            ]
            live_ends = [t for t in live_ends if t is not None]
            if live_times and live_ends:
                span_dur = (max(live_ends) - min(live_times)).total_seconds()
                if span_dur > 0:
                    call_duration_s = round(span_dur, 2)
                    duration_source = "live_spans_elapsed"

        end_reason = str(cs_out.get("end_reason") or "")
        by_id = {o["id"]: o for o in s_obs}

        def is_under_disp(o: dict[str, Any]) -> bool:
            cur = o
            for _ in range(8):
                pid = cur.get("parentObservationId")
                if not pid or pid not in by_id:
                    return False
                cur = by_id[pid]
                if cur.get("name") in {"disposition_agent", "wifi_disposition_agent_v4"}:
                    return True
            return False

        llm_lat_ms: list[float] = []
        llm_ttft_ms: list[float] = []
        stt_span_ms: list[float] = []
        stt_cs_ms: list[float] = []
        tts_lat_ms: list[float] = []
        tts_ttft_ms: list[float] = []
        v2v_ms: list[float] = []
        max_tts_audio_ms = 0.0

        stt_low_conf = 0
        stt_errors = 0
        tts_bargeins = 0
        tts_reasks = 0
        llm_timeouts = 0
        disp_errors = 0
        total_cost = 0.0

        for o in s_obs:
            name = str(o.get("name") or "")
            otype = str(o.get("type") or "")
            lat = o.get("latency")
            ttft = o.get("timeToFirstToken")
            smsg = str(o.get("statusMessage") or "")
            if isinstance(o.get("totalCost"), (int, float)):
                total_cost += float(o["totalCost"])
            if "interrupted (caller barge-in)" in smsg.lower():
                tts_bargeins += 1
            if "LlmFirstTokenTimeout" in smsg:
                llm_timeouts += 1
            if "STTError" in smsg:
                stt_errors += 1
            if "Node disposition_agent failed" in smsg:
                disp_errors += 1

            if name == "stt.low_confidence":
                stt_low_conf += 1
            elif name == "stt" and otype == "GENERATION":
                if isinstance(lat, (int, float)) and lat > 0:
                    stt_span_ms.append(round(lat * 1000.0, 1))
            elif name == "tts (reask)":
                tts_reasks += 1
            elif name == "tts" and otype == "GENERATION":
                if isinstance(lat, (int, float)) and lat > 0:
                    tts_lat_ms.append(round(lat * 1000.0, 1))
                if isinstance(ttft, (int, float)) and ttft > 0:
                    tts_ttft_ms.append(round(ttft * 1000.0, 1))
                out_p = a29.safe_parse_obj(o.get("output"))
                if isinstance(out_p, dict) and isinstance(out_p.get("audio_ms"), (int, float)):
                    max_tts_audio_ms = max(max_tts_audio_ms, float(out_p["audio_ms"]))
            elif name == "llm" and otype == "GENERATION":
                if isinstance(lat, (int, float)) and lat > 0:
                    llm_lat_ms.append(round(lat * 1000.0, 1))
                if isinstance(ttft, (int, float)) and ttft > 0:
                    llm_ttft_ms.append(round(ttft * 1000.0, 1))
            elif name == "ChatGoogleGenerativeAI" and otype == "GENERATION" and not is_under_disp(o):
                if isinstance(lat, (int, float)) and lat > 0:
                    llm_lat_ms.append(round(lat * 1000.0, 1))
                if isinstance(ttft, (int, float)) and ttft > 0:
                    llm_ttft_ms.append(round(ttft * 1000.0, 1))

        cs_lat = cs_out.get("latency") if isinstance(cs_out.get("latency"), dict) else {}
        if isinstance(cs_lat.get("stt_ms"), dict) and cs_lat["stt_ms"].get("p50"):
            stt_cs_ms.append(float(cs_lat["stt_ms"]["p50"]))
        if isinstance(cs_lat.get("voice_to_voice_ms"), dict) and cs_lat["voice_to_voice_ms"].get("p50"):
            v2v_ms.append(float(cs_lat["voice_to_voice_ms"]["p50"]))
        elif isinstance(cs_lat.get("model_first_audio_ms"), dict) and cs_lat["model_first_audio_ms"].get("p50"):
            v2v_ms.append(float(cs_lat["model_first_audio_ms"]["p50"]))

        # Tool extraction + per-call unique request tracking
        plans_catalog: list[dict[str, Any]] = []
        cbo_records: list[dict[str, Any]] = []
        other_tool_errors: list[str] = []
        gpp_failed_missing_circle = False
        sdc_errors = 0
        sdc_succeeded = False
        disp_submissions: list[dict[str, Any]] = []
        book_check_info: dict[str, Any] = {}
        call_tool_fps: dict[str, list[bool]] = defaultdict(list)  # fp -> list of is_err

        for o in s_obs:
            name = str(o.get("name") or "")
            otype = str(o.get("type") or "")
            if name == "book_check":
                out_p = a29.safe_parse_obj(o.get("output"))
                if isinstance(out_p, dict):
                    no = (out_p.get("node_outputs") or {}).get("book_check")
                    if isinstance(no, dict):
                        book_check_info = no
            if otype != "TOOL":
                continue

            inp = a29.safe_parse_obj(o.get("input"))
            out = a29.safe_parse_obj(o.get("output"))
            out_str = json.dumps(out, ensure_ascii=False, default=str) if isinstance(out, (dict, list)) else str(out or "")
            is_err, err_reason = is_tool_error(name, o, out, out_str)

            fp = canonical_tool_fingerprint(sid, name, o.get("input"))
            call_tool_fps[fp].append(is_err)
            global_tool_reqs[name][fp].append(
                {
                    "session_id": sid,
                    "trace_id": o.get("traceId"),
                    "model_family": live_model_family,
                    "is_err": is_err,
                    "err_reason": err_reason,
                }
            )

            if name in {"get_prospective_plans", "get_prospective_plan_details"}:
                if isinstance(out, dict):
                    plans_catalog.extend(out.get("availablePlans") or [])
                if "circleid is required" in out_str.lower():
                    gpp_failed_missing_circle = True
                elif is_err:
                    other_tool_errors.append(f"{name} error: {err_reason[:80]}")

            elif name == "create_booking_order":
                in_post_call = is_under_disp(o)
                inner = a29.safe_parse_obj(out.get("content")) if isinstance(out, dict) and "content" in out else out
                success = False
                order_id = ""
                payment_amount = ""
                whatsapp_send = None
                if isinstance(inner, dict):
                    success = str(inner.get("status") or "").upper() == "SUCCESS"
                    order_id = str(inner.get("orderId") or "")
                    payment_amount = str(inner.get("paymentAmount") or "")
                    whatsapp_send = inner.get("whatsappSend")
                if success:
                    if payment_amount in {"5000.0", "5000"}:
                        cbo_payment_5000_raw_count += 1
                        cbo_payment_5000_sessions.add(sid)
                    else:
                        cbo_other_amounts[payment_amount or "<empty>"] += 1
                cbo_records.append(
                    {
                        "trace_id": o.get("traceId"),
                        "in_post_call": in_post_call,
                        "success": success,
                        "order_id": order_id,
                        "payment_amount": payment_amount,
                        "whatsapp_send": whatsapp_send,
                        "error": err_reason,
                    }
                )
            elif name == "submit_disposition_code":
                if isinstance(inp, dict):
                    disp_submissions.append(inp)
                if is_err:
                    sdc_errors += 1
                else:
                    sdc_succeeded = True
            elif is_err:
                other_tool_errors.append(f"{name} error: {err_reason[:80]}")

        uniq_tool_total = len(call_tool_fps)
        uniq_tool_succeeded = sum(1 for errs in call_tool_fps.values() if any(not e for e in errs))
        uniq_tool_failed = uniq_tool_total - uniq_tool_succeeded

        last_disp = disp_submissions[-1] if disp_submissions else {}
        disp_code = str(last_disp.get("disposition_code") or "")
        disp_remarks = str(last_disp.get("remarks") or "")

        turns = a29.extract_transcript(s_obs)
        user_turns = [t["text"] for t in turns if t["role"] == "user"]
        bot_turns = [t["text"] for t in turns if t["role"] == "bot"]

        booking_triggered = len(cbo_records) > 0
        booking_success = any(c["success"] for c in cbo_records)
        bot_claimed_link_sent = any(a29.RE_BOT_CLAIMED_LINK_SENT.search(bt) for bt in bot_turns)

        outcome, agreed_flag, secondary_tags = a29.classify_outcome(
            turns=turns,
            booking_success=booking_success,
            booking_triggered=booking_triggered,
            bot_claimed_link_sent=bot_claimed_link_sent,
            book_check_info=book_check_info,
            disp_code=disp_code,
            call_duration_s=call_duration_s,
        )

        misbehaviors = a29.detect_misbehaviors(
            turns=turns,
            cbo_records=cbo_records,
            book_check_info=book_check_info,
            gpp_failed_missing_circle=gpp_failed_missing_circle,
            sdc_errors=sdc_errors,
            sdc_succeeded=sdc_succeeded,
            other_tool_errors=other_tool_errors,
            plans_catalog=plans_catalog,
            stt_low_conf_count=stt_low_conf,
            stt_errors=stt_errors,
            tts_bargeins=tts_bargeins,
            tts_reasks=tts_reasks,
            llm_timeouts=llm_timeouts,
            disp_errors=disp_errors,
            llm_latencies_ms=llm_lat_ms,
            v2v_latencies_ms=v2v_ms,
            max_tts_audio_ms=max_tts_audio_ms,
            booking_success=booking_success,
            bot_claimed_link_sent=bot_claimed_link_sent,
            call_duration_s=call_duration_s,
            end_reason=end_reason,
        )
        in_call_flags = [
            item for items in misbehaviors.values() for item in items if not item.startswith("submit_disposition_code 400")
        ]
        all_flags = [item for items in misbehaviors.values() for item in items]

        # Hit / Miss tags per call
        hit_miss_tags: list[str] = []
        if booking_success and all(c["success"] for c in cbo_records) and sdc_errors == 0:
            hit_miss_tags.append("HIT: Clean Conversion")
        elif booking_success:
            hit_miss_tags.append("HIT: Converted (with minor friction)")
        if outcome == "Customer Declined to Talk / Not Interested / DND" and not misbehaviors["3_poor_query_or_objection_handling"]:
            hit_miss_tags.append("HIT: Clean Polite Exit")
        if outcome == "Agreed for Connection – Link Failed / Not Triggered":
            hit_miss_tags.append("MISS: Revenue Leakage")
        if bot_claimed_link_sent and not booking_success:
            hit_miss_tags.append("MISS: Hallucinated Link")
        if sdc_errors > 0:
            hit_miss_tags.append("MISS: CRM 400 Sync Fail")
        if gpp_failed_missing_circle:
            hit_miss_tags.append("MISS: Missing circleId")
        if misbehaviors["4_conversation_flow_voice_ux"]:
            hit_miss_tags.append("MISS: Voice UX Friction")

        if booking_success:
            booking_link_status = "Sent (Tool Confirmed)"
        elif booking_triggered:
            booking_link_status = "Triggered – Failed"
        elif bot_claimed_link_sent:
            booking_link_status = "Bot Claimed Sent – Tool Not Triggered"
        elif agreed_flag:
            booking_link_status = "Customer Agreed – Tool Not Triggered"
        else:
            booking_link_status = "Not Triggered"

        is_non_human = outcome in {"Voicemail / Answering Machine / IVR", "No Speech / Silent / Unreachable"}
        is_connected = not is_non_human
        is_engaged = is_connected and len(user_turns) >= 2 and (call_duration_s or 0) >= 15.0

        first_user = a29.anonymize_text(user_turns[0][:80]) if user_turns else "(no user speech)"
        summary_str = a29.anonymize_text(disp_remarks) if disp_remarks else f"{outcome}; first user utterance: {first_user}"

        calls_out.append(
            {
                "session_id": sid,
                "trace_id": primary_trace,
                "timestamp_utc": call_start_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
                "timestamp_ist": call_start_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
                "date_ist": call_start_ist.strftime("%Y-%m-%d"),
                "hour_ist": call_start_ist.hour,
                "duration_seconds": call_duration_s,
                "duration_source": duration_source,
                "duration_bucket": a29.duration_bucket(call_duration_s),
                "live_model_family": live_model_family,
                "disposition_model": disp_model,
                "user_turns": len(user_turns),
                "bot_turns": len(bot_turns),
                "is_connected_human": is_connected,
                "is_engaged": is_engaged,
                "outcome": outcome,
                "secondary_tags": "; ".join(secondary_tags),
                "agreed": agreed_flag,
                "booking_link_triggered": booking_triggered,
                "booking_link_sent_confirmed": booking_success,
                "bot_claimed_link_sent": bot_claimed_link_sent,
                "booking_link_status": booking_link_status,
                "cbo_attempts": len(cbo_records),
                "cbo_failures": sum(1 for c in cbo_records if not c["success"]),
                "cbo_records": cbo_records,
                "gpp_failed_missing_circle": gpp_failed_missing_circle,
                "sdc_errors": sdc_errors,
                "sdc_succeeded": sdc_succeeded,
                "unique_tool_total": uniq_tool_total,
                "unique_tool_succeeded": uniq_tool_succeeded,
                "unique_tool_failed": uniq_tool_failed,
                "airtel_disp_code": disp_code,
                "p50_llm_ms": a29.percentile(llm_lat_ms, 50),
                "p95_llm_ms": a29.percentile(llm_lat_ms, 95),
                "p50_ttft_ms": a29.percentile(llm_ttft_ms, 50),
                "llm_latencies_ms": llm_lat_ms,
                "llm_ttft_ms": llm_ttft_ms,
                "stt_cs_ms": stt_cs_ms,
                "stt_span_ms": stt_span_ms,
                "tts_lat_ms": tts_lat_ms,
                "tts_ttft_ms": tts_ttft_ms,
                "v2v_ms": v2v_ms,
                "stt_low_conf_count": stt_low_conf,
                "stt_errors": stt_errors,
                "tts_bargeins": tts_bargeins,
                "tts_reasks": tts_reasks,
                "llm_timeouts": llm_timeouts,
                "disp_errors": disp_errors,
                "total_cost_usd": round(total_cost, 6),
                "misbehaviors_by_cat": misbehaviors,
                "has_in_call_misbehavior": len(in_call_flags) > 0,
                "has_any_misbehavior": len(all_flags) > 0,
                "misbehavior_flags": "; ".join(all_flags),
                "hit_miss_tags": "; ".join(hit_miss_tags),
                "outage_window_flag": "",  # populated after hourly anomaly detection
                "summary": summary_str,
                "transcript_anonymized": [{"role": t["role"], "text": a29.anonymize_text(t["text"])} for t in turns],
            }
        )

    calls_out.sort(key=lambda c: c["timestamp_ist"])

    # --- Build Hourly Trends & Automated Outage / Spike Detection ---
    by_hour: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for c in calls_out:
        by_hour[c["hour_ist"]].append(c)

    # Compute active-hour baselines (hours with >= 10 calls)
    active_hours = [h for h, grp in sorted(by_hour.items()) if len(grp) >= 10]
    active_calls = [c for h in active_hours for c in by_hour[h]]
    base_lt10_pct = (sum(1 for c in active_calls if (c["duration_seconds"] or 0) < 10) / len(active_calls) * 100.0) if active_calls else 0.0
    base_uniq_tool_req = sum(c["unique_tool_total"] for c in active_calls)
    base_uniq_tool_fail = sum(c["unique_tool_failed"] for c in active_calls)
    base_tool_fail_pct = (base_uniq_tool_fail / base_uniq_tool_req * 100.0) if base_uniq_tool_req else 0.0
    base_cbo_trig = sum(1 for c in active_calls if c["booking_link_triggered"])
    base_cbo_fail = sum(1 for c in active_calls if c["booking_link_triggered"] and not c["booking_link_sent_confirmed"])
    base_cbo_fail_pct = (base_cbo_fail / base_cbo_trig * 100.0) if base_cbo_trig else 0.0
    all_active_llm = [x for c in active_calls for x in c["llm_latencies_ms"]]
    base_p95_llm = a29.percentile(all_active_llm, 95) or 2600.0

    hourly_rows: list[dict[str, Any]] = []
    anomalous_hours: dict[int, str] = {}
    outage_incidents: list[dict[str, Any]] = []

    min_active_hr = min(active_hours) if active_hours else 9
    max_active_hr = max(active_hours) if active_hours else 16

    for hr in range(args.start_hour_ist, args.end_hour_ist):
        grp = by_hour.get(hr, [])
        h_ist_start = day_ist.replace(hour=hr, minute=0, second=0)
        h_ist_end = h_ist_start + timedelta(hours=1)
        utc_win = f"{h_ist_start.astimezone(timezone.utc).strftime('%H:%M')}–{h_ist_end.astimezone(timezone.utc).strftime('%H:%M UTC')}"

        n = len(grp)
        conn = sum(1 for c in grp if c["is_connected_human"])
        lt10 = sum(1 for c in grp if (c["duration_seconds"] or 0) < 10)
        silent = sum(1 for c in grp if c["outcome"] == "No Speech / Silent / Unreachable")
        ag = sum(1 for c in grp if c["agreed"])
        sent = sum(1 for c in grp if c["booking_link_sent_confirmed"])
        cbo_t = sum(1 for c in grp if c["booking_link_triggered"])
        cbo_f = sum(1 for c in grp if c["booking_link_triggered"] and not c["booking_link_sent_confirmed"])
        ut_tot = sum(c["unique_tool_total"] for c in grp)
        ut_fail = sum(c["unique_tool_failed"] for c in grp)
        sdc_f = sum(1 for c in grp if c["sdc_errors"] > 0)
        gpp_f = sum(1 for c in grp if c["gpp_failed_missing_circle"])
        stt_e = sum(c["stt_errors"] for c in grp)
        llm_to = sum(c["llm_timeouts"] for c in grp)
        disp_e = sum(c["disp_errors"] for c in grp)

        h_llm = [x for c in grp for x in c["llm_latencies_ms"]]
        h_v2v = [x for c in grp for x in c["v2v_ms"]]
        p50_llm = a29.percentile(h_llm, 50)
        p95_llm = a29.percentile(h_llm, 95)
        p50_v2v = a29.percentile(h_v2v, 50)
        p95_v2v = a29.percentile(h_v2v, 95)

        lt10_pct = round(lt10 / n * 100, 1) if n else 0.0
        silent_pct = round(silent / n * 100, 1) if n else 0.0
        conv_tot_pct = round(sent / n * 100, 1) if n else 0.0
        conv_conn_pct = round(sent / conn * 100, 1) if conn else 0.0
        ut_fail_pct = round(ut_fail / ut_tot * 100, 1) if ut_tot else 0.0
        cbo_fail_pct = round(cbo_f / cbo_t * 100, 1) if cbo_t else 0.0
        sdc_fail_pct = round(sdc_f / n * 100, 1) if n else 0.0

        reasons: list[str] = []
        if min_active_hr < hr < max_active_hr and n == 0:
            reasons.append("Zero-call gap during operating hours")
        if n >= 10:
            if ut_fail_pct > max(10.0, 2.0 * base_tool_fail_pct):
                reasons.append(f"High unique tool failure rate ({ut_fail_pct}%)")
            if cbo_t >= 5 and cbo_fail_pct >= max(25.0, 1.5 * base_cbo_fail_pct):
                reasons.append(f"Booking API failure spike ({cbo_f}/{cbo_t} = {cbo_fail_pct}%)")
            if sdc_fail_pct >= 45.0:
                reasons.append(f"Elevated CRM 400 disposition failure ({sdc_f}/{n} = {sdc_fail_pct}%)")
            if lt10_pct >= max(48.0, 1.4 * base_lt10_pct):
                reasons.append(f"High <10s drop-off spike ({lt10_pct}%)")
            if p95_llm and p95_llm > 1.5 * base_p95_llm:
                reasons.append(f"P95 LLM latency spike ({p95_llm}ms)")
            if conn >= 30 and conv_conn_pct < 3.5:
                reasons.append(f"Conversion collapse ({conv_conn_pct}% connected)")

        anom_flag = bool(reasons)
        if anom_flag:
            anomalous_hours[hr] = "; ".join(reasons)
            sample_traces = [
                c["trace_id"]
                for c in grp
                if (c["booking_link_triggered"] and not c["booking_link_sent_confirmed"]) or c["sdc_errors"] > 0 or c["llm_timeouts"] > 0
            ][:3]
            outage_incidents.append(
                {
                    "hour_ist": f"{hr:02d}:00–{hr+1:02d}:00 IST",
                    "window_utc": utc_win,
                    "impacted_calls": n,
                    "agreed_calls": ag,
                    "booking_sent": sent,
                    "lost_bookings": ag - sent,
                    "cbo_failed": cbo_f,
                    "cbo_triggered": cbo_t,
                    "crm_400_failed": sdc_f,
                    "gpp_missing_circle": gpp_f,
                    "reasons": reasons,
                    "sample_trace_ids": sample_traces,
                }
            )

        hourly_rows.append(
            {
                "date_ist": args.date,
                "hour_ist": f"{hr:02d}:00–{hr+1:02d}:00",
                "utc_window": utc_win,
                "total_calls": n,
                "connected_human_calls": conn,
                "dropoff_lt10s_count": lt10,
                "dropoff_lt10s_pct": lt10_pct,
                "silent_pct": silent_pct,
                "agreed_count": ag,
                "booking_link_sent": sent,
                "conversion_total_pct": conv_tot_pct,
                "conversion_connected_pct": conv_conn_pct,
                "cbo_triggered": cbo_t,
                "cbo_failed": cbo_f,
                "cbo_failure_pct": cbo_fail_pct,
                "unique_tool_requests": ut_tot,
                "unique_tool_failures": ut_fail,
                "unique_tool_failure_pct": ut_fail_pct,
                "crm_400_failed_calls": sdc_f,
                "gpp_missing_circle_calls": gpp_f,
                "stt_errors": stt_e,
                "llm_timeouts": llm_to,
                "disp_errors": disp_e,
                "p50_llm_ms": p50_llm or "",
                "p95_llm_ms": p95_llm or "",
                "p50_v2v_ms": p50_v2v or "",
                "p95_v2v_ms": p95_v2v or "",
                "anomaly_flag": "YES" if anom_flag else "NO",
                "anomaly_reasons": "; ".join(reasons),
            }
        )

    # Stamp outage_window_flag onto each call row
    for c in calls_out:
        if c["hour_ist"] in anomalous_hours:
            c["outage_window_flag"] = f"{c['hour_ist']:02d}:00–{c['hour_ist']+1:02d}:00 IST ({anomalous_hours[c['hour_ist']]})"

    # Write hourly_trends.csv
    hourly_csv = out_dir / "hourly_trends.csv"
    with hourly_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(hourly_rows[0].keys()))
        w.writeheader()
        w.writerows(hourly_rows)

    # Write calls_analyzed.csv
    calls_csv = out_dir / "calls_analyzed.csv"
    call_csv_fields = [
        "session_id",
        "trace_id",
        "timestamp_utc",
        "timestamp_ist",
        "date_ist",
        "hour_ist",
        "duration_seconds",
        "duration_source",
        "duration_bucket",
        "live_model_family",
        "disposition_model",
        "user_turns",
        "bot_turns",
        "is_connected_human",
        "is_engaged",
        "outcome",
        "secondary_tags",
        "agreed",
        "booking_link_triggered",
        "booking_link_sent_confirmed",
        "bot_claimed_link_sent",
        "booking_link_status",
        "cbo_attempts",
        "cbo_failures",
        "unique_tool_total",
        "unique_tool_succeeded",
        "unique_tool_failed",
        "gpp_failed_missing_circle",
        "sdc_errors",
        "sdc_succeeded",
        "airtel_disp_code",
        "p50_llm_ms",
        "p95_llm_ms",
        "p50_ttft_ms",
        "stt_low_conf_count",
        "tts_bargeins",
        "tts_reasks",
        "llm_timeouts",
        "stt_errors",
        "disp_errors",
        "has_in_call_misbehavior",
        "has_any_misbehavior",
        "misbehavior_flags",
        "hit_miss_tags",
        "outage_window_flag",
        "summary",
    ]
    with calls_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=call_csv_fields, extrasaction="ignore")
        w.writeheader()
        for row in calls_out:
            w.writerow(row)

    # --- Tool Reliability Table (both fingerprint-deduplicated & session-deduplicated) ---
    tool_table: list[dict[str, Any]] = []
    for tname, fp_map in sorted(global_tool_reqs.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        raw_total = sum(len(v) for v in fp_map.values())
        raw_ok = sum(1 for v in fp_map.values() for x in v if not x["is_err"])
        raw_err = raw_total - raw_ok
        uniq_fp = len(fp_map)
        uniq_fp_first = sum(1 for v in fp_map.values() if all(not x["is_err"] for x in v))
        uniq_fp_retry = sum(1 for v in fp_map.values() if any(not x["is_err"] for x in v) and any(x["is_err"] for x in v))
        uniq_fp_ok = uniq_fp_first + uniq_fp_retry
        uniq_fp_fail = sum(1 for v in fp_map.values() if all(x["is_err"] for x in v))

        # Also per-call (sessionId) dedup
        sess_map: dict[str, list[bool]] = defaultdict(list)
        err_counter: Counter[str] = Counter()
        for lst in fp_map.values():
            for x in lst:
                sess_map[x["session_id"]].append(x["is_err"])
                if x["is_err"] and x["err_reason"]:
                    err_counter[x["err_reason"][:100]] += 1
        uniq_sess = len(sess_map)
        uniq_sess_ok = sum(1 for errs in sess_map.values() if any(not e for e in errs))
        uniq_sess_retry = sum(1 for errs in sess_map.values() if any(not e for e in errs) and any(e for e in errs))
        uniq_sess_fail = uniq_sess - uniq_sess_ok

        tool_table.append(
            {
                "tool": tname,
                "raw_invocations": raw_total,
                "raw_ok": raw_ok,
                "raw_err": raw_err,
                "unique_requests_fp": uniq_fp,
                "unique_fp_succeeded": uniq_fp_ok,
                "unique_fp_first_try": uniq_fp_first,
                "unique_fp_retry_recovered": uniq_fp_retry,
                "unique_fp_failed": uniq_fp_fail,
                "unique_fp_success_pct": round(uniq_fp_ok / uniq_fp * 100, 1) if uniq_fp else 0.0,
                "unique_calls_sess": uniq_sess,
                "unique_sess_succeeded": uniq_sess_ok,
                "unique_sess_retry_recovered": uniq_sess_retry,
                "unique_sess_failed": uniq_sess_fail,
                "unique_sess_success_pct": round(uniq_sess_ok / uniq_sess * 100, 1) if uniq_sess else 0.0,
                "top_errors": err_counter.most_common(3),
            }
        )

    # --- Model Comparison (with raw & unique tool failure rates + model-specific hits/misses) ---
    model_comp: dict[str, Any] = {}
    for fam in ["GPT-4.1 (gpt-4.1-wifi-bot)", "Gemini (gemini-3.5-flash)"]:
        grp = [c for c in calls_out if c["live_model_family"] == fam]
        if not grp:
            continue
        all_llm = [x for c in grp for x in c["llm_latencies_ms"]]
        all_ttft = [x for c in grp for x in c["llm_ttft_ms"]]
        all_stt = [x for c in grp for x in (c["stt_cs_ms"] or c["stt_span_ms"])]
        all_tts = [x for c in grp for x in c["tts_lat_ms"]]
        all_tts_ttft = [x for c in grp for x in c["tts_ttft_ms"]]
        c_human = sum(1 for c in grp if c["is_connected_human"])
        c_ag = sum(1 for c in grp if c["agreed"])
        c_sent = sum(1 for c in grp if c["booking_link_sent_confirmed"])
        c_trig = sum(1 for c in grp if c["booking_link_triggered"])
        c_cbo_f = sum(1 for c in grp if c["booking_link_triggered"] and not c["booking_link_sent_confirmed"])
        c_halluc = sum(1 for c in grp if c["bot_claimed_link_sent"] and not c["booking_link_sent_confirmed"])
        c_gpp = sum(1 for c in grp if c["gpp_failed_missing_circle"])
        c_sdc = sum(1 for c in grp if c["sdc_errors"] > 0)
        c_long = sum(1 for c in grp if any("Unnaturally long" in f for f in c["misbehaviors_by_cat"]["4_conversation_flow_voice_ux"]))
        c_barge = sum(1 for c in grp if any("Frequent caller barge-ins" in f for f in c["misbehaviors_by_cat"]["4_conversation_flow_voice_ux"]))
        c_loop = sum(1 for c in grp if any("Repeated identical" in f for f in c["misbehaviors_by_cat"]["3_poor_query_or_objection_handling"]))
        c_low_stt = sum(1 for c in grp if c["stt_low_conf_count"] > 0)
        c_llm_to = sum(1 for c in grp if c["llm_timeouts"] > 0)
        c_stt_err = sum(1 for c in grp if c["stt_errors"] > 0)
        ut_req = sum(c["unique_tool_total"] for c in grp)
        ut_fail = sum(c["unique_tool_failed"] for c in grp)

        # Raw tool totals for this model family
        raw_t = sum(len(v) for fp_map in global_tool_reqs.values() for v in fp_map.values() if v and v[0]["model_family"] == fam)
        raw_e = sum(1 for fp_map in global_tool_reqs.values() for v in fp_map.values() for x in v if x["model_family"] == fam and x["is_err"])

        # Top clean hits & notable misses trace_ids for this model
        clean_hits = [
            c["trace_id"] for c in grp if c["booking_link_sent_confirmed"] and c["cbo_failures"] == 0 and c["sdc_errors"] == 0
        ][:3]
        notable_misses = [
            c["trace_id"]
            for c in grp
            if (c["booking_link_triggered"] and not c["booking_link_sent_confirmed"])
            or (c["bot_claimed_link_sent"] and not c["booking_link_sent_confirmed"])
            or c["cbo_failures"] >= 5
        ][:3]

        model_comp[fam] = {
            "calls": len(grp),
            "connected_human": c_human,
            "llm_turns_logged": len(all_llm),
            "p50_llm_ms": a29.percentile(all_llm, 50),
            "p95_llm_ms": a29.percentile(all_llm, 95),
            "p50_ttft_ms": a29.percentile(all_ttft, 50),
            "p95_ttft_ms": a29.percentile(all_ttft, 95),
            "p50_stt_ms": a29.percentile(all_stt, 50),
            "p95_stt_ms": a29.percentile(all_stt, 95),
            "p50_tts_ms": a29.percentile(all_tts, 50),
            "p95_tts_ms": a29.percentile(all_tts, 95),
            "p50_tts_ttft_ms": a29.percentile(all_tts_ttft, 50),
            "raw_tool_invocations": raw_t,
            "raw_tool_errors": raw_e,
            "raw_tool_failure_rate_pct": round(raw_e / raw_t * 100, 1) if raw_t else 0.0,
            "unique_tool_requests": ut_req,
            "unique_tool_failures": ut_fail,
            "unique_tool_failure_rate_pct": round(ut_fail / ut_req * 100, 1) if ut_req else 0.0,
            "in_call_misbehavior_calls": sum(1 for c in grp if c["has_in_call_misbehavior"]),
            "in_call_misbehavior_pct": round(sum(1 for c in grp if c["has_in_call_misbehavior"]) / len(grp) * 100, 1),
            "any_misbehavior_calls": sum(1 for c in grp if c["has_any_misbehavior"]),
            "any_misbehavior_pct": round(sum(1 for c in grp if c["has_any_misbehavior"]) / len(grp) * 100, 1),
            "agreed_calls": c_ag,
            "agreed_total_pct": round(c_ag / len(grp) * 100, 1),
            "agreed_connected_pct": round(c_ag / c_human * 100, 1) if c_human else 0.0,
            "booking_triggered": c_trig,
            "booking_sent": c_sent,
            "booking_failed": c_cbo_f,
            "conversion_total_pct": round(c_sent / len(grp) * 100, 1),
            "conversion_connected_pct": round(c_sent / c_human * 100, 1) if c_human else 0.0,
            "crm_400_failed_calls": c_sdc,
            "crm_400_failed_pct": round(c_sdc / len(grp) * 100, 1),
            "gpp_missing_circle_calls": c_gpp,
            "hallucinated_link_calls": c_halluc,
            "long_turn_calls": c_long,
            "barge_in_calls": c_barge,
            "looping_calls": c_loop,
            "low_conf_stt_calls": c_low_stt,
            "llm_timeout_calls": c_llm_to,
            "stt_error_calls": c_stt_err,
            "sample_hit_traces": clean_hits,
            "sample_miss_traces": notable_misses,
        }

    # --- Detached v3 Scores ---
    win_scores: dict[str, list[float]] = defaultdict(list)
    for s in scores:
        ts = a29.parse_ts(s.get("timestamp"))
        if ts and win_start_utc <= ts < win_end_utc and isinstance(s.get("value"), (int, float)):
            win_scores[str(s.get("name"))].append(float(s["value"]))
    score_stats = {
        k: {"n": len(v), "p50": a29.percentile(v, 50), "p95": a29.percentile(v, 95), "max": round(max(v), 1)}
        for k, v in sorted(win_scores.items())
    }

    # --- Funnel, Buckets, Outcomes, Misbehavior Summary ---
    total = len(calls_out)
    connected = sum(1 for c in calls_out if c["is_connected_human"])
    engaged = sum(1 for c in calls_out if c["is_engaged"])
    agreed = sum(1 for c in calls_out if c["agreed"])
    cbo_trig = sum(1 for c in calls_out if c["booking_link_triggered"])
    cbo_sent = sum(1 for c in calls_out if c["booking_link_sent_confirmed"])
    claimed_tot = sum(1 for c in calls_out if c["bot_claimed_link_sent"])
    claimed_no_ok = sum(1 for c in calls_out if c["bot_claimed_link_sent"] and not c["booking_link_sent_confirmed"])
    crm_mislabeled_bookings = sum(1 for c in calls_out if c["booking_link_sent_confirmed"] and c["airtel_disp_code"] != "DISP_CONV_PAYTRIG")

    bucket_order = ["Missing / 0s", "< 10 secs", "10–15 secs", "15–30 secs", "30–60 secs", "60–120 secs", "> 120 secs"]
    buckets = []
    for b in bucket_order:
        grp = [c for c in calls_out if c["duration_bucket"] == b]
        if b == "Missing / 0s" and not grp:
            continue
        ag_b = sum(1 for c in grp if c["agreed"])
        top_exit = Counter(c["outcome"] for c in grp).most_common(1)[0][0] if grp else "N/A"
        buckets.append(
            {
                "bucket": b,
                "count": len(grp),
                "pct_total": round(len(grp) / total * 100, 1) if total else 0.0,
                "agreed": ag_b,
                "pct_agreed": round(ag_b / len(grp) * 100, 1) if grp else 0.0,
                "top_exit_reason": top_exit,
            }
        )

    outcome_order = [
        "Agreed for Connection – Booking Link Sent",
        "Agreed for Connection – Link Failed / Not Triggered",
        "Callback Requested / Follow-up Needed",
        "Customer Declined to Talk / Not Interested / DND",
        "Voicemail / Answering Machine / IVR",
        "Placed on Hold / Call Waiting",
        "No Speech / Silent / Unreachable",
        "Drop-off / Hung Up Mid-Conversation",
        "Other / Unclear",
    ]
    outcomes = {k: sum(1 for c in calls_out if c["outcome"] == k) for k in outcome_order}
    declined_sub = {
        "explicit_dnd_stop_calling": sum(1 for c in calls_out if "DND / Stop Calling" in c["secondary_tags"]),
        "said_busy_or_callback": sum(1 for c in calls_out if "Busy / Callback Requested" in c["secondary_tags"]),
        "declined_or_not_interested": sum(1 for c in calls_out if "Declined / Not Interested" in c["secondary_tags"]),
    }

    mis_summary: dict[str, Any] = {}
    for cat in [
        "1_tool_call_failures",
        "2_incorrect_or_hallucinated",
        "3_poor_query_or_objection_handling",
        "4_conversation_flow_voice_ux",
        "5_stt_tts_model_issues",
    ]:
        aff = [c for c in calls_out if c["misbehaviors_by_cat"][cat]]
        sub_c: Counter[str] = Counter()
        for c in aff:
            for item in c["misbehaviors_by_cat"][cat]:
                sub_c[re.sub(r"\([^)]*\)", "", item).strip()] += 1
        mis_summary[cat] = {
            "affected_calls": len(aff),
            "pct_calls": round(len(aff) / total * 100, 1) if total else 0.0,
            "breakdown": dict(sub_c.most_common(10)),
        }

    # Gather real anonymized examples for report
    halluc_examples = [
        {"trace_id": c["trace_id"], "session_id": c["session_id"], "model": c["live_model_family"], "dur": c["duration_seconds"], "cbo": f"{c['cbo_attempts']}/{c['cbo_failures']}", "ist": c["timestamp_ist"]}
        for c in calls_out
        if c["bot_claimed_link_sent"] and not c["booking_link_sent_confirmed"]
    ]
    missed_examples = [
        {"trace_id": c["trace_id"], "session_id": c["session_id"], "model": c["live_model_family"], "dur": c["duration_seconds"], "cbo": f"{c['cbo_attempts']}/{c['cbo_failures']}", "ist": c["timestamp_ist"], "last_user": [t["text"][:110] for t in c["transcript_anonymized"] if t["role"] == "user"][-2:]}
        for c in calls_out
        if c["outcome"] == "Agreed for Connection – Link Failed / Not Triggered"
    ][:8]

    full_summary = {
        "window_ist": f"{win_start_ist.strftime('%Y-%m-%d %H:%M:%S IST')} to {win_end_ist.strftime('%H:%M:%S IST')}",
        "window_utc": f"{win_start_utc.strftime('%Y-%m-%d %H:%M UTC')} to {win_end_utc.strftime('%Y-%m-%d %H:%M UTC')}",
        "total_observations_raw": len(obs),
        "total_scores_raw": len(scores),
        "excluded_outside_window_sessions": excluded_outside,
        "orphan_observations": orphan_obs,
        "payment_5000_audit": {
            "raw_cbo_invocations_with_5000": cbo_payment_5000_raw_count,
            "unique_sessions_with_5000": len(cbo_payment_5000_sessions),
            "other_successful_payment_amounts": dict(cbo_other_amounts),
        },
        "funnel": {
            "total_unique_calls": total,
            "connected_human_calls": connected,
            "non_human_or_silent_calls": total - connected,
            "engaged_calls": engaged,
            "immediate_dropoffs_lt15s": sum(1 for c in calls_out if (c["duration_seconds"] or 0) < 15),
            "dropoff_lt10s": sum(1 for c in calls_out if (c["duration_seconds"] or 0) < 10),
            "agreed_calls": agreed,
            "booking_tool_triggered": cbo_trig,
            "booking_tool_sent_confirmed": cbo_sent,
            "bot_verbally_claimed_link_sent": claimed_tot,
            "bot_claimed_link_without_tool_success": claimed_no_ok,
            "crm_mislabeled_confirmed_bookings": crm_mislabeled_bookings,
            "conversion_total_pct": round(cbo_sent / total * 100, 2) if total else 0.0,
            "conversion_connected_pct": round(cbo_sent / connected * 100, 2) if connected else 0.0,
            "agreement_total_pct": round(agreed / total * 100, 2) if total else 0.0,
            "agreement_connected_pct": round(agreed / connected * 100, 2) if connected else 0.0,
        },
        "duration_sources": dict(Counter(c["duration_source"] for c in calls_out)),
        "duration_buckets": buckets,
        "outcomes": outcomes,
        "declined_subcounts": declined_sub,
        "tool_reliability": tool_table,
        "misbehavior_summary": mis_summary,
        "calls_with_in_call_misbehavior": sum(1 for c in calls_out if c["has_in_call_misbehavior"]),
        "calls_with_any_misbehavior": sum(1 for c in calls_out if c["has_any_misbehavior"]),
        "model_comparison": model_comp,
        "detached_v3_scores": score_stats,
        "hourly_trends": hourly_rows,
        "outage_incidents": outage_incidents,
        "total_cost_logged_usd": round(sum(c["total_cost_usd"] for c in calls_out), 4),
        "hallucinated_link_examples": halluc_examples,
        "missed_conversion_examples": missed_examples,
    }

    (data_dir / "full_spec_summary.json").write_text(json.dumps(full_summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {calls_csv} ({total} rows)")
    print(f"Wrote {hourly_csv} ({len(hourly_rows)} rows)")
    print(f"Wrote {data_dir / 'full_spec_summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
