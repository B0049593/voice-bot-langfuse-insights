"""Seed SQLite alerting history DB (data/alerts/metrics_history.db) from existing 15–29 Dec datasets."""

from __future__ import annotations

import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path("/Users/B0049593/voice-bot-langfuse-insights")
sys.path.insert(0, str(ROOT / "src"))

from voice_insights.alerting.store import MetricsStore

CSV_14D = ROOT / "reports/2026-12-15_to_28/calls_analyzed_14d.csv"
CSV_29D = ROOT / "reports/2026-12-29_full_day/calls_analyzed.csv"
HOURLY_29D = ROOT / "reports/2026-12-29_full_day/hourly_trends.csv"
RAW_OBS_29D = ROOT / "data/2026-12-29_full_day/raw_observations.jsonl"
DB_PATH = ROOT / "data/alerts/metrics_history.db"


def _has_flag(fl: str, sub: str) -> bool:
    return sub.lower() in (fl or "").lower()


def _p(vals: list[float], pct: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return round(s[idx], 1)


def load_29dec_circle_map() -> dict[str, str]:
    cmap: dict[str, str] = {}
    if not RAW_OBS_29D.exists():
        return cmap
    with RAW_OBS_29D.open("r", encoding="utf-8") as f:
        for line in f:
            o = json.loads(line)
            sid = o.get("sessionId")
            if not sid or sid in cmap:
                continue
            meta = o.get("metadata")
            if isinstance(meta, dict) and meta.get("circle"):
                cmap[str(sid)] = str(meta["circle"]).strip()
    return cmap


def load_29dec_hourly_v2v() -> dict[int, tuple[float | None, float | None]]:
    out: dict[int, tuple[float | None, float | None]] = {}
    if not HOURLY_29D.exists():
        return out
    with HOURLY_29D.open("r", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            hr = int(r["hour_ist"].split(":")[0])
            p50 = float(r["p50_v2v_ms"]) if r.get("p50_v2v_ms") else None
            p95 = float(r["p95_v2v_ms"]) if r.get("p95_v2v_ms") else None
            out[hr] = (p50, p95)
    return out


def normalize_row(r: dict[str, str], is_29: bool, circle_map_29: dict[str, str]) -> dict[str, Any]:
    fl = r.get("misbehavior_flags", "")
    is_human = (r["is_connected_human"] == "True") if is_29 else (r["is_human_spoken"] == "True")
    outcome = r["outcome"]
    booked = (r["booking_link_sent_confirmed"] == "True") if is_29 else (r["booking_sent"] == "True")
    cbo_trig = (r["booking_link_triggered"] == "True") if is_29 else (r["booking_triggered"] == "True")
    cbo_perm_fail = cbo_trig and not booked
    gpp_fail = (r["gpp_failed_missing_circle"] == "True") if is_29 else (r["gpp_missing_circle"] == "True")
    crm_fail = (int(r["sdc_errors"]) > 0 and r["sdc_succeeded"] != "True") if is_29 else (r["crm_400_fail"] == "True")
    hard_h = any(
        _has_flag(fl, x)
        for x in [
            "Hallucinated booking link",
            "Bot verbally claimed link sent without tool success",
            "Falsely claimed",
            "Unverified speed claim",
        ]
    )
    halluc_link = _has_flag(fl, "Hallucinated booking link") or _has_flag(
        fl, "Bot verbally claimed link sent without tool success"
    )
    wa_o = _has_flag(fl, "Promised WhatsApp payment link")
    poor_q = any(
        _has_flag(fl, x)
        for x in ["Failed to answer user query", "Repeated identical bot response", "Continued pitching after"]
    )
    cbo_fail_any = int(r["cbo_failures"]) > 0 if is_29 else (r["cbo_perm_fail"] == "True" or _has_flag(fl, "create_booking_order failed"))
    missed = outcome == "Agreed for Connection – Link Failed / Not Triggered"
    perf_well = is_human and not (hard_h or missed or cbo_fail_any or wa_o or poor_q)
    dur = float(r["duration_seconds"]) if r.get("duration_seconds") else 0.0
    circle = circle_map_29.get(r["session_id"], "UNKNOWN") if is_29 else (r.get("circle") or "UNKNOWN")

    return {
        "date_ist": r["date_ist"],
        "hour_ist": int(r["hour_ist"]),
        "trace_id": r["trace_id"],
        "circle": circle,
        "model_family": r["live_model_family"],
        "is_human": is_human,
        "is_silent": (not is_human) and (outcome != "Voicemail / Answering Machine / IVR"),
        "is_vm": (not is_human) and (outcome == "Voicemail / Answering Machine / IVR"),
        "is_engaged": r["is_engaged"] == "True",
        "lt10": dur < 10.0,
        "agreed": r["agreed"] == "True",
        "cbo_trig": cbo_trig,
        "booked": booked,
        "cbo_perm_fail": cbo_perm_fail,
        "gpp_fail": gpp_fail,
        "crm_fail": crm_fail,
        "utot": int(r.get("unique_tool_total") or r.get("uniq_tool_total") or 0),
        "ufail": int(r.get("unique_tool_failed") or r.get("uniq_tool_failed") or 0),
        "perf_well": perf_well,
        "hard_h": hard_h,
        "halluc_link": halluc_link,
        "wa_o": wa_o,
        "stt_err": int(r.get("stt_errors") or 0),
        "llm_to": int(r.get("llm_timeouts") or 0),
        "disp_err": int(r.get("disp_errors") or 0),
        "p50_llm": float(r["p50_llm_ms"]) if r.get("p50_llm_ms") else None,
        "p95_llm": float(r["p95_llm_ms"]) if r.get("p95_llm_ms") else None,
        "p50_ttft": float(r["p50_ttft_ms"]) if r.get("p50_ttft_ms") else None,
        "p50_stt": float(r["p50_stt_ms"]) if r.get("p50_stt_ms") else None,
        "p50_v2v": float(r["p50_v2v_ms"]) if r.get("p50_v2v_ms") else None,
        "cost_usd": float(r.get("total_cost_usd") or 0.0),
    }


def main() -> int:
    store = MetricsStore(DB_PATH)
    circle_map_29 = load_29dec_circle_map()
    v2v_29 = load_29dec_hourly_v2v()
    buckets: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)

    with CSV_14D.open("r", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            row = normalize_row(r, is_29=False, circle_map_29=circle_map_29)
            buckets[(row["date_ist"], row["hour_ist"])].append(row)

    with CSV_29D.open("r", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            row = normalize_row(r, is_29=True, circle_map_29=circle_map_29)
            buckets[(row["date_ist"], row["hour_ist"])].append(row)

    for (dt, hr), rows in sorted(buckets.items()):
        llms = [x["p50_llm"] for x in rows if x["p50_llm"] is not None]
        p95s = [x["p95_llm"] for x in rows if x["p95_llm"] is not None]
        ttfts = [x["p50_ttft"] for x in rows if x["p50_ttft"] is not None]
        stts = [x["p50_stt"] for x in rows if x["p50_stt"] is not None]
        v2vs = [x["p50_v2v"] for x in rows if x["p50_v2v"] is not None]

        p50_v2v = round(statistics.median(v2vs), 1) if v2vs else None
        p95_v2v = _p(v2vs, 95)
        if dt == "2026-12-29" and hr in v2v_29:
            p50_v2v, p95_v2v = v2v_29[hr]

        sample_traces = {
            "cbo_fail": [x["trace_id"] for x in rows if x["cbo_perm_fail"]][:3],
            "halluc_link": [x["trace_id"] for x in rows if x["halluc_link"]][:3],
            "crm_400": [x["trace_id"] for x in rows if x["crm_fail"]][:3],
            "gpp_missing_circle": [x["trace_id"] for x in rows if x["gpp_fail"]][:3],
        }

        summary = {
            "date_ist": dt,
            "hour_ist": hr,
            "all_connected": len(rows),
            "human_spoken": sum(1 for x in rows if x["is_human"]),
            "silent_calls": sum(1 for x in rows if x["is_silent"]),
            "voicemail_calls": sum(1 for x in rows if x["is_vm"]),
            "engaged_calls": sum(1 for x in rows if x["is_engaged"]),
            "lt10s_calls": sum(1 for x in rows if x["lt10"]),
            "agreed": sum(1 for x in rows if x["agreed"]),
            "cbo_triggered": sum(1 for x in rows if x["cbo_trig"]),
            "booked": sum(1 for x in rows if x["booked"]),
            "cbo_perm_fail": sum(1 for x in rows if x["cbo_perm_fail"]),
            "gpp_missing_circle": sum(1 for x in rows if x["gpp_fail"]),
            "crm_400_fail": sum(1 for x in rows if x["crm_fail"]),
            "uniq_tool_total": sum(x["utot"] for x in rows),
            "uniq_tool_failed": sum(x["ufail"] for x in rows),
            "perf_well_human": sum(1 for x in rows if x["perf_well"]),
            "hard_halluc": sum(1 for x in rows if x["hard_h"]),
            "halluc_links": sum(1 for x in rows if x["halluc_link"]),
            "wa_overpromises": sum(1 for x in rows if x["wa_o"]),
            "stt_errors": sum(1 for x in rows if x["stt_err"] > 0),
            "llm_timeouts": sum(1 for x in rows if x["llm_to"] > 0),
            "disp_errors": sum(1 for x in rows if x["disp_err"] > 0),
            "p50_llm_ms": round(statistics.median(llms), 1) if llms else None,
            "p95_llm_ms": _p(p95s or llms, 95),
            "p50_ttft_ms": round(statistics.median(ttfts), 1) if ttfts else None,
            "p50_stt_ms": round(statistics.median(stts), 1) if stts else None,
            "p95_stt_ms": _p(stts, 95),
            "p50_tts_ttfb_ms": None,
            "p50_v2v_ms": p50_v2v,
            "p95_v2v_ms": p95_v2v,
            "cost_usd": round(sum(x["cost_usd"] for x in rows), 4),
            "sample_traces": sample_traces,
        }

        by_c: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for x in rows:
            by_c[x["circle"]].append(x)
        circles = [
            {
                "circle": c,
                "all_connected": len(cr),
                "human_spoken": sum(1 for x in cr if x["is_human"]),
                "agreed": sum(1 for x in cr if x["agreed"]),
                "cbo_triggered": sum(1 for x in cr if x["cbo_trig"]),
                "booked": sum(1 for x in cr if x["booked"]),
                "cbo_perm_fail": sum(1 for x in cr if x["cbo_perm_fail"]),
                "gpp_missing_circle": sum(1 for x in cr if x["gpp_fail"]),
                "crm_400_fail": sum(1 for x in cr if x["crm_fail"]),
                "uniq_tool_total": sum(x["utot"] for x in cr),
                "uniq_tool_failed": sum(x["ufail"] for x in cr),
                "perf_well_human": sum(1 for x in cr if x["perf_well"]),
                "hard_halluc": sum(1 for x in cr if x["hard_h"]),
            }
            for c, cr in by_c.items()
        ]

        by_m: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for x in rows:
            by_m[x["model_family"]].append(x)
        models = []
        for mf, mr in by_m.items():
            m_llms = [x["p50_llm"] for x in mr if x["p50_llm"] is not None]
            m_p95s = [x["p95_llm"] for x in mr if x["p95_llm"] is not None]
            models.append(
                {
                    "model_family": mf,
                    "all_connected": len(mr),
                    "human_spoken": sum(1 for x in mr if x["is_human"]),
                    "agreed": sum(1 for x in mr if x["agreed"]),
                    "cbo_triggered": sum(1 for x in mr if x["cbo_trig"]),
                    "booked": sum(1 for x in mr if x["booked"]),
                    "cbo_perm_fail": sum(1 for x in mr if x["cbo_perm_fail"]),
                    "crm_400_fail": sum(1 for x in mr if x["crm_fail"]),
                    "uniq_tool_total": sum(x["utot"] for x in mr),
                    "uniq_tool_failed": sum(x["ufail"] for x in mr),
                    "stt_errors": sum(1 for x in mr if x["stt_err"] > 0),
                    "llm_timeouts": sum(1 for x in mr if x["llm_to"] > 0),
                    "p50_llm_ms": round(statistics.median(m_llms), 1) if m_llms else None,
                    "p95_llm_ms": _p(m_p95s or m_llms, 95),
                }
            )

        store.upsert_hour(summary, circles, models)

    print(f"Seeded {len(buckets)} hourly buckets (15–29 Dec) into {DB_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
