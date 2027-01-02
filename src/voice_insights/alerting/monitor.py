"""Incremental Langfuse v4 hourly monitor, anomaly evaluator, and Telegram HTML formatter."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from voice_insights.config import AppConfig

from .executive_scorecard import (
    ExecutiveScorecardData,
    render_executive_scorecard,
)
from .leadership_digest import (
    ACTIVE_START_HOUR_IST,
    AUDIO_ALERT_PCT,
    CIRCLE_DISPLAY_NAMES,
    FIRST_DIGEST_HOUR_IST,
    LATENCY_TARGET,
    LOW_VOLUME_THRESHOLD,
    CircleRow,
    LeadershipDigestData,
    ModelStats,
    render_leadership_digest,
)
from .payments import fetch_taskmanager_payments
from .store import MetricsStore

IST = timezone(timedelta(hours=5, minutes=30))
PROMPT_META_KEYS = {"system_prompt_override_raw", "system_prompt_override"}
FALSE_799_RE = re.compile(r"(?:799|सात सौ निन्यानवे).{0,55}(?:सबसे कम|cheapest|सबसे सस्ता|इससे कम|इससे सस्ता)", re.I)

# Reuse exact verified transcript & outcome primitives from scripts/analyze_29dec.py
SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import analyze_29dec as a29  # noqa: E402


@dataclass
class AlertThresholds:
    cbo_fail_pct: float = 15.0
    cbo_min_attempts: int = 5
    circle_crm_400_pct: float = 50.0
    global_crm_400_pct: float = 45.0
    circle_missing_id_pct: float = 15.0
    circle_min_calls: int = 15
    silent_lt10s_pct: float = 50.0
    silent_min_calls: int = 20
    stt_ws_errors_min: int = 5
    llm_timeouts_min: int = 5
    p95_v2v_ms_max: float = 4500.0
    active_start_hour_ist: int = 9
    active_end_hour_ist: int = 21
    cooldown_minutes: int = 60

    @classmethod
    def from_env(cls) -> "AlertThresholds":
        def _f(k: str, d: float) -> float:
            v = os.getenv(k, "").strip()
            return float(v) if v else d

        def _i(k: str, d: int) -> int:
            v = os.getenv(k, "").strip()
            return int(v) if v else d

        return cls(
            cbo_fail_pct=_f("ALERT_CBO_FAIL_PCT", 15.0),
            cbo_min_attempts=_i("ALERT_CBO_MIN_ATTEMPTS", 5),
            circle_crm_400_pct=_f("ALERT_CIRCLE_CRM_400_PCT", 50.0),
            global_crm_400_pct=_f("ALERT_GLOBAL_CRM_400_PCT", 45.0),
            circle_missing_id_pct=_f("ALERT_CIRCLE_MISSING_ID_PCT", 15.0),
            circle_min_calls=_i("ALERT_CIRCLE_MIN_CALLS", 15),
            silent_lt10s_pct=_f("ALERT_SILENT_LT10S_PCT", 50.0),
            silent_min_calls=_i("ALERT_SILENT_MIN_CALLS", 20),
            stt_ws_errors_min=_i("ALERT_STT_WS_ERRORS_MIN", 5),
            llm_timeouts_min=_i("ALERT_LLM_TIMEOUTS_MIN", 5),
            p95_v2v_ms_max=_f("ALERT_P95_V2V_MS_MAX", 4500.0),
            active_start_hour_ist=_i("ALERT_ACTIVE_START_HOUR_IST", 9),
            active_end_hour_ist=_i("ALERT_ACTIVE_END_HOUR_IST", 21),
            cooldown_minutes=_i("ALERT_COOLDOWN_MINUTES", 60),
        )


def _slim_observation(obs: dict[str, Any]) -> dict[str, Any]:
    meta = obs.get("metadata")
    if isinstance(meta, dict) and any(k in meta for k in PROMPT_META_KEYS):
        obs = dict(obs)
        obs["metadata"] = {k: v for k, v in meta.items() if k not in PROMPT_META_KEYS}
    return obs


def _request_with_retry(client: httpx.Client, path: str, params: dict[str, Any], max_retries: int = 6) -> dict[str, Any]:
    backoff = 1.5
    cur_params = dict(params)
    for attempt in range(max_retries + 1):
        try:
            resp = client.get(path, params=cur_params)
            if resp.status_code in {429, 500, 502, 503, 504} and attempt < max_retries:
                if resp.status_code == 504 and cur_params.get("limit", 1000) > 250:
                    cur_params["limit"] = cur_params["limit"] // 2
                time.sleep(min(backoff, 15.0))
                backoff *= 1.6
                continue
            resp.raise_for_status()
            return resp.json()
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
            if attempt < max_retries:
                if isinstance(exc, httpx.TimeoutException) and cur_params.get("limit", 1000) > 250:
                    cur_params["limit"] = cur_params["limit"] // 2
                time.sleep(min(backoff, 15.0))
                backoff *= 1.6
                continue
            raise
    raise RuntimeError("unreachable")


def fetch_langfuse_window(
    cfg: AppConfig,
    start_utc: datetime,
    end_utc: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch targeted Langfuse v4 streams (limit=1000, skipping heavy GENERATION io) + v3 scores in ~3–5s/hr."""
    start_iso = start_utc.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    end_iso = end_utc.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    streams = [
        {"limit": 1000, "type": "TOOL", "fromStartTime": start_iso, "toStartTime": end_iso, "fields": "core,basic,time,io,metadata"},
        {"limit": 1000, "type": "GENERATION", "fromStartTime": start_iso, "toStartTime": end_iso, "fields": "core,basic,time,metadata,model,usage"},
        {"limit": 1000, "name": "stt", "fromStartTime": start_iso, "toStartTime": end_iso, "fields": "core,basic,time,io"},
        {"limit": 1000, "name": "tts", "fromStartTime": start_iso, "toStartTime": end_iso, "fields": "core,basic,time,io"},
        {"limit": 1000, "name": "call-summary", "fromStartTime": start_iso, "toStartTime": end_iso, "fields": "core,basic,time,io,metadata"},
        {"limit": 1000, "name": "voice-call", "fromStartTime": start_iso, "toStartTime": end_iso, "fields": "core,basic,time,metadata"},
        {"limit": 1000, "name": "disposition_agent", "fromStartTime": start_iso, "toStartTime": end_iso, "fields": "core,basic,time,metadata"},
    ]

    by_id: dict[str, dict[str, Any]] = {}
    sc_list: list[dict[str, Any]] = []
    seen_sc: set[str] = set()

    with httpx.Client(
        base_url=cfg.base_url,
        auth=(cfg.langfuse_public_key, cfg.langfuse_secret_key),
        verify=cfg.verify_ssl,
        trust_env=cfg.trust_env,
        timeout=httpx.Timeout(connect=25.0, read=60.0, write=25.0, pool=25.0),
    ) as client:
        for base_p in streams:
            cursor = None
            while True:
                params = dict(base_p)
                if cursor:
                    params["cursor"] = cursor
                payload = _request_with_retry(client, "/api/public/v2/observations", params)
                batch = payload.get("data", [])
                if not batch:
                    break
                for item in batch:
                    oid = item.get("id")
                    slim = _slim_observation(item)
                    if oid:
                        if oid in by_id:
                            # Merge io fields if second stream adds them
                            merged = dict(by_id[oid])
                            for k, v in slim.items():
                                if v is not None and merged.get(k) is None:
                                    merged[k] = v
                            by_id[oid] = merged
                        else:
                            by_id[oid] = slim
                nxt = (payload.get("meta") or {}).get("cursor")
                if not nxt or nxt == cursor:
                    break
                cursor = nxt

        cursor = None
        while True:
            params = {
                "limit": 100,
                "fromTimestamp": start_iso,
                "toTimestamp": end_iso,
            }
            if cursor:
                params["cursor"] = cursor
            payload = _request_with_retry(client, "/api/public/v3/scores", params)
            batch = payload.get("data", [])
            if not batch:
                break
            for item in batch:
                sid = item.get("id")
                if sid and sid in seen_sc:
                    continue
                if sid:
                    seen_sc.add(sid)
                sc_list.append(item)
            nxt = (payload.get("meta") or {}).get("cursor")
            if not nxt or nxt == cursor:
                break
            cursor = nxt

    return list(by_id.values()), sc_list


def _tool_fingerprint(session_id: str, tool_name: str, inp: Any) -> str:
    parsed = a29.safe_parse_obj(inp)
    norm = json.dumps(parsed, sort_keys=True, ensure_ascii=False, default=str) if isinstance(parsed, dict) else str(parsed or "").strip()
    return hashlib.sha1(f"{session_id}|{tool_name}|{norm}".encode("utf-8")).hexdigest()[:12]


def _is_tool_error(tname: str, o: dict[str, Any], out_raw: Any, out_str: str) -> bool:
    out_low = out_str.lower()
    if tname == "create_booking_order":
        inner = a29.safe_parse_obj(out_raw.get("content")) if isinstance(out_raw, dict) and "content" in out_raw else out_raw
        if isinstance(inner, dict):
            return str(inner.get("status") or "").upper() != "SUCCESS"
        return True
    return (
        o.get("level") == "ERROR"
        or "error calling tool" in out_low
        or '"status":"error"' in out_low
        or '"status": "error"' in out_low
        or "trigger_event_failed" in out_low
        or "400 client error" in out_low
        or "circleid is required" in out_low
    )


def _pct(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 1)


def analyze_window(
    obs: list[dict[str, Any]],
    scores: list[dict[str, Any]],
    win_start_ist: datetime,
    win_end_ist: datetime,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Analyze a single IST window into (summary, circles, models) ready for MetricsStore & alerting."""
    win_start_utc = win_start_ist.astimezone(timezone.utc)
    win_end_utc = win_end_ist.astimezone(timezone.utc)

    trace_to_sess = {o["traceId"]: o["sessionId"] for o in obs if o.get("traceId") and o.get("sessionId")}
    by_sess: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in obs:
        sid = o.get("sessionId") or trace_to_sess.get(o.get("traceId") or "", "")
        if sid:
            by_sess[sid].append(o)

    calls: list[dict[str, Any]] = []
    for sid, s_obs in by_sess.items():
        s_obs.sort(key=lambda x: x.get("startTime") or "")
        live_times = [
            a29.parse_ts(o.get("startTime"))
            for o in s_obs
            if (o.get("name") or "").split(" #")[0] in a29.LIVE_VOICE_SPAN_NAMES
            or (o.get("name") or "").startswith("voice-turn")
        ]
        live_times = [t for t in live_times if t]
        if not live_times:
            all_t = [a29.parse_ts(o.get("startTime")) for o in s_obs if a29.parse_ts(o.get("startTime"))]
            if not all_t:
                continue
            call_ts = min(all_t)
        else:
            call_ts = min(live_times)

        if not (win_start_utc <= call_ts < win_end_utc):
            continue

        # Trace ID & circle
        trace_id = next((o.get("traceId") for o in s_obs if o.get("traceId")), sid)
        circle = "UNKNOWN"
        for o in s_obs:
            meta = o.get("metadata")
            if isinstance(meta, dict) and meta.get("circle"):
                circle = str(meta["circle"]).strip()
                break

        # Duration
        dur = 0.0
        for o in s_obs:
            if o.get("name") == "call-summary":
                out_d = a29.safe_parse_obj(o.get("output"))
                if isinstance(out_d, dict) and isinstance(out_d.get("duration_s"), (int, float)):
                    dur = float(out_d["duration_s"])
                    break
        if dur <= 0:
            for o in s_obs:
                if o.get("name") == "voice-call" and isinstance(o.get("latency"), (int, float)):
                    dur = float(o["latency"])
                    break
        if dur <= 0 and len(live_times) >= 2:
            dur = max(0.0, (max(live_times) - min(live_times)).total_seconds())

        # Live model family
        live_models = Counter()
        llm_lat_ms: list[float] = []
        ttft_ms: list[float] = []
        stt_ms: list[float] = []
        cost_usd = 0.0
        stt_err = 0
        llm_to = 0
        disp_err = 0

        for o in s_obs:
            nm = o.get("name") or ""
            m = str(o.get("model") or "")
            if o.get("type") == "GENERATION":
                if isinstance(o.get("calculatedTotalCost"), (int, float)):
                    cost_usd += float(o["calculatedTotalCost"])
                if "gemini" in m.lower():
                    live_models["Gemini (gemini-3.5-flash)"] += 1
                    if isinstance(o.get("latency"), (int, float)) and o["latency"] > 0:
                        llm_lat_ms.append(float(o["latency"]) * 1000.0)
                elif "wifi-bot" in m.lower():
                    live_models["GPT-4.1 (gpt-4.1-wifi-bot)"] += 1
                    if isinstance(o.get("latency"), (int, float)) and o["latency"] > 0:
                        llm_lat_ms.append(float(o["latency"]) * 1000.0)
                if isinstance(o.get("timeToFirstToken"), (int, float)) and o["timeToFirstToken"] > 0 and ("wifi-bot" in m.lower() or "gemini" in m.lower()):
                    ttft_ms.append(float(o["timeToFirstToken"]) * 1000.0)

            out_s = str(o.get("output") or "")
            sm = str(o.get("statusMessage") or "")
            if "timeout" in (sm + out_s).lower() and ("llm" in nm.lower() or o.get("type") == "GENERATION"):
                llm_to += 1
            if nm == "stt" and (o.get("level") == "ERROR" or "websocket" in (sm + out_s).lower()):
                stt_err += 1
            if "disposition" in nm.lower() and (o.get("level") == "ERROR" or "recursion" in (sm + out_s).lower()):
                disp_err += 1
            if nm == "call-summary":
                out_d = a29.safe_parse_obj(o.get("output"))
                if isinstance(out_d, dict) and isinstance(out_d.get("latency"), dict):
                    lat = out_d["latency"]
                    if isinstance(lat.get("stt_ms"), (int, float)) and lat["stt_ms"] > 0:
                        stt_ms.append(float(lat["stt_ms"]))

        model_family = live_models.most_common(1)[0][0] if live_models else "GPT-4.1 (gpt-4.1-wifi-bot)"
        if not live_models:
            # Fallback to workflowId if a silent call had no GENERATION spans
            for o in s_obs:
                meta = o.get("metadata")
                if isinstance(meta, dict) and str(meta.get("workflowId") or "") == "6b112f4d6acec92878924cdc":
                    model_family = "Gemini (gemini-3.5-flash)"
                    break
        short_model = "Gemini" if "Gemini" in model_family else "GPT-4.1"
        call_lead_keys: set[str] = set()

        # Tools (fingerprinted unique requests)
        fp_ok: dict[tuple[str, str], bool] = {}
        cbo_trig = False
        cbo_ok = False
        gpp_missing = False
        sdc_err = False
        sdc_ok = False
        wa_false_booked = False
        airtel_disp = ""

        for o in s_obs:
            if o.get("type") != "TOOL":
                continue
            tname = o.get("name") or ""
            out_raw = a29.safe_parse_obj(o.get("output"))
            out_str = json.dumps(out_raw, ensure_ascii=False) if isinstance(out_raw, (dict, list)) else str(o.get("output") or "")
            is_err = _is_tool_error(tname, o, out_raw, out_str)
            fp = _tool_fingerprint(sid, tname, o.get("input"))
            key = (tname, fp)
            fp_ok[key] = fp_ok.get(key, False) or (not is_err)

            if tname == "get_wifi_lead_details":
                inp_p = a29.safe_parse_obj(o.get("input"))
                if isinstance(inp_p, dict) and inp_p.get("leadId"):
                    call_lead_keys.add(str(inp_p["leadId"]).strip())
                inner_ld = a29.safe_parse_obj(out_raw.get("content")) if isinstance(out_raw, dict) and "content" in out_raw else out_raw
                if isinstance(inner_ld, dict) and inner_ld.get("leadId"):
                    call_lead_keys.add(str(inner_ld["leadId"]).strip())
            elif tname == "create_booking_order":
                cbo_trig = True
                if not is_err:
                    cbo_ok = True
                    inner = a29.safe_parse_obj(out_raw.get("content")) if isinstance(out_raw, dict) and "content" in out_raw else out_raw
                    if isinstance(inner, dict):
                        if inner.get("whatsappSend") is False:
                            wa_false_booked = True
                        if inner.get("orderId"):
                            call_lead_keys.add(str(inner["orderId"]).strip())
            elif tname == "get_prospective_plans" and is_err and "circleid is required" in out_str.lower():
                gpp_missing = True
            elif tname == "submit_disposition_code":
                inp_p = a29.safe_parse_obj(o.get("input"))
                if isinstance(inp_p, dict):
                    if inp_p.get("dispositionCode"):
                        airtel_disp = str(inp_p["dispositionCode"])
                    if inp_p.get("txn_id"):
                        call_lead_keys.add(str(inp_p["txn_id"]).strip())
                if is_err:
                    sdc_err = True
                else:
                    sdc_ok = True

        utot = len(fp_ok)
        ufail = sum(1 for ok in fp_ok.values() if not ok)
        crm_400 = sdc_err and not sdc_ok

        # Transcript & outcomes (extract cleanly from stt.output & tts.input supporting raw str or {"text": ...})
        turns: list[dict[str, str]] = []
        for o in s_obs:
            nm = o.get("name") or ""
            if nm == "stt" and o.get("output") is not None:
                val = a29.safe_parse_obj(o.get("output"))
                txt = str(val.get("text") if isinstance(val, dict) else val).strip()
                if txt and txt.lower() not in ("none", "null", "{}"):
                    turns.append({"role": "user", "text": txt})
            elif nm == "tts" and o.get("input") is not None:
                val = a29.safe_parse_obj(o.get("input"))
                txt = str(val.get("text") if isinstance(val, dict) else val).strip()
                if txt and txt.lower() not in ("none", "null", "{}"):
                    turns.append({"role": "bot", "text": txt})
        user_turns = [t for t in turns if t["role"] == "user" and t["text"].strip()]
        bot_turns = [t for t in turns if t["role"] == "bot" and t["text"].strip()]
        all_user_txt = " ".join(t["text"] for t in user_turns)
        all_bot_txt = " ".join(t["text"] for t in bot_turns)

        is_vm = bool(a29.RE_VOICEMAIL_IVR.search(all_user_txt)) or airtel_disp == "DISP_NC_VM"
        is_human = (len(user_turns) >= 1) and (not is_vm)
        is_engaged = is_human and len(user_turns) >= 2 and dur >= 15.0

        bot_claimed_link = bool(a29.RE_BOT_CLAIMED_LINK_SENT.search(all_bot_txt))
        halluc_link = bot_claimed_link and (not cbo_ok)
        wa_over = cbo_ok and wa_false_booked and bool(a29.RE_BOT_CLAIMED_WHATSAPP.search(all_bot_txt))
        false_799 = gpp_missing and bool(FALSE_799_RE.search(all_bot_txt))
        hard_h = halluc_link or false_799

        user_explicit_yes = any(
            a29.RE_EXPLICIT_AGREE_USER.search(t["text"]) and not a29.RE_EXPLICIT_AGREE_NEG.search(t["text"])
            for t in user_turns
        )
        agreed = cbo_ok or cbo_trig or halluc_link or (is_human and user_explicit_yes and airtel_disp == "DISP_CONV_PAYTRIG")
        missed = agreed and not cbo_ok
        cbo_perm_fail = cbo_trig and not cbo_ok

        # Simple loop / post-refusal check for performed_well consistency
        norm_bot = [t["text"].strip().lower() for t in bot_turns if len(t["text"].strip()) >= 20]
        looping = any(cnt >= 2 for cnt in Counter(norm_bot).values())
        perf_well = is_human and not (hard_h or missed or cbo_perm_fail or wa_over or looping)

        calls.append(
            {
                "trace_id": trace_id,
                "circle": circle,
                "model_family": model_family,
                "short_model": short_model,
                "lead_keys": call_lead_keys,
                "dur": dur,
                "is_human": is_human,
                "is_silent": (not is_human) and (not is_vm),
                "is_vm": is_vm,
                "is_engaged": is_engaged,
                "lt10": dur < 10.0,
                "agreed": agreed,
                "cbo_trig": cbo_trig,
                "booked": cbo_ok,
                "cbo_perm_fail": cbo_perm_fail,
                "gpp_missing": gpp_missing,
                "crm_400": crm_400,
                "utot": utot,
                "ufail": ufail,
                "perf_well": perf_well,
                "hard_h": hard_h,
                "halluc_link": halluc_link,
                "wa_over": wa_over,
                "stt_err": stt_err,
                "llm_to": llm_to,
                "disp_err": disp_err,
                "p50_llm": round(statistics.median(llm_lat_ms), 1) if llm_lat_ms else None,
                "p95_llm": _pct(llm_lat_ms, 95),
                "p50_ttft": round(statistics.median(ttft_ms), 1) if ttft_ms else None,
                "p50_stt": round(statistics.median(stt_ms), 1) if stt_ms else None,
                "cost_usd": cost_usd,
            }
        )

    # Aggregate detached v3 latency scores in window
    sc_vals: dict[str, list[float]] = defaultdict(list)
    for s in scores:
        ts = a29.parse_ts(s.get("timestamp"))
        if ts and win_start_utc <= ts < win_end_utc and isinstance(s.get("value"), (int, float)):
            sc_vals[str(s.get("name"))].append(float(s["value"]))

    llms = [c["p50_llm"] for c in calls if c["p50_llm"] is not None]
    p95_llms = [c["p95_llm"] for c in calls if c["p95_llm"] is not None]
    ttfts = sc_vals["llm_ttft_ms"] or [c["p50_ttft"] for c in calls if c["p50_ttft"] is not None]
    stts = sc_vals["stt_ms"] or [c["p50_stt"] for c in calls if c["p50_stt"] is not None]
    tts_ttfb = sc_vals["tts_first_byte_ms"]
    v2vs = sc_vals["voice_to_voice_ms"]

    sample_traces = {
        "cbo_fail": [c["trace_id"] for c in calls if c["cbo_perm_fail"]][:3],
        "halluc_link": [c["trace_id"] for c in calls if c["halluc_link"]][:3],
        "crm_400": [c["trace_id"] for c in calls if c["crm_400"]][:3],
        "gpp_missing_circle": [c["trace_id"] for c in calls if c["gpp_missing"]][:3],
    }

    lead_models_map: dict[str, str] = {}
    for c in calls:
        for lk in c.get("lead_keys") or ():
            lead_models_map[lk] = c["short_model"]

    summary = {
        "date_ist": win_start_ist.strftime("%Y-%m-%d"),
        "hour_ist": win_start_ist.hour,
        "lead_models": lead_models_map,
        "all_connected": len(calls),
        "human_spoken": sum(1 for c in calls if c["is_human"]),
        "silent_calls": sum(1 for c in calls if c["is_silent"]),
        "voicemail_calls": sum(1 for c in calls if c["is_vm"]),
        "engaged_calls": sum(1 for c in calls if c["is_engaged"]),
        "lt10s_calls": sum(1 for c in calls if c["lt10"]),
        "agreed": sum(1 for c in calls if c["agreed"]),
        "cbo_triggered": sum(1 for c in calls if c["cbo_trig"]),
        "booked": sum(1 for c in calls if c["booked"]),
        "cbo_perm_fail": sum(1 for c in calls if c["cbo_perm_fail"]),
        "gpp_missing_circle": sum(1 for c in calls if c["gpp_missing"]),
        "crm_400_fail": sum(1 for c in calls if c["crm_400"]),
        "uniq_tool_total": sum(c["utot"] for c in calls),
        "uniq_tool_failed": sum(c["ufail"] for c in calls),
        "perf_well_human": sum(1 for c in calls if c["perf_well"]),
        "hard_halluc": sum(1 for c in calls if c["hard_h"]),
        "halluc_links": sum(1 for c in calls if c["halluc_link"]),
        "wa_overpromises": sum(1 for c in calls if c["wa_over"]),
        "stt_errors": sum(1 for c in calls if c["stt_err"] > 0),
        "llm_timeouts": sum(1 for c in calls if c["llm_to"] > 0),
        "disp_errors": sum(1 for c in calls if c["disp_err"] > 0),
        "p50_llm_ms": round(statistics.median(llms), 1) if llms else None,
        "p95_llm_ms": _pct(p95_llms or llms, 95),
        "p50_ttft_ms": round(statistics.median(ttfts), 1) if ttfts else None,
        "p50_stt_ms": round(statistics.median(stts), 1) if stts else None,
        "p95_stt_ms": _pct(stts, 95),
        "p50_tts_ttfb_ms": round(statistics.median(tts_ttfb), 1) if tts_ttfb else None,
        "p50_v2v_ms": round(statistics.median(v2vs), 1) if v2vs else None,
        "p95_v2v_ms": _pct(v2vs, 95),
        "cost_usd": round(sum(c["cost_usd"] for c in calls), 4),
        "sample_traces": sample_traces,
    }

    by_c: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in calls:
        by_c[c["circle"]].append(c)
    circles = [
        {
            "circle": circ,
            "all_connected": len(rows),
            "human_spoken": sum(1 for x in rows if x["is_human"]),
            "agreed": sum(1 for x in rows if x["agreed"]),
            "cbo_triggered": sum(1 for x in rows if x["cbo_trig"]),
            "booked": sum(1 for x in rows if x["booked"]),
            "cbo_perm_fail": sum(1 for x in rows if x["cbo_perm_fail"]),
            "gpp_missing_circle": sum(1 for x in rows if x["gpp_missing"]),
            "crm_400_fail": sum(1 for x in rows if x["crm_400"]),
            "uniq_tool_total": sum(x["utot"] for x in rows),
            "uniq_tool_failed": sum(x["ufail"] for x in rows),
            "perf_well_human": sum(1 for x in rows if x["perf_well"]),
            "hard_halluc": sum(1 for x in rows if x["hard_h"]),
        }
        for circ, rows in sorted(by_c.items(), key=lambda kv: -len(kv[1]))
    ]

    by_m: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in calls:
        by_m[c["model_family"]].append(c)
    models = []
    for mf, rows in sorted(by_m.items(), key=lambda kv: -len(kv[1])):
        ml = [x["p50_llm"] for x in rows if x["p50_llm"] is not None]
        mp = [x["p95_llm"] for x in rows if x["p95_llm"] is not None]
        models.append(
            {
                "model_family": mf,
                "all_connected": len(rows),
                "human_spoken": sum(1 for x in rows if x["is_human"]),
                "agreed": sum(1 for x in rows if x["agreed"]),
                "cbo_triggered": sum(1 for x in rows if x["cbo_trig"]),
                "booked": sum(1 for x in rows if x["booked"]),
                "cbo_perm_fail": sum(1 for x in rows if x["cbo_perm_fail"]),
                "crm_400_fail": sum(1 for x in rows if x["crm_400"]),
                "uniq_tool_total": sum(x["utot"] for x in rows),
                "uniq_tool_failed": sum(x["ufail"] for x in rows),
                "stt_errors": sum(1 for x in rows if x["stt_err"] > 0),
                "llm_timeouts": sum(1 for x in rows if x["llm_to"] > 0),
                "p50_llm_ms": round(statistics.median(ml), 1) if ml else None,
                "p95_llm_ms": _pct(mp or ml, 95),
            }
        )

    return summary, circles, models


def _rate(num: int, den: int) -> float:
    return (num / den * 100.0) if den > 0 else 0.0


def _delta_pp(cur: float, prev: float | None) -> str:
    if prev is None:
        return ""
    d = cur - prev
    sign = "+" if d >= 0 else ""
    return f" ({sign}{d:.1f}pp)"


def _delta_int(cur: int, prev: int | None) -> str:
    if prev is None:
        return ""
    d = cur - prev
    sign = "+" if d >= 0 else ""
    return f" ({sign}{d:,})"


def evaluate_alerts(
    summary: dict[str, Any],
    circles: list[dict[str, Any]],
    thresholds: AlertThresholds,
    langfuse_host: str = "",
) -> list[dict[str, Any]]:
    """Evaluate all 7 P0/P1 rules. Returns list of {key, severity, title, body}."""
    alerts: list[dict[str, Any]] = []
    dt = summary["date_ist"]
    hr = int(summary["hour_ist"])
    n_all = int(summary["all_connected"])
    samples = summary.get("sample_traces") or {}
    base = langfuse_host.rstrip("/")

    def _trace_lines(key: str) -> str:
        tids = samples.get(key) or []
        if not tids:
            return ""
        if base:
            return "\nTraces: " + ", ".join(f'<a href="{base}/traces/{t}">{t[:10]}…</a>' for t in tids[:3])
        return "\nTraces: " + ", ".join(f"<code>{t}</code>" for t in tids[:3])

    # 1. Zero-call dead-man's switch during active hours
    if n_all == 0 and thresholds.active_start_hour_ist <= hr < thresholds.active_end_hour_ist:
        alerts.append(
            {
                "key": f"ZERO_CALLS:{dt}:{hr}",
                "severity": "P0",
                "title": "Zero Outbound Calls Logged (Possible Dialer / Pipeline Outage)",
                "body": f"0 connected calls observed in {hr:02d}:00–{hr+1:02d}:00 IST on {dt}. Check dialer & Langfuse ingestion.",
            }
        )
        return alerts

    # 2. create_booking_order outage
    cbo_trig = int(summary["cbo_triggered"])
    cbo_fail = int(summary["cbo_perm_fail"])
    cbo_pct = _rate(cbo_fail, cbo_trig)
    if cbo_trig >= thresholds.cbo_min_attempts and cbo_pct > thresholds.cbo_fail_pct:
        alerts.append(
            {
                "key": f"CBO_OUTAGE:{dt}",
                "severity": "P0",
                "title": f"Booking API Failure Spike ({cbo_pct:.1f}%)",
                "body": f"<code>create_booking_order</code> failed on <b>{cbo_fail}/{cbo_trig}</b> triggered calls in {hr:02d}:00–{hr+1:02d}:00 IST (revenue leakage!).{_trace_lines('cbo_fail')}",
            }
        )

    # 3. Hallucinated booking link (immediate revenue recovery!)
    hl = int(summary["halluc_links"])
    if hl > 0:
        alerts.append(
            {
                "key": f"HALLUC_LINK:{dt}:{hr}",
                "severity": "P0",
                "title": f"Hallucinated Booking Link Sent ({hl} call{'s' if hl > 1 else ''})",
                "body": f"Bot verbally claimed payment link was sent without <code>create_booking_order == SUCCESS</code>. Follow up manually to save buyer.{_trace_lines('halluc_link')}",
            }
        )

    # 4. Global or Circle-Specific CRM 400 outage
    crm_pct = _rate(int(summary["crm_400_fail"]), n_all)
    bad_crm_circles = [
        (c["circle"], c["crm_400_fail"], c["all_connected"], _rate(c["crm_400_fail"], c["all_connected"]))
        for c in circles
        if c["circle"] != "UNKNOWN"
        and c["all_connected"] >= thresholds.circle_min_calls
        and _rate(c["crm_400_fail"], c["all_connected"]) > thresholds.circle_crm_400_pct
    ]
    if bad_crm_circles or (n_all >= 20 and crm_pct > thresholds.global_crm_400_pct):
        circ_txt = ", ".join(f"<b>{c}</b> {p:.0f}% ({f}/{n})" for c, f, n, p in sorted(bad_crm_circles, key=lambda x: -x[3])[:5])
        alerts.append(
            {
                "key": f"CRM_400:{dt}:{','.join(sorted(x[0] for x in bad_crm_circles)) or 'GLOBAL'}",
                "severity": "P0" if bad_crm_circles else "P1",
                "title": f"Disposition API HTTP 400 Spike ({crm_pct:.1f}% Global)",
                "body": (f"Impacted circles (&gt;{thresholds.circle_crm_400_pct:.0f}%): {circ_txt}" if circ_txt else f"{summary['crm_400_fail']}/{n_all} calls failed <code>submit_disposition_code</code>.") + _trace_lines("crm_400"),
            }
        )

    # 5. Circle-Specific missing circleId break
    bad_gpp = [
        (c["circle"], c["gpp_missing_circle"], c["all_connected"], _rate(c["gpp_missing_circle"], c["all_connected"]))
        for c in circles
        if c["circle"] != "UNKNOWN"
        and c["all_connected"] >= thresholds.circle_min_calls
        and _rate(c["gpp_missing_circle"], c["all_connected"]) > thresholds.circle_missing_id_pct
    ]
    if bad_gpp:
        circ_txt = ", ".join(f"<b>{c}</b> {p:.0f}% ({f}/{n})" for c, f, n, p in sorted(bad_gpp, key=lambda x: -x[3])[:5])
        alerts.append(
            {
                "key": f"MISSING_CIRCLE_ID:{dt}:{','.join(sorted(x[0] for x in bad_gpp))}",
                "severity": "P0",
                "title": "Missing circleId Spike (get_prospective_plans)",
                "body": f"Circles &gt;{thresholds.circle_missing_id_pct:.0f}%: {circ_txt}.{_trace_lines('gpp_missing_circle')}",
            }
        )

    # 6. Silent <10s drop-off spike
    lt10_pct = _rate(int(summary["lt10s_calls"]), n_all)
    if n_all >= thresholds.silent_min_calls and lt10_pct > thresholds.silent_lt10s_pct:
        alerts.append(
            {
                "key": f"SILENT_SPIKE:{dt}",
                "severity": "P1",
                "title": f"High &lt;10s Silent Drop-Off Spike ({lt10_pct:.1f}%)",
                "body": f"{summary['lt10s_calls']}/{n_all} connected calls dropped in &lt;10s during {hr:02d}:00–{hr+1:02d}:00 IST.",
            }
        )

    # 7. STT WS / LLM Timeout / V2V Latency degradation
    stt_e = int(summary["stt_errors"])
    llm_t = int(summary["llm_timeouts"])
    p95_v2v = summary.get("p95_v2v_ms")
    deg_parts = []
    if stt_e >= thresholds.stt_ws_errors_min:
        deg_parts.append(f"ElevenLabs STT WS errors: <b>{stt_e}</b>")
    if llm_t >= thresholds.llm_timeouts_min:
        deg_parts.append(f"LLM &gt;7s timeouts: <b>{llm_t}</b>")
    if isinstance(p95_v2v, (int, float)) and p95_v2v > thresholds.p95_v2v_ms_max:
        deg_parts.append(f"P95 Voice-to-Voice: <b>{p95_v2v:.0f} ms</b>")
    if deg_parts:
        alerts.append(
            {
                "key": f"STACK_DEGRADATION:{dt}:{hr}",
                "severity": "P1",
                "title": "STT / LLM / Latency Degradation",
                "body": "; ".join(deg_parts) + f" in {hr:02d}:00–{hr+1:02d}:00 IST.",
            }
        )

    return alerts


def format_alert_message(dt: str, hr: int, alerts: list[dict[str, Any]], window_label: str | None = None) -> str:
    p0_cnt = sum(1 for a in alerts if a["severity"] == "P0")
    header_icon = "🚨" if p0_cnt else "⚠️"
    lbl = window_label or f"{hr:02d}:00–{hr+1:02d}:00 IST"
    lines = [
        f"{header_icon} <b>Wi-Fi Voice Bot Alert — {html.escape(dt)} ({html.escape(lbl)})</b>",
        "",
    ]
    for a in alerts:
        badge = "🔴 <b>[P0]</b>" if a["severity"] == "P0" else "🟠 <b>[P1]</b>"
        lines.append(f"{badge} <b>{a['title']}</b>")
        lines.append(a["body"])
        lines.append("")
    return "\n".join(lines).strip()


def get_tech_alert_metrics(
    store: MetricsStore,
    summary: dict[str, Any],
    circles: list[dict[str, Any]],
    models: list[dict[str, Any]],
    thresholds: AlertThresholds | None = None,
    langfuse_host: str = "",
) -> dict[str, Any]:
    """Expose technical/infrastructure alert metrics for a separate engineering alert.

    Kept decoupled from the leadership digest (Step 7) so Disposition API HTTP 400s,
    missing circleId failures, and raw tool/API errors can be routed to an engineering
    channel without cluttering leadership updates.
    """
    dt = summary["date_ist"]
    hr = int(summary["hour_ist"])
    cum_today = store.get_cumulative_summary(dt, hr)
    cum_circ_today = store.get_cumulative_circles(dt, hr)
    cum_models = store.get_cumulative_models(dt, hr)
    th = thresholds or AlertThresholds.from_env()

    c_all = int(cum_today["all_connected"])
    h_all = int(summary["all_connected"])

    per_circle_tech = {
        code: {
            "calls": int(c["all_connected"]),
            "disposition_400_count": int(c["crm_400_fail"]),
            "disposition_400_pct": round(_rate(int(c["crm_400_fail"]), int(c["all_connected"])), 1),
            "missing_circle_id_count": int(c["gpp_missing_circle"]),
            "missing_circle_id_pct": round(_rate(int(c["gpp_missing_circle"]), int(c["all_connected"])), 1),
            "cbo_triggered": int(c["cbo_triggered"]),
            "cbo_perm_fail": int(c["cbo_perm_fail"]),
            "unique_tool_failed": int(c["uniq_tool_failed"]),
            "unique_tool_total": int(c["uniq_tool_total"]),
        }
        for code, c in cum_circ_today.items()
    }

    per_model_tech = {
        m["model_family"]: {
            "calls": int(m["all_connected"]),
            "disposition_400_count": int(m["crm_400_fail"]),
            "disposition_400_pct": round(_rate(int(m["crm_400_fail"]), int(m["all_connected"])), 1),
            "unique_tool_failed": int(m["uniq_tool_failed"]),
            "unique_tool_total": int(m["uniq_tool_total"]),
            "stt_errors": int(m["stt_errors"]),
            "llm_timeouts": int(m["llm_timeouts"]),
        }
        for m in cum_models
    }

    return {
        "date_ist": dt,
        "hour_ist": hr,
        "day_disposition_400_count": int(cum_today["crm_400_fail"]),
        "day_disposition_400_pct": round(_rate(int(cum_today["crm_400_fail"]), c_all), 1),
        "hour_disposition_400_count": int(summary["crm_400_fail"]),
        "hour_disposition_400_pct": round(_rate(int(summary["crm_400_fail"]), h_all), 1),
        "day_missing_circle_id_count": int(cum_today["gpp_missing_circle"]),
        "day_missing_circle_id_pct": round(_rate(int(cum_today["gpp_missing_circle"]), c_all), 1),
        "hour_missing_circle_id_count": int(summary["gpp_missing_circle"]),
        "hour_missing_circle_id_pct": round(_rate(int(summary["gpp_missing_circle"]), h_all), 1),
        "day_cbo_triggered": int(cum_today["cbo_triggered"]),
        "day_cbo_perm_fail": int(cum_today["cbo_perm_fail"]),
        "day_unique_tool_failed": int(cum_today["uniq_tool_failed"]),
        "day_unique_tool_total": int(cum_today["uniq_tool_total"]),
        "per_circle": per_circle_tech,
        "per_model": per_model_tech,
        "evaluated_alerts": evaluate_alerts(summary, circles, th, langfuse_host=langfuse_host),
    }


def _backfill_lead_models_from_langfuse(
    store: MetricsStore,
    report_date: str,
    window_end_hour: int,
    env_file: Path,
) -> None:
    """One-time fast backfill of leadId/orderId -> GPT-4.1|Gemini for today & yesterday when a paid order is uncached."""
    try:
        cfg = AppConfig.from_env(env_file, require_langfuse=True)
    except Exception:
        return
    day_dt = datetime.strptime(report_date, "%Y-%m-%d").replace(tzinfo=IST)
    start_utc = (day_dt - timedelta(days=1)).replace(hour=8).astimezone(timezone.utc)
    end_utc = (day_dt + timedelta(hours=max(1, window_end_hour + 1))).astimezone(timezone.utc)
    mapping: dict[str, str] = {}
    try:
        with httpx.Client(
            base_url=cfg.base_url,
            auth=(cfg.langfuse_public_key, cfg.langfuse_secret_key),
            verify=cfg.verify_ssl,
            trust_env=cfg.trust_env,
            timeout=httpx.Timeout(connect=15.0, read=45.0, write=15.0, pool=15.0),
        ) as client:
            for tname in ("get_wifi_lead_details", "create_booking_order"):
                cursor = None
                while True:
                    params: dict[str, Any] = {
                        "limit": 1000,
                        "type": "TOOL",
                        "name": tname,
                        "fromStartTime": start_utc.isoformat().replace("+00:00", "Z"),
                        "toStartTime": end_utc.isoformat().replace("+00:00", "Z"),
                        "fields": "core,basic,io,metadata",
                    }
                    if cursor:
                        params["cursor"] = cursor
                    payload = _request_with_retry(client, "/api/public/v2/observations", params)
                    batch = payload.get("data", [])
                    if not batch:
                        break
                    for o in batch:
                        meta = o.get("metadata") or {}
                        wf = str(meta.get("workflowId") or "") if isinstance(meta, dict) else ""
                        short_m = "Gemini" if wf == "6b112f4d6acec92878924cdc" else "GPT-4.1"
                        if tname == "get_wifi_lead_details":
                            inp_p = a29.safe_parse_obj(o.get("input"))
                            if isinstance(inp_p, dict) and inp_p.get("leadId"):
                                mapping[str(inp_p["leadId"]).strip()] = short_m
                        else:
                            out_raw = a29.safe_parse_obj(o.get("output"))
                            inner = a29.safe_parse_obj(out_raw.get("content")) if isinstance(out_raw, dict) and "content" in out_raw else out_raw
                            if isinstance(inner, dict) and inner.get("orderId"):
                                mapping[str(inner["orderId"]).strip()] = short_m
                    cursor = (payload.get("meta") or {}).get("cursor")
                    if not cursor:
                        break
        if mapping:
            store.upsert_lead_models(mapping, report_date)
    except Exception:
        pass


def format_hourly_digest(
    store: MetricsStore,
    summary: dict[str, Any],
    circles: list[dict[str, Any]],
    models: list[dict[str, Any]],
    alerts: list[dict[str, Any]] | None = None,
    is_eod: bool = False,
) -> str:
    """Build the leadership-focused day-to-date hourly Telegram update (HTML <pre>)."""
    dt = summary["date_ist"]
    hr = int(summary["hour_ist"])
    prev_dt = (datetime.strptime(dt, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")

    # Day-to-date cumulative metrics through report hour vs. yesterday's exact same cumulative window
    cum_today = store.get_cumulative_summary(dt, hr)
    cum_prev = store.get_cumulative_summary(prev_dt, hr)
    cum_circ_today = store.get_cumulative_circles(dt, hr)
    cum_circ_prev = store.get_cumulative_circles(prev_dt, hr)
    cum_models = store.get_cumulative_models(dt, hr)

    has_yesterday = int(cum_prev["all_connected"]) > 0

    now_ist = datetime.now(IST)
    win_start_dt = datetime.strptime(dt, "%Y-%m-%d").replace(hour=hr, tzinfo=IST)
    win_end_dt = win_start_dt + timedelta(hours=1)
    is_mid_hour = (not is_eod) and (win_start_dt <= now_ist < win_end_dt)

    if is_mid_hour:
        window_end_hour = now_ist.hour
        window_end_minute = now_ist.minute
        next_update_is_next_day = False
        next_update_hour = hr + 1
    else:
        window_end_hour = hr + 1
        window_end_minute = 0
        next_update_is_next_day = is_eod or window_end_hour >= 21
        next_update_hour = FIRST_DIGEST_HOUR_IST if next_update_is_next_day else window_end_hour + 1

    # Fetch TaskManager PROD payment counts using exact user SQL (gracefully returns None if unconfigured)
    env_file = Path(__file__).resolve().parents[3] / ".env"
    payments = fetch_taskmanager_payments(
        report_date=dt,
        window_end_hour=window_end_hour,
        window_end_minute=window_end_minute,
        env_file=env_file if env_file.exists() else None,
    )

    circle_rows: list[CircleRow] = []
    for code, c in cum_circ_today.items():
        if code == "UNKNOWN":
            continue
        p = cum_circ_prev.get(code)
        circle_rows.append(
            CircleRow(
                code=code,
                calls=int(c["all_connected"]),
                spoke=int(c["human_spoken"]),
                bookings=int(c["booked"]),
                paid=payments.today_by_circle.get(code, 0) if payments is not None else None,
                y_spoke=int(p["human_spoken"]) if p and int(p["human_spoken"]) > 0 else None,
                y_bookings=int(p["booked"]) if p and int(p["human_spoken"]) > 0 else None,
            )
        )

    # Extract GPT-4.1 and Gemini cumulative stats (using median/P50 LLM reply time in seconds)
    gpt_stats = ModelStats("GPT-4.1", 0, 0, 0, None)
    gem_stats = ModelStats("Gemini", 0, 0, 0, None)
    for m in cum_models:
        rep_sec = round(float(m["p50_llm_ms"]) / 1000.0, 1) if m.get("p50_llm_ms") else None
        is_gem = "Gemini" in m["model_family"]
        st = ModelStats(
            name="Gemini" if is_gem else "GPT-4.1",
            calls=int(m["all_connected"]),
            spoke=int(m["human_spoken"]),
            bookings=int(m["booked"]),
            reply_sec=rep_sec,
        )
        if is_gem:
            gem_stats = st
        else:
            gpt_stats = st

    # Last-hour reply delay uses median (P50) voice-to-voice delay (falls back to P50 LLM latency if V2V absent)
    raw_last_lat_ms = summary.get("p50_v2v_ms") or summary.get("p50_llm_ms")
    last_hr_latency_sec = round(float(raw_last_lat_ms) / 1000.0, 1) if raw_last_lat_ms else None

    digest_data = LeadershipDigestData(
        report_date=dt,
        window_end_hour=window_end_hour,
        window_end_minute=window_end_minute,
        answered=int(cum_today["all_connected"]),
        spoke=int(cum_today["human_spoken"]),
        silent=int(cum_today["silent_calls"]),
        voicemail=int(cum_today["voicemail_calls"]),
        agreed=int(cum_today["agreed"]),
        bookings=int(cum_today["booked"]),
        drop10s_count=int(cum_today["lt10s_calls"]),
        bot_accurate_count=int(cum_today["perf_well_human"]),
        hallucinations=int(cum_today["hard_halluc"]),
        false_link_claims=int(cum_today["halluc_links"]),
        cbo_link_fail_counter=int(cum_today["cbo_perm_fail"]),
        y_answered=int(cum_prev["all_connected"]) if has_yesterday else None,
        y_spoke=int(cum_prev["human_spoken"]) if has_yesterday else None,
        y_silent=int(cum_prev["silent_calls"]) if has_yesterday else None,
        y_voicemail=int(cum_prev["voicemail_calls"]) if has_yesterday else None,
        y_agreed=int(cum_prev["agreed"]) if has_yesterday else None,
        y_bookings=int(cum_prev["booked"]) if has_yesterday else None,
        y_drop10s_count=int(cum_prev["lt10s_calls"]) if has_yesterday else None,
        paid=payments.today_total if payments is not None else None,
        y_paid=payments.yesterday_total if payments is not None else None,
        circles=circle_rows,
        gpt=gpt_stats,
        gemini=gem_stats,
        last_hr_latency_sec=last_hr_latency_sec,
        speech_drops=int(cum_today["stt_errors"]),
        timeouts=int(cum_today["llm_timeouts"]),
        hours_elapsed=max(1, window_end_hour - ACTIVE_START_HOUR_IST),
        next_update_hour=next_update_hour,
        next_update_minute=5,
        next_update_is_next_day=next_update_is_next_day,
    )
    return render_leadership_digest(digest_data)


def format_executive_scorecard(
    store: MetricsStore,
    summary: dict[str, Any],
    circles: list[dict[str, Any]],
    models: list[dict[str, Any]],
) -> str:
    """Build the Executive Scorecard Telegram update (HTML <pre>) with rolling 3-day stability."""
    dt = summary["date_ist"]
    hr = int(summary["hour_ist"])
    prev_dt = (datetime.strptime(dt, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")

    cum_today = store.get_cumulative_summary(dt, hr)
    cum_circ_today = store.get_cumulative_circles(dt, hr)
    cum_circ_prev = store.get_cumulative_circles(prev_dt, hr)
    three_day = store.get_multi_day_summary(dt, hr, num_days=3)

    now_ist = datetime.now(IST)
    win_start_dt = datetime.strptime(dt, "%Y-%m-%d").replace(hour=hr, tzinfo=IST)
    win_end_dt = win_start_dt + timedelta(hours=1)
    is_mid_hour = win_start_dt <= now_ist < win_end_dt

    if is_mid_hour:
        window_end_hour = now_ist.hour
        window_end_minute = now_ist.minute
    else:
        window_end_hour = hr + 1
        window_end_minute = 0

    env_file = Path(__file__).resolve().parents[3] / ".env"
    payments = fetch_taskmanager_payments(
        report_date=dt,
        window_end_hour=window_end_hour,
        window_end_minute=window_end_minute,
        env_file=env_file if env_file.exists() else None,
    )

    circle_rows: list[CircleRow] = []
    for code, c in cum_circ_today.items():
        if code == "UNKNOWN":
            continue
        p = cum_circ_prev.get(code)
        circle_rows.append(
            CircleRow(
                code=code,
                calls=int(c["all_connected"]),
                spoke=int(c["human_spoken"]),
                bookings=int(c["booked"]),
                paid=payments.today_by_circle.get(code, 0) if payments is not None else None,
                y_spoke=int(p["human_spoken"]) if p and int(p["human_spoken"]) > 0 else None,
                y_bookings=int(p["booked"]) if p and int(p["human_spoken"]) > 0 else None,
            )
        )

    scorecard_data = ExecutiveScorecardData(
        report_date=dt,
        window_end_hour=window_end_hour,
        window_end_minute=window_end_minute,
        answered=int(cum_today["all_connected"]),
        spoke=int(cum_today["human_spoken"]),
        engaged=int(cum_today["engaged_calls"]),
        agreed=int(cum_today["agreed"]),
        cbo_triggered=int(cum_today["cbo_triggered"]),
        bookings=int(cum_today["booked"]),
        hard_halluc=int(cum_today["hard_halluc"]),
        halluc_links=int(cum_today["halluc_links"]),
        stt_errors=int(cum_today["stt_errors"]),
        llm_timeouts=int(cum_today["llm_timeouts"]),
        paid=payments.today_total if payments is not None else None,
        circles=circle_rows,
        three_day_start_date=str(three_day["start_date_ist"]),
        three_day_end_date=str(three_day["end_date_ist"]),
        three_day_calls=int(three_day["all_connected"]),
        three_day_conversations=int(three_day["human_spoken"]),
        three_day_bookings=int(three_day["booked"]),
        three_day_stt_errors=int(three_day["stt_errors"]),
        three_day_llm_timeouts=int(three_day["llm_timeouts"]),
        three_day_hard_halluc=int(three_day["hard_halluc"]),
        hours_elapsed=max(1, window_end_hour - ACTIVE_START_HOUR_IST),
    )
    return render_executive_scorecard(scorecard_data)
