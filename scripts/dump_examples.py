"""Dump verified anonymized trace_id examples for report.md."""

from __future__ import annotations

import json
from pathlib import Path

data_dir = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_0900-1100")
summary = json.loads((data_dir / "analysis_summary.json").read_text(encoding="utf-8"))
calls = json.loads((data_dir / "calls_structured.json").read_text(encoding="utf-8"))
by_sid = {c["session_id"]: c for c in calls}

print("=== FUNNEL ===")
print(json.dumps(summary["funnel"], indent=2))
print("buffer:", summary["total_sessions_in_raw_buffer"], "excluded:", summary["excluded_outside_9_to_11_ist"], "orphans:", summary["orphan_observations_without_session"])

print("\n=== IDEAL SUCCESSFUL CALLS ===")
ideals = [c for c in calls if c["booking_link_sent_confirmed"] and c["cbo_failures"] == 0 and c["sdc_errors"] == 0]
for fam in ("GPT-4.1 (gpt-4.1-wifi-bot)", "Gemini (gemini-3.5-flash)"):
    sub = [c for c in ideals if c["live_model_family"] == fam]
    sub.sort(key=lambda x: (x["tts_bargeins"], x["stt_low_conf_count"], x["duration_seconds"] or 999))
    for c in sub[:2]:
        rec = [r for r in c["cbo_records"] if r["success"]][0]
        print(
            f"\n[IDEAL {fam[:7]}] trace={c['trace_id']} | sess={c['session_id']} | dur={c['duration_seconds']}s | "
            f"p50_llm={c['p50_llm_ms']}ms | order={rec['order_id']} | amt={rec['payment_amount']} | wa={rec['whatsapp_send']}"
        )
        for t in c["transcript_anonymized"][:10]:
            print(f"  {t['role']:4s}: {t['text'][:240]}")

vm_longest = sorted(
    [c for c in calls if c["outcome"] == "Voicemail / Answering Machine / IVR"],
    key=lambda x: -(x["duration_seconds"] or 0),
)[0]
spd_call = next(
    (c for c in calls if any("Unverified speed" in f for f in c["misbehaviors_by_cat"]["2_incorrect_or_hallucinated"])),
    None,
)
regreet_call = next(
    (c for c in calls if any("Mid-call re-greeting" in f for f in c["misbehaviors_by_cat"]["4_conversation_flow_voice_ux"])),
    None,
)
dnd_calls = [c for c in calls if "DND / Stop Calling" in c["secondary_tags"]]

print("\n=== NOTABLE MISBEHAVIOR EXAMPLES ===")
for tag, c in [
    ("16x CBO FAIL (GEMINI)", by_sid.get("797d11fe-101c-4048-815d-2838fea14174")),
    ("CIRCLEID->FALSE CHEAPEST", by_sid.get("6516fe52-3f3a-4e11-ab93-b95ac99fe872")),
    ("BOOKED->DISP_400_TECH_ISSUE", by_sid.get("49254894-43e9-48ce-9007-484edc2ceae6")),
    ("VOICEMAIL LONGEST", vm_longest),
    ("LLM TIMEOUT 7s", by_sid.get("649cabc1-f774-4b9a-b65a-d5119dcfd9aa")),
    ("UNVERIFIED SPEED", spd_call),
    ("MID-CALL REGREET", regreet_call),
]:
    if not c:
        continue
    print(
        f"\n[{tag}] trace={c['trace_id']} | sess={c['session_id']} | model={c['live_model_family'][:7]} | "
        f"dur={c['duration_seconds']}s | disp={c['airtel_disp_code']} | flags={c['misbehavior_flags'][:200]}"
    )
    for t in c["transcript_anonymized"][:8]:
        print(f"  {t['role']:4s}: {t['text'][:220]}")

print("\n=== DND CALLS ===")
for c in dnd_calls:
    print(f"\n[DND] trace={c['trace_id']} | sess={c['session_id']} | dur={c['duration_seconds']}s | disp={c['airtel_disp_code']}")
    for t in c["transcript_anonymized"][:8]:
        print(f"  {t['role']:4s}: {t['text'][:220]}")
