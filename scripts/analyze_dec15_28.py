"""Full 14-day (15-Dec to 28-Dec-2026 IST) Voice AI Analytics & Day-Wise Comparison Engine.

Processes each day's extracted Langfuse observations cleanly with exact session deduplication,
consistent outcome/misbehavior/quality classification, tool fingerprinting, circle attribution,
model comparison, STT/pipeline version tracking, and day-wise outage/anomaly detection.

Outputs:
  - reports/2026-12-15_to_28/daily_trends.csv
  - reports/2026-12-15_to_28/circle_performance_14d.csv
  - reports/2026-12-15_to_28/calls_analyzed_14d.csv
  - data/2026-12-15_to_28/summary_14d.json
"""

from __future__ import annotations

import csv
import hashlib
import json
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_29dec as a29
from analyze_full_spec import canonical_tool_fingerprint, is_tool_error

IST = timezone(timedelta(hours=5, minutes=30))
DAYS_DIR = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-15_to_28/days")
OUT_DATA = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-15_to_28")
OUT_REPORTS = Path("/Users/B0049593/voice-bot-langfuse-insights/reports/2026-12-15_to_28")


def has_flag(flags_str: str, substr: str) -> bool:
    return substr.lower() in flags_str.lower()


def _unwrap_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, dict):
        return str(val.get("text") or val.get("message") or val.get("content") or "").strip()
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("{"):
            p = a29.safe_parse_obj(s)
            if isinstance(p, dict):
                return str(p.get("text") or p.get("message") or p.get("content") or "").strip()
        return s
    return str(val).strip()


def extract_turns_from_stt_tts(s_obs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for o in sorted(s_obs, key=lambda x: x.get("startTime") or ""):
        name = str(o.get("name") or "")
        if name == "stt":
            txt = " ".join(_unwrap_text(o.get("output")).split()).strip()
            if txt and txt.lower() not in a29.CONTROL_TOKENS:
                turns.append({"role": "user", "text": txt})
        elif name in {"tts", "tts (reask)"}:
            txt = " ".join(_unwrap_text(o.get("input")).split()).strip()
            if txt and not a29._is_post_call_disposition_text(txt):
                # Avoid consecutive duplicate from merged tts span/gen with identical text
                if turns and turns[-1]["role"] == "bot" and turns[-1]["text"] == txt:
                    continue
                turns.append({"role": "bot", "text": txt})
    return turns


def analyze_day(date_str: str, seen_sessions: set[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    obs_path = DAYS_DIR / date_str / "observations.jsonl"
    day_ist = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=IST)
    win_start_utc = day_ist.astimezone(timezone.utc)
    win_end_utc = (day_ist + timedelta(days=1)).astimezone(timezone.utc)

    by_sess: dict[str, list[dict[str, Any]]] = defaultdict(list)
    trace_to_sess: dict[str, str] = {}
    raw_obs: list[dict[str, Any]] = []
    with obs_path.open("r", encoding="utf-8") as f:
        for line in f:
            o = json.loads(line)
            raw_obs.append(o)
            if o.get("traceId") and o.get("sessionId"):
                trace_to_sess[o["traceId"]] = o["sessionId"]

    for o in raw_obs:
        sid = o.get("sessionId") or trace_to_sess.get(o.get("traceId") or "", "")
        if sid:
            by_sess[sid].append(o)
    del raw_obs

    day_calls: list[dict[str, Any]] = []
    day_tool_reqs: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    p5000_raw = 0
    p5000_sess: set[str] = set()
    other_amounts: Counter[str] = Counter()
    stt_models_day: Counter[str] = Counter()
    llm_models_day: Counter[str] = Counter()
    pipeline_ver_day: Counter[str] = Counter()

    for sid, s_obs in by_sess.items():
        if sid in seen_sessions:
            continue
        s_obs.sort(key=lambda x: x.get("startTime") or "")
        live_times = [
            a29.parse_ts(o.get("startTime"))
            for o in s_obs
            if (o.get("name") or "").split(" #")[0] in a29.LIVE_VOICE_SPAN_NAMES
            or (o.get("name") or "").startswith("voice-turn")
            or (o.get("name") in {"stt", "tts", "llm", "voice-call", "call-summary"})
        ]
        live_times = [t for t in live_times if t is not None]
        all_times = [a29.parse_ts(o.get("startTime")) for o in s_obs]
        all_times = [t for t in all_times if t is not None]
        call_start_utc = min(live_times) if live_times else (min(all_times) if all_times else None)
        if call_start_utc is None or not (win_start_utc <= call_start_utc < win_end_utc):
            continue

        seen_sessions.add(sid)
        call_start_ist = call_start_utc.astimezone(IST)
        primary_trace = next(
            (o.get("traceId") for o in s_obs if o.get("name") in {"call-summary", "voice-call", "llm", "stt"}),
            s_obs[0].get("traceId") or "",
        )

        # Model & STT & pipeline identification
        gen_models = [str(o.get("model") or "") for o in s_obs if o.get("type") == "GENERATION" and o.get("model")]
        has_gemini = any("gemini" in m.lower() or o.get("name") == "ChatGoogleGenerativeAI" for o in s_obs for m in [str(o.get("model") or "")])
        has_gpt_live = any("gpt-4.1-wifi-bot" in m or ("gpt" in m.lower() and "2025-04-14" not in m) for m in gen_models)
        has_gpt_disp = any("gpt-4.1-2025-04-14" in m for m in gen_models)
        if has_gemini and not has_gpt_live:
            # Capture exact gemini model name if present
            gem_name = next((m for m in gen_models if "gemini" in m.lower()), "gemini")
            live_model_family = f"Gemini ({gem_name})" if "3.5" not in gem_name else "Gemini (gemini-3.5-flash)"
        elif has_gpt_live or has_gpt_disp:
            live_model_family = "GPT-4.1 (gpt-4.1-wifi-bot)"
        else:
            live_model_family = "Unknown / Pre-LLM Drop"
        llm_models_day[live_model_family] += 1

        stt_mod = next((m for m in gen_models if "scribe" in m.lower()), "unknown")
        stt_short = "scribe_v3" if "v3" in stt_mod.lower() else ("scribe_v2" if "v2" in stt_mod.lower() else stt_mod)
        stt_models_day[stt_short] += 1

        # Circle & lead metadata
        meta_circle = ""
        lead_cid = ""
        lob = ""
        prod_sub = ""
        for o in s_obs:
            meta = o.get("metadata")
            if isinstance(meta, dict) and meta.get("circle") and not meta_circle:
                meta_circle = str(meta["circle"]).strip()
            if o.get("name") == "get_wifi_lead_details" and o.get("type") == "TOOL":
                out_p = a29.safe_parse_obj(o.get("output"))
                if isinstance(out_p, dict):
                    inner = out_p
                    for k in ("result", "content", "data"):
                        if k in out_p:
                            p2 = a29.safe_parse_obj(out_p[k])
                            if isinstance(p2, dict):
                                inner = p2
                                break
                    if inner.get("circleId") not in (None, ""):
                        lead_cid = str(inner["circleId"]).strip()
                    lob = str(inner.get("lob") or "")
                    prod_sub = str(inner.get("productSubType") or "")
        circle_code = meta_circle or (f"CID_{lead_cid}" if lead_cid else "UNKNOWN")

        # Duration & call-summary
        cs_out: dict[str, Any] = {}
        for o in s_obs:
            if o.get("name") == "call-summary":
                p = a29.safe_parse_obj(o.get("output"))
                if isinstance(p, dict):
                    cs_out = p
                    break
        vc_span = next((o for o in s_obs if o.get("name") == "voice-call"), None)
        pipeline_ver = "v2 (call-summary)" if cs_out else ("v1 (voice-call)" if vc_span else "other")
        pipeline_ver_day[pipeline_ver] += 1

        call_duration_s: float | None = None
        duration_source = "missing"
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
                if o.get("name") in {"stt", "tts", "llm", "voice-call", "call-summary"}
            ]
            live_ends = [t for t in live_ends if t is not None]
            if live_times and live_ends:
                d = (max(live_ends) - min(live_times)).total_seconds()
                if d > 0:
                    call_duration_s = round(d, 2)
                    duration_source = "live_spans_elapsed"

        end_reason = str(cs_out.get("end_reason") or "")
        by_id = {o["id"]: o for o in s_obs if o.get("id")}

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
        stt_ms_list: list[float] = []
        v2v_ms: list[float] = []
        max_tts_audio_ms = 0.0
        stt_low_conf = 0
        stt_errors = 0
        tts_bargeins = 0
        tts_reasks = 0
        llm_timeouts = 0
        disp_errors = 0
        total_cost = 0.0

        # Check if session has explicit `llm` spans (v2) vs `AzureChatOpenAI` for live turns (v1)
        has_explicit_llm_span = any(o.get("name") == "llm" and o.get("type") == "GENERATION" for o in s_obs)

        for o in s_obs:
            name = str(o.get("name") or "")
            otype = str(o.get("type") or "")
            lat = o.get("latency")
            ttft = o.get("timeToFirstToken")
            smsg = str(o.get("statusMessage") or "")
            mod = str(o.get("model") or "")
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
                if isinstance(lat, (int, float)) and 0 < lat < 10:
                    stt_ms_list.append(round(lat * 1000.0, 1))
            elif name == "tts (reask)":
                tts_reasks += 1
            elif name == "tts" and otype == "GENERATION":
                out_p = a29.safe_parse_obj(o.get("output"))
                if isinstance(out_p, dict) and isinstance(out_p.get("audio_ms"), (int, float)):
                    max_tts_audio_ms = max(max_tts_audio_ms, float(out_p["audio_ms"]))
            elif otype == "GENERATION" and (
                name == "llm"
                or (name == "ChatGoogleGenerativeAI" and not is_under_disp(o))
                or (not has_explicit_llm_span and name == "AzureChatOpenAI" and "wifi-bot" in mod and not is_under_disp(o))
            ):
                if isinstance(lat, (int, float)) and lat > 0:
                    llm_lat_ms.append(round(lat * 1000.0, 1))
                if isinstance(ttft, (int, float)) and ttft > 0:
                    llm_ttft_ms.append(round(ttft * 1000.0, 1))

        cs_lat = cs_out.get("latency") if isinstance(cs_out.get("latency"), dict) else {}
        if isinstance(cs_lat.get("stt_ms"), dict) and cs_lat["stt_ms"].get("p50"):
            stt_ms_list = [float(cs_lat["stt_ms"]["p50"])]
        if isinstance(cs_lat.get("voice_to_voice_ms"), dict) and cs_lat["voice_to_voice_ms"].get("p50"):
            v2v_ms.append(float(cs_lat["voice_to_voice_ms"]["p50"]))
        elif isinstance(cs_lat.get("model_first_audio_ms"), dict) and cs_lat["model_first_audio_ms"].get("p50"):
            v2v_ms.append(float(cs_lat["model_first_audio_ms"]["p50"]))

        # Tool extraction & fingerprinting
        plans_catalog: list[dict[str, Any]] = []
        cbo_records: list[dict[str, Any]] = []
        other_tool_errors: list[str] = []
        gpp_failed_missing_circle = False
        sdc_errors = 0
        sdc_succeeded = False
        disp_submissions: list[dict[str, Any]] = []
        call_tool_fps: dict[str, list[bool]] = defaultdict(list)

        for o in s_obs:
            if o.get("type") != "TOOL":
                continue
            name = str(o.get("name") or "")
            inp = a29.safe_parse_obj(o.get("input"))
            out = a29.safe_parse_obj(o.get("output"))
            out_str = json.dumps(out, ensure_ascii=False, default=str) if isinstance(out, (dict, list)) else str(out or "")
            is_err, err_reason = is_tool_error(name, o, out, out_str)

            fp = canonical_tool_fingerprint(sid, name, o.get("input"))
            call_tool_fps[fp].append(is_err)
            day_tool_reqs[name][fp].append({"session_id": sid, "is_err": is_err, "err_reason": err_reason})

            if name in {"get_prospective_plans", "get_prospective_plan_details"}:
                if isinstance(out, dict):
                    plans_catalog.extend(out.get("availablePlans") or [])
                if "circleid is required" in out_str.lower():
                    gpp_failed_missing_circle = True
                elif is_err:
                    other_tool_errors.append(f"{name} error: {err_reason[:80]}")
            elif name == "create_booking_order":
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
                        p5000_raw += 1
                        p5000_sess.add(sid)
                    else:
                        other_amounts[payment_amount or "<empty>"] += 1
                cbo_records.append({
                    "trace_id": o.get("traceId"),
                    "in_post_call": is_under_disp(o),
                    "success": success,
                    "order_id": order_id,
                    "payment_amount": payment_amount,
                    "whatsapp_send": whatsapp_send,
                    "error": err_reason,
                })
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

        turns = extract_turns_from_stt_tts(s_obs)
        user_turns = [t["text"] for t in turns if t["role"] == "user"]
        bot_turns = [t["text"] for t in turns if t["role"] == "bot"]

        booking_triggered = len(cbo_records) > 0
        booking_success = any(c["success"] for c in cbo_records)
        bot_claimed_link_sent = any(a29.RE_BOT_CLAIMED_LINK_SENT.search(bt) for bt in bot_turns)

        outcome, agreed_flag, _ = a29.classify_outcome(
            turns=turns,
            booking_success=booking_success,
            booking_triggered=booking_triggered,
            bot_claimed_link_sent=bot_claimed_link_sent,
            book_check_info={},
            disp_code=disp_code,
            call_duration_s=call_duration_s,
        )

        misbehaviors = a29.detect_misbehaviors(
            turns=turns,
            cbo_records=cbo_records,
            book_check_info={},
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
        all_flags_list = [item for items in misbehaviors.values() for item in items]
        all_flags_str = "; ".join(all_flags_list)
        in_call_flags = [x for x in all_flags_list if not x.startswith("submit_disposition_code 400")]

        is_human = outcome not in {"Voicemail / Answering Machine / IVR", "No Speech / Silent / Unreachable"}
        is_engaged = is_human and len(user_turns) >= 2 and (call_duration_s or 0) >= 15.0

        hard_halluc = any(has_flag(all_flags_str, x) for x in [
            "Hallucinated booking link", "Bot verbally claimed link sent without tool success",
            "Falsely claimed", "Unverified speed claim",
        ])
        wa_over = has_flag(all_flags_str, "Promised WhatsApp payment link")
        unanswered = has_flag(all_flags_str, "Failed to answer user query")
        looping = has_flag(all_flags_str, "Repeated identical bot response")
        post_refusal = has_flag(all_flags_str, "Continued pitching after")
        poor_q = unanswered or looping or post_refusal
        cbo_perm_fail = booking_triggered and not booking_success
        perf_well = is_human and not (
            hard_halluc or wa_over or poor_q
            or outcome == "Agreed for Connection – Link Failed / Not Triggered"
            or any(not c["success"] for c in cbo_records)
        )

        day_calls.append({
            "date_ist": date_str,
            "hour_ist": call_start_ist.hour,
            "timestamp_ist": call_start_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
            "session_id": sid,
            "trace_id": primary_trace,
            "circle": circle_code,
            "lead_cid": lead_cid,
            "lob": lob,
            "product_sub_type": prod_sub,
            "pipeline_ver": pipeline_ver,
            "live_model_family": live_model_family,
            "stt_model": stt_short,
            "duration_seconds": call_duration_s if call_duration_s is not None else "",
            "duration_bucket": a29.duration_bucket(call_duration_s),
            "user_turns": len(user_turns),
            "bot_turns": len(bot_turns),
            "is_human_spoken": is_human,
            "is_engaged": is_engaged,
            "outcome": "No Speech / Silent Hang-Up" if outcome == "No Speech / Silent / Unreachable" else outcome,
            "agreed": agreed_flag,
            "booking_triggered": booking_triggered,
            "booking_sent": booking_success,
            "cbo_attempts": len(cbo_records),
            "cbo_perm_fail": cbo_perm_fail,
            "hallucinated_link": bot_claimed_link_sent and not booking_success,
            "hard_halluc": hard_halluc,
            "wa_overpromise": wa_over,
            "unanswered": unanswered,
            "looping": looping,
            "post_refusal": post_refusal,
            "poor_query": poor_q,
            "perf_well": perf_well,
            "zero_in_call_issues": len(in_call_flags) == 0,
            "gpp_missing_circle": gpp_failed_missing_circle,
            "crm_400_fail": sdc_errors > 0 and not sdc_succeeded,
            "sdc_errors": sdc_errors,
            "airtel_disp_code": disp_code,
            "crm_mislabeled_booking": booking_success and disp_code == "DISP_TECH_ISSUE",
            "uniq_tool_total": uniq_tool_total,
            "uniq_tool_failed": uniq_tool_failed,
            "p50_llm_ms": a29.percentile(llm_lat_ms, 50),
            "p95_llm_ms": a29.percentile(llm_lat_ms, 95),
            "p50_ttft_ms": a29.percentile(llm_ttft_ms, 50),
            "p50_stt_ms": a29.percentile(stt_ms_list, 50),
            "p50_v2v_ms": a29.percentile(v2v_ms, 50),
            "stt_low_conf": stt_low_conf,
            "tts_bargeins": tts_bargeins,
            "tts_reasks": tts_reasks,
            "llm_timeouts": llm_timeouts,
            "stt_errors": stt_errors,
            "disp_errors": disp_errors,
            "total_cost_usd": round(total_cost, 6),
            "misbehavior_flags": all_flags_str,
            "_llm_raw": llm_lat_ms,
            "_ttft_raw": llm_ttft_ms,
            "_v2v_raw": v2v_ms,
            "_stt_raw": stt_ms_list,
        })

    # Compute day summary
    n = len(day_calls)
    human = [c for c in day_calls if c["is_human_spoken"]]
    n_h = len(human)
    engaged = sum(1 for c in day_calls if c["is_engaged"])
    silent = sum(1 for c in day_calls if c["outcome"] == "No Speech / Silent Hang-Up")
    vm = sum(1 for c in day_calls if c["outcome"] == "Voicemail / Answering Machine / IVR")
    lt10 = sum(1 for c in day_calls if isinstance(c["duration_seconds"], (int, float)) and c["duration_seconds"] < 10)
    lt15 = sum(1 for c in day_calls if isinstance(c["duration_seconds"], (int, float)) and c["duration_seconds"] < 15)
    gt120 = [c for c in day_calls if isinstance(c["duration_seconds"], (int, float)) and c["duration_seconds"] > 120]
    agreed = sum(1 for c in day_calls if c["agreed"])
    cbo_trig = sum(1 for c in day_calls if c["booking_triggered"])
    booked = sum(1 for c in day_calls if c["booking_sent"])
    missed = sum(1 for c in day_calls if c["outcome"] == "Agreed for Connection – Link Failed / Not Triggered")
    cbo_pf = sum(1 for c in day_calls if c["cbo_perm_fail"])
    gpp_f = sum(1 for c in day_calls if c["gpp_missing_circle"])
    crm_f = sum(1 for c in day_calls if c["crm_400_fail"])
    crm_mis = sum(1 for c in day_calls if c["crm_mislabeled_booking"])
    utot = sum(c["uniq_tool_total"] for c in day_calls)
    ufail = sum(c["uniq_tool_failed"] for c in day_calls)

    all_llm = [x for c in day_calls for x in c["_llm_raw"]]
    all_ttft = [x for c in day_calls for x in c["_ttft_raw"]]
    all_v2v = [x for c in day_calls for x in c["_v2v_raw"]]
    all_stt = [x for c in day_calls for x in c["_stt_raw"]]
    durs = [c["duration_seconds"] for c in day_calls if isinstance(c["duration_seconds"], (int, float))]

    # Tool-level daily breakdown
    tool_day = {}
    for tname, fp_map in day_tool_reqs.items():
        raw_tot = sum(len(v) for v in fp_map.values())
        raw_err = sum(1 for v in fp_map.values() for x in v if x["is_err"])
        u_tot = len(fp_map)
        u_ok = sum(1 for v in fp_map.values() if any(not x["is_err"] for x in v))
        tool_day[tname] = {"raw": raw_tot, "raw_err": raw_err, "uniq": u_tot, "uniq_ok": u_ok, "uniq_fail": u_tot - u_ok}

    day_summary = {
        "date_ist": date_str,
        "all_connected_calls": n,
        "human_spoken_calls": n_h,
        "human_spoken_pct": round(n_h / n * 100, 1) if n else 0.0,
        "silent_calls": silent,
        "silent_pct": round(silent / n * 100, 1) if n else 0.0,
        "voicemail_calls": vm,
        "voicemail_pct": round(vm / n * 100, 1) if n else 0.0,
        "lt10s_pct": round(lt10 / n * 100, 1) if n else 0.0,
        "lt15s_pct": round(lt15 / n * 100, 1) if n else 0.0,
        "engaged_calls": engaged,
        "engaged_of_human_pct": round(engaged / n_h * 100, 1) if n_h else 0.0,
        "gt120_calls": len(gt120),
        "gt120_agreed_pct": round(sum(1 for c in gt120 if c["agreed"]) / len(gt120) * 100, 1) if gt120 else 0.0,
        "median_dur_s": round(statistics.median(durs), 1) if durs else 0.0,
        "agreed": agreed,
        "agreed_all_pct": round(agreed / n * 100, 2) if n else 0.0,
        "agreed_human_pct": round(agreed / n_h * 100, 2) if n_h else 0.0,
        "cbo_triggered": cbo_trig,
        "booked": booked,
        "conv_all_pct": round(booked / n * 100, 2) if n else 0.0,
        "conv_human_pct": round(booked / n_h * 100, 2) if n_h else 0.0,
        "missed_conversions": missed,
        "missed_leakage_pct": round(missed / agreed * 100, 1) if agreed else 0.0,
        "cbo_perm_fail": cbo_pf,
        "cbo_fail_pct": round(cbo_pf / cbo_trig * 100, 1) if cbo_trig else 0.0,
        "gpp_missing_circle": gpp_f,
        "gpp_fail_pct": round(gpp_f / n * 100, 1) if n else 0.0,
        "crm_400_fail": crm_f,
        "crm_400_pct": round(crm_f / n * 100, 1) if n else 0.0,
        "crm_mislabeled_bookings": crm_mis,
        "uniq_tool_total": utot,
        "uniq_tool_failed": ufail,
        "uniq_tool_fail_pct": round(ufail / utot * 100, 1) if utot else 0.0,
        "perf_well_human": sum(1 for c in human if c["perf_well"]),
        "perf_well_human_pct": round(sum(1 for c in human if c["perf_well"]) / n_h * 100, 1) if n_h else 0.0,
        "zero_in_call_human_pct": round(sum(1 for c in human if c["zero_in_call_issues"]) / n_h * 100, 1) if n_h else 0.0,
        "hallucinated_links": sum(1 for c in day_calls if c["hallucinated_link"]),
        "hard_hallucinations": sum(1 for c in day_calls if c["hard_halluc"]),
        "wa_overpromises": sum(1 for c in day_calls if c["wa_overpromise"]),
        "unanswered_queries": sum(1 for c in human if c["unanswered"]),
        "looping_human_pct": round(sum(1 for c in human if c["looping"]) / n_h * 100, 1) if n_h else 0.0,
        "post_refusal_human_pct": round(sum(1 for c in human if c["post_refusal"]) / n_h * 100, 1) if n_h else 0.0,
        "poor_query_human_pct": round(sum(1 for c in human if c["poor_query"]) / n_h * 100, 1) if n_h else 0.0,
        "low_stt_human_pct": round(sum(1 for c in human if c["stt_low_conf"] > 0) / n_h * 100, 1) if n_h else 0.0,
        "bargein_human_pct": round(sum(1 for c in human if c["tts_bargeins"] >= 2) / n_h * 100, 1) if n_h else 0.0,
        "reask_human_pct": round(sum(1 for c in human if c["tts_reasks"] >= 2) / n_h * 100, 1) if n_h else 0.0,
        "llm_timeouts": sum(c["llm_timeouts"] for c in day_calls),
        "stt_errors": sum(c["stt_errors"] for c in day_calls),
        "disp_errors": sum(c["disp_errors"] for c in day_calls),
        "p50_llm_ms": round(a29.percentile(all_llm, 50) or 0, 0),
        "p95_llm_ms": round(a29.percentile(all_llm, 95) or 0, 0),
        "p50_ttft_ms": round(a29.percentile(all_ttft, 50) or 0, 0),
        "p50_stt_ms": round(a29.percentile(all_stt, 50) or 0, 0),
        "p50_v2v_ms": round(a29.percentile(all_v2v, 50) or 0, 0),
        "total_cost_usd": round(sum(c["total_cost_usd"] for c in day_calls), 2),
        "payment_5000_raw": p5000_raw,
        "payment_5000_sessions": len(p5000_sess),
        "other_payment_amounts": dict(other_amounts),
        "stt_models": dict(stt_models_day),
        "llm_models": dict(llm_models_day),
        "pipeline_versions": dict(pipeline_ver_day),
        "tools": tool_day,
    }
    print(
        f"  [{date_str}] calls={n:4,d} hum={n_h:4,d} ({day_summary['human_spoken_pct']:4.1f}%) "
        f"agr={agreed:3d} bk={booked:3d} ({day_summary['conv_all_pct']:4.2f}%/{day_summary['conv_human_pct']:4.2f}%) "
        f"cboF={day_summary['cbo_fail_pct']:4.1f}% gppF={gpp_f:3d} crm400={day_summary['crm_400_pct']:4.1f}% "
        f"well={day_summary['perf_well_human_pct']:4.1f}% hall={day_summary['hard_hallucinations']:2d} "
        f"p50LLM={day_summary['p50_llm_ms']:.0f}ms stt={dict(stt_models_day)}",
        flush=True,
    )
    return day_calls, day_summary


def main() -> int:
    OUT_DATA.mkdir(parents=True, exist_ok=True)
    OUT_REPORTS.mkdir(parents=True, exist_ok=True)

    days = [f"2026-12-{d:02d}" for d in range(15, 29)]
    seen_sessions: set[str] = set()
    all_calls: list[dict[str, Any]] = []
    daily_summaries: list[dict[str, Any]] = []

    print("=== ANALYZING 14 DAYS (15-Dec to 28-Dec-2026 IST) ===", flush=True)
    for d in days:
        d_calls, d_sum = analyze_day(d, seen_sessions)
        all_calls.extend(d_calls)
        daily_summaries.append(d_sum)

    # Anomaly detection across the 14 days
    med_tf = statistics.median([d["uniq_tool_fail_pct"] for d in daily_summaries if d["all_connected_calls"] > 0])
    med_cbo_f = statistics.median([d["cbo_fail_pct"] for d in daily_summaries if d["cbo_triggered"] >= 10])
    med_conv = statistics.median([d["conv_human_pct"] for d in daily_summaries if d["human_spoken_calls"] >= 50])
    med_crm = statistics.median([d["crm_400_pct"] for d in daily_summaries if d["all_connected_calls"] > 0])

    for d in daily_summaries:
        reasons = []
        if d["cbo_triggered"] >= 10 and d["cbo_fail_pct"] >= max(15.0, med_cbo_f * 2):
            reasons.append(f"Booking API failure spike ({d['cbo_fail_pct']}%)")
        if d["crm_400_pct"] >= max(45.0, med_crm * 1.5):
            reasons.append(f"CRM 400 failure surge ({d['crm_400_pct']}%)")
        if d["gpp_fail_pct"] >= 10.0:
            reasons.append(f"Missing circleId spike ({d['gpp_fail_pct']}%)")
        if d["human_spoken_calls"] >= 100 and d["conv_human_pct"] <= med_conv * 0.6:
            reasons.append(f"Low human-spoken conversion ({d['conv_human_pct']}%)")
        if d["llm_timeouts"] >= 20:
            reasons.append(f"High LLM timeouts ({d['llm_timeouts']})")
        d["anomaly_flag"] = "YES" if reasons else "NO"
        d["anomaly_reasons"] = "; ".join(reasons)

    # Aggregate 14-day totals
    tot_n = len(all_calls)
    tot_h = sum(1 for c in all_calls if c["is_human_spoken"])
    tot_agr = sum(1 for c in all_calls if c["agreed"])
    tot_trig = sum(1 for c in all_calls if c["booking_triggered"])
    tot_bk = sum(1 for c in all_calls if c["booking_sent"])
    tot_miss = sum(1 for c in all_calls if c["outcome"] == "Agreed for Connection – Link Failed / Not Triggered")
    tot_utot = sum(c["uniq_tool_total"] for c in all_calls)
    tot_ufail = sum(c["uniq_tool_failed"] for c in all_calls)

    # Circle-wise 14-day aggregation
    by_circ = defaultdict(list)
    for c in all_calls:
        by_circ[c["circle"]].append(c)

    circle_14d = []
    for circ, rows in sorted(by_circ.items(), key=lambda x: -len(x[1])):
        cn = len(rows)
        ch = [r for r in rows if r["is_human_spoken"]]
        cnh = len(ch)
        cbk = sum(1 for r in rows if r["booking_sent"])
        cagr = sum(1 for r in rows if r["agreed"])
        ctrig = sum(1 for r in rows if r["booking_triggered"])
        cmiss = sum(1 for r in rows if r["outcome"] == "Agreed for Connection – Link Failed / Not Triggered")
        ccbof = sum(1 for r in rows if r["cbo_perm_fail"])
        cgppf = sum(1 for r in rows if r["gpp_missing_circle"])
        ccrmf = sum(1 for r in rows if r["crm_400_fail"])
        cut = sum(r["uniq_tool_total"] for r in rows)
        cuf = sum(r["uniq_tool_failed"] for r in rows)
        vol_s = cn / tot_n * 100
        fail_s = cuf / tot_ufail * 100 if tot_ufail else 0
        circle_14d.append({
            "circle": circ,
            "all_connected_calls": cn,
            "vol_share_pct": round(vol_s, 1),
            "human_spoken_calls": cnh,
            "human_spoken_pct": round(cnh / cn * 100, 1),
            "silent_pct": round(sum(1 for r in rows if r["outcome"] == "No Speech / Silent Hang-Up") / cn * 100, 1),
            "vm_pct": round(sum(1 for r in rows if r["outcome"] == "Voicemail / Answering Machine / IVR") / cn * 100, 1),
            "agreed": cagr,
            "booked": cbk,
            "conv_all_pct": round(cbk / cn * 100, 2),
            "conv_human_pct": round(cbk / cnh * 100, 2) if cnh else 0.0,
            "missed": cmiss,
            "cbo_fail_pct": round(ccbof / ctrig * 100, 1) if ctrig else 0.0,
            "gpp_fail": cgppf,
            "gpp_fail_pct": round(cgppf / cn * 100, 1),
            "crm_400_fail": ccrmf,
            "crm_400_pct": round(ccrmf / cn * 100, 1),
            "uniq_tool_fails": cuf,
            "uniq_tool_fail_pct": round(cuf / cut * 100, 1) if cut else 0.0,
            "tool_fail_share_pct": round(fail_s, 1),
            "tool_fail_overindex": round(fail_s / vol_s, 2) if vol_s else 0.0,
            "perf_well_human_pct": round(sum(1 for r in ch if r["perf_well"]) / cnh * 100, 1) if cnh else 0.0,
            "hard_halluc": sum(1 for r in rows if r["hard_halluc"]),
            "low_stt_human_pct": round(sum(1 for r in ch if r["stt_low_conf"] > 0) / cnh * 100, 1) if cnh else 0.0,
        })

    # Model-wise 14-day aggregation
    by_mod = defaultdict(list)
    for c in all_calls:
        by_mod[c["live_model_family"]].append(c)
    model_14d = {}
    for mod, rows in by_mod.items():
        mn = len(rows)
        mh = [r for r in rows if r["is_human_spoken"]]
        mbk = sum(1 for r in rows if r["booking_sent"])
        magr = sum(1 for r in rows if r["agreed"])
        mcrm = sum(1 for r in rows if r["crm_400_fail"])
        mut = sum(r["uniq_tool_total"] for r in rows)
        muf = sum(r["uniq_tool_failed"] for r in rows)
        mllm = [x for r in rows for x in r["_llm_raw"]]
        model_14d[mod] = {
            "calls": mn,
            "human": len(mh),
            "agreed": magr,
            "booked": mbk,
            "conv_all_pct": round(mbk / mn * 100, 2) if mn else 0.0,
            "conv_human_pct": round(mbk / len(mh) * 100, 2) if mh else 0.0,
            "crm_400_pct": round(mcrm / mn * 100, 1) if mn else 0.0,
            "uniq_tool_fail_pct": round(muf / mut * 100, 1) if mut else 0.0,
            "p50_llm_ms": round(a29.percentile(mllm, 50) or 0, 0),
            "p95_llm_ms": round(a29.percentile(mllm, 95) or 0, 0),
            "perf_well_human_pct": round(sum(1 for r in mh if r["perf_well"]) / len(mh) * 100, 1) if mh else 0.0,
            "hard_halluc": sum(1 for r in rows if r["hard_halluc"]),
            "days_active": sorted(set(r["date_ist"] for r in rows)),
        }

    # Global 14-day tool rollup
    global_tools = defaultdict(lambda: {"raw": 0, "raw_err": 0, "uniq": 0, "uniq_ok": 0, "uniq_fail": 0})
    for d in daily_summaries:
        for tname, td in d["tools"].items():
            for k in ("raw", "raw_err", "uniq", "uniq_ok", "uniq_fail"):
                global_tools[tname][k] += td[k]

    # Write daily_trends.csv
    daily_csv_cols = [
        "date_ist", "all_connected_calls", "human_spoken_calls", "human_spoken_pct",
        "silent_pct", "voicemail_pct", "lt10s_pct", "lt15s_pct", "engaged_of_human_pct",
        "median_dur_s", "gt120_calls", "gt120_agreed_pct",
        "agreed", "agreed_all_pct", "agreed_human_pct",
        "cbo_triggered", "booked", "conv_all_pct", "conv_human_pct",
        "missed_conversions", "missed_leakage_pct", "cbo_perm_fail", "cbo_fail_pct",
        "gpp_missing_circle", "gpp_fail_pct", "crm_400_fail", "crm_400_pct", "crm_mislabeled_bookings",
        "uniq_tool_total", "uniq_tool_failed", "uniq_tool_fail_pct",
        "perf_well_human", "perf_well_human_pct", "zero_in_call_human_pct",
        "hallucinated_links", "hard_hallucinations", "wa_overpromises",
        "unanswered_queries", "looping_human_pct", "post_refusal_human_pct", "poor_query_human_pct",
        "low_stt_human_pct", "bargein_human_pct", "reask_human_pct",
        "llm_timeouts", "stt_errors", "disp_errors",
        "p50_llm_ms", "p95_llm_ms", "p50_ttft_ms", "p50_stt_ms", "p50_v2v_ms",
        "total_cost_usd", "anomaly_flag", "anomaly_reasons",
    ]
    with (OUT_REPORTS / "daily_trends.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=daily_csv_cols)
        w.writeheader()
        for d in daily_summaries:
            w.writerow({k: d[k] for k in daily_csv_cols})

    # Write circle_performance_14d.csv
    with (OUT_REPORTS / "circle_performance_14d.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(circle_14d[0].keys()))
        w.writeheader()
        w.writerows(circle_14d)

    # Write calls_analyzed_14d.csv (without private raw list fields)
    call_cols = [k for k in all_calls[0].keys() if not k.startswith("_")]
    with (OUT_REPORTS / "calls_analyzed_14d.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=call_cols)
        w.writeheader()
        for c in all_calls:
            w.writerow({k: c[k] for k in call_cols})

    # Overall 14-day summary JSON
    summary_14d = {
        "window_ist": "2026-12-15 00:00 IST to 2026-12-28 23:59 IST (14 Full Days)",
        "totals": {
            "all_connected_calls": tot_n,
            "human_spoken_calls": tot_h,
            "human_spoken_pct": round(tot_h / tot_n * 100, 1) if tot_n else 0.0,
            "silent_calls": sum(d["silent_calls"] for d in daily_summaries),
            "voicemail_calls": sum(d["voicemail_calls"] for d in daily_summaries),
            "engaged_calls": sum(d["engaged_calls"] for d in daily_summaries),
            "agreed": tot_agr,
            "agreed_all_pct": round(tot_agr / tot_n * 100, 2) if tot_n else 0.0,
            "agreed_human_pct": round(tot_agr / tot_h * 100, 2) if tot_h else 0.0,
            "cbo_triggered": tot_trig,
            "booked": tot_bk,
            "conv_all_pct": round(tot_bk / tot_n * 100, 2) if tot_n else 0.0,
            "conv_human_pct": round(tot_bk / tot_h * 100, 2) if tot_h else 0.0,
            "missed_conversions": tot_miss,
            "missed_leakage_pct": round(tot_miss / tot_agr * 100, 1) if tot_agr else 0.0,
            "cbo_perm_fail": sum(d["cbo_perm_fail"] for d in daily_summaries),
            "gpp_missing_circle": sum(d["gpp_missing_circle"] for d in daily_summaries),
            "crm_400_fail": sum(d["crm_400_fail"] for d in daily_summaries),
            "crm_mislabeled_bookings": sum(d["crm_mislabeled_bookings"] for d in daily_summaries),
            "uniq_tool_total": tot_utot,
            "uniq_tool_failed": tot_ufail,
            "uniq_tool_fail_pct": round(tot_ufail / tot_utot * 100, 1) if tot_utot else 0.0,
            "perf_well_human": sum(d["perf_well_human"] for d in daily_summaries),
            "perf_well_human_pct": round(sum(d["perf_well_human"] for d in daily_summaries) / tot_h * 100, 1) if tot_h else 0.0,
            "hallucinated_links": sum(d["hallucinated_links"] for d in daily_summaries),
            "hard_hallucinations": sum(d["hard_hallucinations"] for d in daily_summaries),
            "wa_overpromises": sum(d["wa_overpromises"] for d in daily_summaries),
            "unanswered_queries": sum(d["unanswered_queries"] for d in daily_summaries),
            "total_cost_usd": round(sum(d["total_cost_usd"] for d in daily_summaries), 2),
            "payment_5000_raw": sum(d["payment_5000_raw"] for d in daily_summaries),
            "payment_5000_sessions": sum(d["payment_5000_sessions"] for d in daily_summaries),
        },
        "baselines": {
            "median_uniq_tool_fail_pct": round(med_tf, 1),
            "median_cbo_fail_pct": round(med_cbo_f, 1),
            "median_conv_human_pct": round(med_conv, 2),
            "median_crm_400_pct": round(med_crm, 1),
        },
        "daily": daily_summaries,
        "circles_14d": circle_14d,
        "models_14d": model_14d,
        "tools_14d": dict(global_tools),
    }
    (OUT_DATA / "summary_14d.json").write_text(json.dumps(summary_14d, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n14-DAY TOTALS: {tot_n:,} calls | {tot_h:,} human | {tot_agr:,} agreed | {tot_bk:,} booked ({summary_14d['totals']['conv_all_pct']}% / {summary_14d['totals']['conv_human_pct']}%) | cost=${summary_14d['totals']['total_cost_usd']:,.2f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
