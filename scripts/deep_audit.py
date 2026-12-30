"""Deep inspection of edge cases, missed conversions, pricing claims, and real examples."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

data_dir = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_0900-1100")
calls = json.loads((data_dir / "calls_structured.json").read_text(encoding="utf-8"))

print("=== 1. ALL 14 Agreed-Link-Failed/Not-Triggered CALLS ===")
for c in calls:
    if c["outcome"] == "Agreed for Connection – Link Failed / Not Triggered":
        print(
            f"\n--- sess={c['session_id']} | trace={c['trace_id']} | dur={c['duration_seconds']}s | "
            f"model={c['live_model_family']} | disp={c['airtel_disp_code']} | "
            f"cbo={c['cbo_attempts']}/{c['cbo_failures']} | bc={c['book_check_status']}/{c['book_check_action']} ---"
        )
        print("  summary:", c["summary"])
        for t in c["transcript_anonymized"]:
            print(f"    {t['role']:4s}: {t['text'][:240]}")

print("\n=== 2. CALLS WHERE create_booking_order SUCCEEDED BUT disp != DISP_CONV_PAYTRIG ===")
for c in calls:
    if c["booking_link_sent_confirmed"] and c["airtel_disp_code"] != "DISP_CONV_PAYTRIG":
        print(
            f"  sess={c['session_id']} | trace={c['trace_id']} | model={c['live_model_family']} | "
            f"disp={c['airtel_disp_code']} | disp_err={c['disp_errors']} | cbo={c['cbo_records']} | summary={c['summary']}"
        )

print("\n=== 3. PAYMENT AMOUNTS IN ALL 18 SUCCESSFUL BOOKINGS ===")
for c in calls:
    if c["booking_link_sent_confirmed"]:
        rec = [r for r in c["cbo_records"] if r["success"]][0]
        bot_txt = " ".join(t["text"] for t in c["transcript_anonymized"] if t["role"] == "bot")
        has_400 = ("400" in bot_txt or "चार सौ" in bot_txt)
        has_5000 = ("5000" in bot_txt or "पांच हजार" in bot_txt or "पाँच हजार" in bot_txt or "पांच हज़ार" in bot_txt)
        has_1500 = ("1500" in bot_txt or "पंद्रह सौ" in bot_txt)
        has_2500 = ("2500" in bot_txt or "पच्चीस सौ" in bot_txt)
        print(
            f"  sess={c['session_id'][:8]} | trace={c['trace_id'][:12]} | {c['live_model_family'][:7]} | "
            f"api_amt={rec['payment_amount']} | wa={rec['whatsapp_send']} | "
            f"bot_said(400={has_400},1500={has_1500},2500={has_2500},5000={has_5000}) | disp={c['airtel_disp_code']}"
        )

print("\n=== 4. SAMPLE NON-GST UNVERIFIED PRICES (e.g. 607, 520, 489, 286, 522, 961) ===")
weird_nums = ("607", "520", "489", "286", "522", "961", "843")
shown = 0
for c in calls:
    flags = c["misbehaviors_by_cat"]["2_incorrect_or_hallucinated"]
    if any(any(w in f for w in weird_nums) for f in flags):
        print(f"\n  sess={c['session_id']} | trace={c['trace_id']} | flags={flags}")
        for t in c["transcript_anonymized"]:
            if t["role"] == "bot" and any(w in t["text"] for w in weird_nums):
                print(f"    bot: {t['text'][:300]}")
        shown += 1
        if shown >= 10:
            break

print("\n=== 5. SAMPLE VOICEMAIL / IVR / HOLD CHECK ===")
vm_calls = [c for c in calls if c["outcome"] == "Voicemail / Answering Machine / IVR"]
print(f"Voicemail/IVR count: {len(vm_calls)}")
for c in vm_calls[:8]:
    u = [t["text"] for t in c["transcript_anonymized"] if t["role"] == "user"]
    print(f"  sess={c['session_id'][:8]} | disp={c['airtel_disp_code']} | dur={c['duration_seconds']}s | user={u[:3]}")

print("\n=== 6. CHECK HOLD / CALL WAITING IN ALL TRANSCRIPTS ===")
hold_re = re.compile(r"(?:hold|waiting|होल्ड|प्रतीक्षा|दूसरी कॉल|व्यस्त|wait|रुकिए|रुको|एक मिनट|एक सेकंड)", re.IGNORECASE)
hold_hits = []
for c in calls:
    u = " ".join(t["text"] for t in c["transcript_anonymized"] if t["role"] == "user")
    if hold_re.search(u):
        hold_hits.append((c["session_id"][:8], c["outcome"], c["duration_seconds"], u[:150]))
print(f"Hold/wait pattern hits: {len(hold_hits)}")
for h in hold_hits[:15]:
    print(" ", h)

print("\n=== 7. CHECK REAL EXAMPLES OF MAJOR MISBEHAVIORS (timeouts, errors, loops, re-greet, tool fails) ===")
for c in calls:
    if c["llm_timeouts"] or c["stt_errors"] or c["disp_errors"] or c["cbo_failures"]:
        print(
            f"  [TECH] sess={c['session_id']} | trace={c['trace_id']} | model={c['live_model_family']} | "
            f"dur={c['duration_seconds']}s | cbo={c['cbo_attempts']}/{c['cbo_failures']} | "
            f"llm_to={c['llm_timeouts']} | stt_err={c['stt_errors']} | disp_err={c['disp_errors']} | disp={c['airtel_disp_code']}"
        )

print("\n=== 8. CHECK TOP IDEAL SUCCESSFUL CALLS ===")
ideal = [
    c for c in calls
    if c["booking_link_sent_confirmed"] and c["cbo_failures"] == 0 and c["llm_timeouts"] == 0 and c["stt_errors"] == 0
]
ideal.sort(key=lambda x: (len(x["misbehavior_flags"]), x["duration_seconds"] or 999))
for c in ideal[:6]:
    print(
        f"\n  [IDEAL] sess={c['session_id']} | trace={c['trace_id']} | model={c['live_model_family']} | "
        f"dur={c['duration_seconds']}s | p50_llm={c['p50_llm_ms']}ms | disp={c['airtel_disp_code']} | "
        f"flags={c['misbehavior_flags'][:120]}"
    )
    for t in c["transcript_anonymized"][:8]:
        print(f"    {t['role']:4s}: {t['text'][:200]}")
