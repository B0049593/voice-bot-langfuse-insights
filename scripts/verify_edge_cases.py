"""Verify specific edge cases before finalizing exact metrics and report.md."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

data_dir = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_0900-1100")
calls = json.loads((data_dir / "calls_structured.json").read_text(encoding="utf-8"))
obs = [json.loads(line) for line in (data_dir / "raw_observations.jsonl").open(encoding="utf-8")]

print("=== A. SCAN ALL 299 CALLS FOR EXPLICIT USER BOOKING/LINK AGREEMENT (WHERE NO SUCCESSFUL BOOKING) ===")
re_explicit_agree = re.compile(
    r"(?:लिंक भेज|link bhej|send (?:the )?link|भेज दो|भेज दीजिए|बुक कर दो|बुक कर दीजिए|book kar|book it|"
    r"confirm कर|कन्फर्म कर|आगे बढ़ा दो|ऑर्डर कर दो|लगवा दो|पेमेंट लिंक)",
    re.IGNORECASE,
)
re_neg = re.compile(r"(?:मत भेज|cancel|कैंसिल|बंद कर|नहीं चाहिए|नहीं लगवा|अभी नहीं|सोच के|confirm करके बता)", re.IGNORECASE)

for c in calls:
    if c["booking_link_sent_confirmed"]:
        continue
    u_turns = [t["text"] for t in c["transcript_anonymized"] if t["role"] == "user"]
    hits = [u for u in u_turns if re_explicit_agree.search(u) and not re_neg.search(u)]
    if hits or c["cbo_attempts"] > 0 or c["airtel_disp_code"] == "DISP_TECH_ISSUE":
        print(
            f"  sess={c['session_id']} | trace={c['trace_id']} | dur={c['duration_seconds']}s | "
            f"model={c['live_model_family'][:7]} | disp={c['airtel_disp_code']} | cbo={c['cbo_attempts']}/{c['cbo_failures']} | "
            f"hits={hits} | summary={c['summary']}"
        )

print("\n=== B. CHECK ALL 7 DISP_TECH_ISSUE CALLS ===")
for c in calls:
    if c["airtel_disp_code"] == "DISP_TECH_ISSUE":
        print(
            f"  sess={c['session_id']} | trace={c['trace_id']} | model={c['live_model_family'][:7]} | "
            f"cbo={c['cbo_attempts']}/{c['cbo_failures']} | cbo_ok={c['booking_link_sent_confirmed']} | "
            f"tools={c['tool_counts']} | summary={c['summary']}"
        )

print("\n=== C. CHECK WHY get_prospective_plans FAILED ON 23 CALLS ===")
gpp_fail_sessions = []
for c in calls:
    if any("circleId is required" in f for f in c["misbehaviors_by_cat"]["1_tool_call_failures"]):
        gpp_fail_sessions.append(c)
print(f"get_prospective_plans missing circleId calls: {len(gpp_fail_sessions)}")
print("By model:", Counter(c["live_model_family"] for c in gpp_fail_sessions))
# Check if 02fe7619 is one of them!
print("Is 02fe7619 in gpp_fail_sessions?", any(c["session_id"] == "02fe7619-b785-45cd-81d8-d0922d33db68" for c in gpp_fail_sessions))
for c in gpp_fail_sessions[:5]:
    print(f"  sess={c['session_id']} | trace={c['trace_id']} | disp={c['airtel_disp_code']} | dur={c['duration_seconds']}s")

print("\n=== D. CHECK HOLD / CALL WAITING ACROSS ALL 299 CALLS ===")
re_hold_broad = re.compile(
    r"(?:hold|waiting|होल्ड|प्रतीक्षा|दूसरी कॉल|व्यस्त है|रुकिए|रुको|रुक जा|एक मिनट|wait a|call waiting|line पर)",
    re.IGNORECASE,
)
for c in calls:
    u_turns = [t["text"] for t in c["transcript_anonymized"] if t["role"] == "user"]
    hits = [u for u in u_turns if re_hold_broad.search(u)]
    if hits:
        print(f"  sess={c['session_id'][:8]} | dur={c['duration_seconds']}s | disp={c['airtel_disp_code']} | hits={hits[:3]}")

print("\n=== E. CHECK WHY submit_disposition_code WAS CALLED 535 TIMES FOR 299 CALLS ===")
print("disp_submit_count dist:", Counter(c["disp_submit_count"] for c in calls))
# Check 1 call with disp_submit_count >= 2
multi_disp_sid = next((c["session_id"] for c in calls if c["disp_submit_count"] >= 2), None)
if multi_disp_sid:
    sdcs = [o for o in obs if o.get("sessionId") == multi_disp_sid and o.get("name") == "submit_disposition_code"]
    print(f"Sample multi-submit session {multi_disp_sid} ({len(sdcs)} calls):")
    for o in sdcs[:4]:
        print(" ", o.get("startTime"), "trace=", o.get("traceId"), "parent=", o.get("parentObservationId"), "out=", str(o.get("output"))[:160])

print("\n=== F. CHECK BOT FALSELY SAYING '799 IS CHEAPEST / 599 NOT AVAILABLE' OR SIMILAR ===")
for c in calls:
    b_turns = [t["text"] for t in c["transcript_anonymized"] if t["role"] == "bot"]
    for bt in b_turns:
        if any(p in bt for p in ("सबसे कम प्राइस वाला", "उपलब्ध नहीं है", "कोई और प्लान नहीं")):
            print(f"  sess={c['session_id']} | gpp_fail={any('circleId' in f for f in c['misbehaviors_by_cat']['1_tool_call_failures'])} | bot={bt[:220]}")
            break

print("\n=== G. CHECK BOT SAYING LINK SENT IN ALL 299 CALLS (LIVE VOICE TURNS ONLY) ===")
re_link_claim = re.compile(
    r"(?:लिंक भेज दिया|लिंक भेज दी|लिंक सेंड|पेमेंट लिंक भेज|बुकिंग लिंक भेज|लिंक आ गया|लिंक मिल जाएगा|link has been sent|sent the .*link|ऑर्डर बुक हो गया)",
    re.IGNORECASE,
)
for c in calls:
    b_turns = [t["text"] for t in c["transcript_anonymized"] if t["role"] == "bot"]
    hits = [bt for bt in b_turns if re_link_claim.search(bt)]
    if hits and not c["booking_link_sent_confirmed"]:
        print(f"  [CLAIM WITHOUT SUCCESS] sess={c['session_id']} | cbo={c['cbo_attempts']}/{c['cbo_failures']} | bot={hits[0][:220]}")
print("Total bot link-sent claims across ALL calls:", sum(1 for c in calls if any(re_link_claim.search(t['text']) for t in c['transcript_anonymized'] if t['role']=='bot')))
print("Among those, booking_link_sent_confirmed:", sum(1 for c in calls if c['booking_link_sent_confirmed'] and any(re_link_claim.search(t['text']) for t in c['transcript_anonymized'] if t['role']=='bot')))
