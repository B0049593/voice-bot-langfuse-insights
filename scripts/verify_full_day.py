"""Verify missed conversions, false link claims, and notable trace examples on the full-day till-4PM dataset."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

data_dir = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_till_1600")
summary = json.loads((data_dir / "analysis_summary.json").read_text(encoding="utf-8"))
calls = json.loads((data_dir / "calls_structured.json").read_text(encoding="utf-8"))

print("=== SUMMARY OVERVIEW ===")
print(json.dumps({
    "window": summary["window"],
    "funnel": summary["funnel"],
    "duration_sources": summary["duration_sources"],
    "duration_buckets": summary["duration_buckets"],
    "outcomes": summary["outcomes"],
    "declined_subcounts": summary["declined_subcounts"],
    "calls_with_in_call_misbehavior": summary["calls_with_in_call_misbehavior"],
    "calls_with_any_misbehavior": summary["calls_with_any_misbehavior"],
    "total_cost_logged_usd": summary["total_cost_logged_usd"],
}, indent=2, ensure_ascii=False))

print("\n=== TOOL RELIABILITY ===")
for tr in summary["tool_reliability"]:
    print(f"  {tr['tool']:36s} | uniq={tr['unique_requests']:4d} | ok={tr['unique_succeeded']:4d} (1st={tr['unique_first_try']}, retry={tr['unique_recovered_retry']}) | fail={tr['unique_failed']:4d} ({tr['unique_success_rate_pct']:5.1f}%) | raw={tr['raw_invocations']} ({tr['raw_ok']}/{tr['raw_err']})")

print("\n=== HOURLY BREAKDOWN ===")
for h in summary["hourly_breakdown"]:
    print(f"  {h['hour_ist']} | calls={h['total_calls']:4d} | conn={h['connected_human']:3d} | agreed={h['agreed']:3d} | sent={h['booking_link_sent']:3d} ({h['conv_connected_pct']:5.1f}% conn) | disp400={h['disp_400_failed']:3d}")

print("\n=== MODEL COMPARISON ===")
print(json.dumps(summary["model_comparison"], indent=2, ensure_ascii=False))

print("\n=== MISBEHAVIOR SUMMARY ===")
print(json.dumps(summary["misbehavior_summary"], indent=2, ensure_ascii=False))

print("\n=== DETACHED V3 SCORES ===")
print(json.dumps(summary["detached_v3_score_stats"], indent=2, ensure_ascii=False))

print("\n=== CHECK ALL MISSED CONVERSIONS (Agreed - Link Failed / Not Triggered) ===")
missed = [c for c in calls if c["outcome"] == "Agreed for Connection – Link Failed / Not Triggered"]
print(f"Total flagged missed conversions: {len(missed)}")
for c in missed:
    u_last = [t["text"][:130] for t in c["transcript_anonymized"] if t["role"] == "user"][-3:]
    print(f"  sess={c['session_id']} | trace={c['trace_id']} | {c['live_model_family'][:7]} | dur={c['duration_seconds']}s | cbo={c['cbo_attempts']}/{c['cbo_failures']} | claimed={c['bot_claimed_link_sent']} | disp={c['airtel_disp_code']} | bc={c['book_check_action']} | u_last={u_last}")

print("\n=== BOOKING CONFIRMED BUT CRM DISP != DISP_CONV_PAYTRIG ===")
bad_crm = [c for c in calls if c["booking_link_sent_confirmed"] and c["airtel_disp_code"] != "DISP_CONV_PAYTRIG"]
print(f"Count: {len(bad_crm)} -> {Counter(c['airtel_disp_code'] for c in bad_crm)}")

print("\n=== BOT CLAIMED LINK SENT WITHOUT TOOL SUCCESS ===")
for c in calls:
    if c["bot_claimed_link_sent"] and not c["booking_link_sent_confirmed"]:
        b_hits = [t["text"][:160] for t in c["transcript_anonymized"] if t["role"] == "bot"][-3:]
        print(f"  sess={c['session_id']} | trace={c['trace_id']} | {c['live_model_family'][:7]} | cbo={c['cbo_attempts']}/{c['cbo_failures']} | bc={c['book_check_action']} | bots={b_hits}")

print("\n=== TOP IDEAL CALLS (2 GPT-4.1, 2 GEMINI) ===")
ideals = [c for c in calls if c["booking_link_sent_confirmed"] and c["cbo_failures"] == 0 and c["sdc_errors"] == 0]
for fam in ("GPT-4.1 (gpt-4.1-wifi-bot)", "Gemini (gemini-3.5-flash)"):
    sub = [c for c in ideals if c["live_model_family"] == fam]
    sub.sort(key=lambda x: (x["tts_bargeins"], x["stt_low_conf_count"], x["duration_seconds"] or 999))
    for c in sub[:2]:
        rec = [r for r in c["cbo_records"] if r["success"]][0]
        print(f"  [IDEAL {fam[:7]}] trace={c['trace_id']} | sess={c['session_id']} | dur={c['duration_seconds']}s | p50_llm={c['p50_llm_ms']}ms | order={rec['order_id']} | wa={rec['whatsapp_send']} | summary={c['summary']}")
