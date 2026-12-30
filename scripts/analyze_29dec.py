"""High-precision Voice AI Analytics audit for 29-Dec-2026 09:00–11:00 IST calls.

Reads raw_observations.jsonl and raw_scores.jsonl extracted from Langfuse v4
(Airtel -> Wifi Sales Prod), deduplicates by sessionId, filters strictly to
09:00:00–11:00:00 IST, separates exact programmatic telemetry from transcript-
classified labels, and outputs:
  1. reports/2026-12-29_0900-1100/calls_analyzed.csv
  2. data/2026-12-29_0900-1100/analysis_summary.json
  3. data/2026-12-29_0900-1100/calls_structured.json
"""

from __future__ import annotations

import argparse
import ast
import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
WIN_START_UTC = datetime(2026, 12, 29, 3, 30, 0, tzinfo=timezone.utc)
WIN_END_UTC = datetime(2026, 12, 29, 5, 30, 0, tzinfo=timezone.utc)

CONTROL_TOKENS = {
    "[call_started]",
    "[silence]",
    "greetings",
    "/greetings",
    "\\greetings",
    "disposition",
    "/disposition",
    "\\disposition",
}

LIVE_VOICE_SPAN_NAMES = {
    "voice-call",
    "voice-turn",
    "stt",
    "stt (residual)",
    "stt.low_confidence",
    "tts",
    "tts (filler)",
    "tts (reask)",
    "llm",
    "wifi_sales_agent_v4",
    "customer_facing_agent",
    "end_call",
    "call-summary",
    "interrupted",
}

# Transcript detection patterns (Hindi Devanagari + Hinglish + English)
RE_VOICEMAIL_IVR = re.compile(
    r"(?:voicemail|voice mail|leave a message|after the tone|beep|switched off|not reachable|"
    r"कॉल फॉरवर्ड|व्यस्त है|स्विच ऑफ|उपलब्ध नहीं|पहुंच से बाहर|मैसेज छोड़|बीप के बाद|नंबर व्यस्त|"
    r"press \d|दबाएं|number you have dialed|आपने जिस नंबर पर कॉल किया|call has been forwarded|"
    r"forwarded to an automated|automated voice|dialed is currently|currently busy|"
    r"जिस व्यक्ति को आप कॉल कर रहे हैं|अभी व्यस्त है|कृपया कुछ समय बाद प्रयास करें|"
    r"record your name and reason for calling|please reply after the tone|"
    r"can't get to the phone right now|leave an additional message|when you have finished recording)",
    re.IGNORECASE,
)

RE_HOLD_WAITING = re.compile(
    r"(?:call is on hold|placed on hold|you are on hold|call waiting|आपकी कॉल होल्ड|होल्ड पर रखा|"
    r"लाइन पर बने रहें|दूसरे कॉल पर व्यस्त|busy on another call)",
    re.IGNORECASE,
)

RE_DND = re.compile(
    r"(?:do not call|don't call|stop calling|remove my number|dnd|dnc|mat call|call mat|"
    r"कॉल मत|फोन मत|फ़ोन मत|दोबारा कॉल मत|दोबारा फोन मत|नंबर हटा|लिस्ट से हटा|परेशान मत|"
    r"spam|harass|trai|बार बार कॉल|bar bar call|block kar)",
    re.IGNORECASE,
)

RE_BUSY = re.compile(
    r"(?:busy|driving|meeting|at work|office mein|baad mein|call later|call me back|call back|"
    r"व्यस्त|बिज़ी|बिजी|ड्राइव|गाड़ी चला|मीटिंग|ऑफिस में|बाद में|शाम को|सुबह|कल कॉल|कल फोन|"
    r"अभी टाइम नहीं|अभी समय नहीं|अभी बात नहीं|फ्री होकर|थोड़ी देर बाद|आधे घंटे बाद|घंटे बाद|"
    r"confirm करके बता|सोच के बता|अभी नहीं, call करेंगे|बाद में बात)",
    re.IGNORECASE,
)

RE_DECLINED_TO_TALK = re.compile(
    r"(?:not interested|no thanks|no thank you|don't want|do not want|don't need|no need|"
    r"बात नहीं करनी|नहीं चाहिए|नहीं लेना|नहीं लगवाना|इंटरेस्टेड नहीं|इंटरेस्ट नहीं|ज़रूरत नहीं|"
    r"जरूरत नहीं|गलत नंबर|wrong number|मत करो|रहने दो|छोड़ो|कोई ज़रूरत नहीं|already have|"
    r"पहले से लगा|पहले से है|ऑलरेडी|जियो है|jio|bsnl|excitel|hathway|cancel कर|बंद कर|गलती से देख|"
    r"हमारे पास है airtel|booking already done|नहीं, नहीं, अभी नहीं|तुमसे नहीं समझना)",
    re.IGNORECASE,
)

RE_EXPLICIT_AGREE_USER = re.compile(
    r"(?:लिंक भेज|link bhej|send (?:the )?link|भेज दो|भेज दीजिए|बुक कर दो|बुक कर दीजिए|book kar|book it|"
    r"confirm कर|कन्फर्म कर|आगे बढ़ा दो|ऑर्डर कर दो|लगवा दो|पेमेंट लिंक भेज|yes send|ok send)",
    re.IGNORECASE,
)

RE_EXPLICIT_AGREE_NEG = re.compile(
    r"(?:मत भेज|cancel|कैंसिल|बंद कर|नहीं चाहिए|नहीं लगवा|अभी नहीं|सोच के|confirm करके बता)",
    re.IGNORECASE,
)

RE_BOT_CLAIMED_LINK_SENT = re.compile(
    r"(?:लिंक भेज दिया|लिंक भेज दी|लिंक सेंड कर दिया|पेमेंट लिंक भेज दिया|बुकिंग लिंक भेज दिया|"
    r"पेमेंट का लिंक आपके रजिस्टर्ड मोबाइल नंबर पर|लिंक आपके रजिस्टर्ड मोबाइल नंबर पर.*आ रहा है|"
    r"लिंक आपको भेज दिया|लिंक आ गया होगा|link has been sent|sent the (?:payment |booking )?link|"
    r"ऑर्डर बुक हो गया|बुकिंग कन्फर्म हो गई)",
    re.IGNORECASE,
)

RE_BOT_CLAIMED_WHATSAPP = re.compile(r"(?:व्हाट्सऐप|whatsapp)", re.IGNORECASE)

RE_BOT_GREETING = re.compile(
    r"(?:मैं एयरटेल से बात कर रही|airtel से बात कर रही|calling from airtel|airtel wifi की तरफ से)",
    re.IGNORECASE,
)

RE_USER_QUESTION = re.compile(
    r"(?:\?|कितना|कितने|क्या स्पीड|स्पीड कितनी|प्राइस|रेट|चार्ज|इंस्टॉलेशन|installation|price|"
    r"cost|speed|mbps|plan|प्लान|ऑफर|offer|कब लगेगा|कितने दिन|महीने का|monthly|validity|"
    r"ott|tv channel|रिफंड|refund|कैंसिल|cancel|राउटर|router|deposit|सिक्योरिटी)",
    re.IGNORECASE,
)

RE_PHONE = re.compile(r"\b(?:\+91[-\s]?)?[6-9]\d{9}\b")


def parse_ts(val: str | None) -> datetime | None:
    if not val:
        return None
    s = val.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def safe_parse_obj(val: Any) -> Any:
    if isinstance(val, (dict, list)):
        return val
    if not isinstance(val, str):
        return val
    s = val.strip()
    if not s:
        return s
    try:
        return json.loads(s)
    except Exception:
        pass
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
        try:
            return ast.literal_eval(s)
        except Exception:
            pass
    return val


def anonymize_text(text: str) -> str:
    return RE_PHONE.sub("[REDACTED_PHONE]", text)


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    arr = sorted(values)
    if len(arr) == 1:
        return round(arr[0], 1)
    k = (len(arr) - 1) * (p / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(arr) - 1)
    return round(arr[lo] + (arr[hi] - arr[lo]) * (k - lo), 1)


def duration_bucket(dur: float | None) -> str:
    if dur is None or dur <= 0:
        return "Missing / 0s"
    if dur < 10:
        return "< 10 secs"
    if dur < 15:
        return "10–15 secs"
    if dur < 30:
        return "15–30 secs"
    if dur < 60:
        return "30–60 secs"
    if dur < 120:
        return "60–120 secs"
    return "> 120 secs"


def _extract_bot_spoken_text(raw_content: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(raw_content, list):
        parts = []
        for item in raw_content:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            elif isinstance(item, str):
                parts.append(item)
        raw_content = " ".join(parts)
    if not isinstance(raw_content, str):
        return "", {}
    s = raw_content.strip()
    if not s:
        return "", {}
    parsed = safe_parse_obj(s)
    if isinstance(parsed, dict) and "message" in parsed:
        return str(parsed.get("message") or "").strip(), parsed
    return s, {}


def _is_post_call_disposition_text(text: str) -> bool:
    t = text.strip()
    lower = t.lower()
    if lower in {"no output.", "no output", "[no output, as per instructions.]", "[no output]"}:
        return True
    prefixes = (
        "disposition successfully submitted",
        "disposition submitted:",
        "classification complete",
        "submit_disposition_code(",
        "create_booking_order(",
    )
    return lower.startswith(prefixes)


def extract_transcript(s_obs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build clean ordered live-call transcript (user vs bot), stripping control & disposition tokens."""
    best_messages: list[dict[str, Any]] = []
    for o in s_obs:
        name = o.get("name") or ""
        if name in {"agent-bridge-session", "disposition_agent", "wifi_disposition_agent_v4", "wifi_sales_agent_v4"}:
            for field in ("output", "input"):
                parsed = safe_parse_obj(o.get(field))
                msgs = None
                if isinstance(parsed, dict) and isinstance(parsed.get("messages"), list):
                    msgs = parsed["messages"]
                elif isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                    msgs = parsed
                if msgs and len(msgs) > len(best_messages):
                    best_messages = msgs

    turns: list[dict[str, Any]] = []

    def add_turn(role: str, text: str, meta: dict[str, Any] | None = None) -> None:
        cleaned = " ".join(text.split()).strip()
        if not cleaned:
            return
        if role == "user":
            # Strip prefix "[said while you were speaking] " while preserving utterance
            cleaned_no_tag = re.sub(r"^\[said while you were speaking\]\s*", "", cleaned, flags=re.IGNORECASE).strip()
            if cleaned_no_tag.lower() in CONTROL_TOKENS or not cleaned_no_tag:
                return
            cleaned = cleaned_no_tag
        if role == "bot":
            if _is_post_call_disposition_text(cleaned):
                return
            if cleaned.startswith("<role>") or cleaned.startswith("You are ONLY a post-call disposition"):
                return
        if turns and turns[-1]["role"] == role and turns[-1]["text"].lower() == cleaned.lower():
            return
        entry: dict[str, Any] = {"role": role, "text": cleaned}
        if meta:
            entry["meta"] = meta
        turns.append(entry)

    if best_messages:
        for m in best_messages:
            if not isinstance(m, dict):
                continue
            mtype = str(m.get("type") or m.get("role") or "").lower()
            if mtype in {"human", "user"}:
                content = m.get("content")
                if isinstance(content, str):
                    # Stop reading once post-call "disposition" control token is reached
                    if content.strip().lower() in {"disposition", "/disposition", "\\disposition"}:
                        break
                    add_turn("user", content)
            elif mtype in {"ai", "assistant"}:
                text, meta = _extract_bot_spoken_text(m.get("content"))
                if text:
                    add_turn("bot", text, meta)

    if not turns:
        for o in sorted(s_obs, key=lambda x: x.get("startTime") or ""):
            name = str(o.get("name") or "")
            if name.startswith("voice-turn"):
                inp = safe_parse_obj(o.get("input"))
                out = safe_parse_obj(o.get("output"))
                if isinstance(inp, dict) and inp.get("user"):
                    add_turn("user", str(inp["user"]))
                if isinstance(out, dict) and out.get("agent"):
                    add_turn("bot", str(out["agent"]))
            elif name == "stt" and o.get("output") and isinstance(o.get("output"), str):
                add_turn("user", o["output"])
            elif name == "llm" and o.get("output"):
                out = safe_parse_obj(o.get("output"))
                if isinstance(out, dict):
                    txt, meta = _extract_bot_spoken_text(out.get("content"))
                    if txt:
                        add_turn("bot", txt, meta)

    return turns


def check_verified_factual_issues(
    bot_turns: list[str],
    plans_catalog: list[dict[str, Any]],
    gpp_failed_missing_circle: bool,
    cbo_records: list[dict[str, Any]],
    bot_claimed_link_sent: bool,
) -> list[str]:
    """Check for TRUE factual/hallucinated claims (accounting for valid 18% GST, ₹100 discount, & ₹1500 advance math)."""
    issues: list[str] = []
    full_bot = " ".join(bot_turns)

    # 1. False "cheapest plan / 599 unavailable" caused by empty plan catalogue when circleId failed
    if gpp_failed_missing_circle and re.search(
        r"(?:799 वाला प्लान (?:हमारा |हमारे पास )?सबसे कम प्राइस|599 वाला प्लान अभी उपलब्ध नहीं|इससे सस्ता कोई प्लान नहीं)",
        full_bot,
    ):
        issues.append("Falsely claimed ₹799 is cheapest / ₹599 unavailable (due to failed get_prospective_plans)")

    # 2. Bot verbally claimed link sent without successful create_booking_order
    booking_success = any(c["success"] for c in cbo_records)
    if bot_claimed_link_sent and not booking_success:
        issues.append("Hallucinated booking link sent (claimed link sent without tool success)")

    # 3. Bot promised WhatsApp link when create_booking_order returned whatsappSend=false
    if booking_success and RE_BOT_CLAIMED_WHATSAPP.search(full_bot):
        if any(c["success"] and c.get("whatsapp_send") is False for c in cbo_records):
            issues.append("Promised WhatsApp payment link despite API returning whatsappSend=false")

    # 4. Unverified speeds (Mbps) not present in returned plan catalogue
    valid_speeds: set[int] = set()
    valid_prices_and_derived: set[int] = {50, 100, 121, 350, 400, 499, 599, 699, 799, 899, 999, 1000, 1199, 1450, 1500, 1599, 2500, 3999, 5000}
    for plan in plans_catalog:
        p = plan.get("price")
        if isinstance(p, (int, float)):
            base_p = int(round(p))
            gst_p = int(round(base_p * 1.18))
            disc_p = gst_p - 100
            valid_prices_and_derived.update({base_p, gst_p, disc_p})
            # Also allow exact ₹1,500 advance adjustment remainders (months 1-3)
            for k in (1, 2, 3):
                rem = k * disc_p - 1500
                if 0 < rem < 2000:
                    valid_prices_and_derived.add(rem)
                rem2 = (gst_p + (k - 1) * disc_p) - 1500
                if 0 < rem2 < 2000:
                    valid_prices_and_derived.add(rem2)
        for b in plan.get("planBenefits") or []:
            if isinstance(b, dict) and str(b.get("type") or "").lower() == "speed":
                m = re.search(r"(\d+)\s*mbps", str(b.get("description") or ""), re.IGNORECASE)
                if m:
                    valid_speeds.add(int(m.group(1)))

    if valid_speeds and not gpp_failed_missing_circle:
        for m in re.finditer(r"(\d{2,4})\s*(?:mbps|एमबीपीएस)", full_bot, re.IGNORECASE):
            spd = int(m.group(1))
            if spd not in valid_speeds:
                issues.append(f"Unverified speed claim {spd} Mbps (catalogue speeds: {sorted(valid_speeds)})")

    return list(dict.fromkeys(issues))


def detect_misbehaviors(
    turns: list[dict[str, Any]],
    cbo_records: list[dict[str, Any]],
    book_check_info: dict[str, Any],
    gpp_failed_missing_circle: bool,
    sdc_errors: int,
    sdc_succeeded: bool,
    other_tool_errors: list[str],
    plans_catalog: list[dict[str, Any]],
    stt_low_conf_count: int,
    stt_errors: int,
    tts_bargeins: int,
    tts_reasks: int,
    llm_timeouts: int,
    disp_errors: int,
    llm_latencies_ms: list[float],
    v2v_latencies_ms: list[float],
    max_tts_audio_ms: float,
    booking_success: bool,
    bot_claimed_link_sent: bool,
    call_duration_s: float | None,
    end_reason: str,
) -> dict[str, list[str]]:
    flags: dict[str, list[str]] = {
        "1_tool_call_failures": [],
        "2_incorrect_or_hallucinated": [],
        "3_poor_query_or_objection_handling": [],
        "4_conversation_flow_voice_ux": [],
        "5_stt_tts_model_issues": [],
    }

    bot_turns = [t["text"] for t in turns if t["role"] == "bot"]
    user_turns = [t["text"] for t in turns if t["role"] == "user"]

    # --- 1. Tool Call Failures ---
    failed_cbos = [c for c in cbo_records if not c["success"]]
    if failed_cbos:
        flags["1_tool_call_failures"].append(
            f"create_booking_order failed ({len(failed_cbos)}/{len(cbo_records)} attempts)"
        )
    if len(cbo_records) > 1:
        flags["1_tool_call_failures"].append(f"Duplicate/retried create_booking_order ({len(cbo_records)} calls)")
    if gpp_failed_missing_circle:
        flags["1_tool_call_failures"].append("get_prospective_plans failed (missing circleId)")
    if sdc_errors > 0:
        suffix = "never succeeded" if not sdc_succeeded else "succeeded on retry"
        flags["1_tool_call_failures"].append(f"submit_disposition_code 400 Bad Request ({sdc_errors}x, {suffix})")
    if bot_claimed_link_sent and not booking_success:
        flags["1_tool_call_failures"].append("Bot verbally claimed link sent without tool success")
    for te in other_tool_errors:
        flags["1_tool_call_failures"].append(te)

    # --- 2. Incorrect / Hallucinated Responses ---
    factual_issues = check_verified_factual_issues(
        bot_turns=bot_turns,
        plans_catalog=plans_catalog,
        gpp_failed_missing_circle=gpp_failed_missing_circle,
        cbo_records=cbo_records,
        bot_claimed_link_sent=bot_claimed_link_sent,
    )
    flags["2_incorrect_or_hallucinated"].extend(factual_issues)

    # --- 3. Poor Query / Objection Handling ---
    norm_bots = [re.sub(r"[^\w\s]", "", bt.lower()).strip() for bt in bot_turns if len(bt) > 25]
    if len(norm_bots) != len(set(norm_bots)):
        flags["3_poor_query_or_objection_handling"].append("Repeated identical bot response (looping)")

    for idx, t in enumerate(turns[:-1]):
        if t["role"] == "user" and (RE_DND.search(t["text"]) or RE_DECLINED_TO_TALK.search(t["text"])):
            subsequent_bot = [x["text"] for x in turns[idx + 1 :] if x["role"] == "bot"]
            pitching_after_no = [
                bt for bt in subsequent_bot
                if len(bt.split()) > 22
                and any(k in bt.lower() for k in ("प्लान", "mbps", "599", "699", "400", "लिंक", "ऑफर", "फ्री", "डिस्काउंट"))
            ]
            if pitching_after_no:
                flags["3_poor_query_or_objection_handling"].append("Continued pitching after customer declined / DND")
                break

    for idx, t in enumerate(turns[:-1]):
        if t["role"] == "user" and RE_USER_QUESTION.search(t["text"]):
            next_bot = next((x["text"] for x in turns[idx + 1 :] if x["role"] == "bot"), "")
            if next_bot and any(
                phrase in next_bot for phrase in ("आवाज़ साफ़ नहीं आई", "दोबारा बोलेंगे", "क्या आप अभी भी लाइन पर हैं")
            ):
                flags["3_poor_query_or_objection_handling"].append("Failed to answer user query (responded with re-ask/silence prompt)")
                break

    # --- 4. Conversation Flow / Voice UX Issues ---
    greeting_turns = [bt for bt in bot_turns if RE_BOT_GREETING.search(bt)]
    if len(greeting_turns) > 1:
        flags["4_conversation_flow_voice_ux"].append(f"Mid-call re-greeting ({len(greeting_turns)} greetings in 1 call)")
    long_turns = [bt for bt in bot_turns if len(bt.split()) >= 55]
    if long_turns or max_tts_audio_ms >= 20000:
        max_w = max((len(bt.split()) for bt in bot_turns), default=0)
        flags["4_conversation_flow_voice_ux"].append(
            f"Unnaturally long bot turn (max {max_w} words / {max_tts_audio_ms/1000:.1f}s TTS audio)"
            if max_tts_audio_ms >= 20000
            else f"Unnaturally long bot turn (max {max_w} words)"
        )
    if tts_bargeins >= 2:
        flags["4_conversation_flow_voice_ux"].append(f"Frequent caller barge-ins / cut-offs ({tts_bargeins} interruptions)")
    if tts_reasks >= 2:
        flags["4_conversation_flow_voice_ux"].append(f"Repeated 'could not hear' re-asks ({tts_reasks}x tts reask)")
    if (
        end_reason == "end_call"
        and len(user_turns) >= 1
        and (call_duration_s or 0) < 20
        and not any(RE_DECLINED_TO_TALK.search(u) or RE_DND.search(u) or RE_VOICEMAIL_IVR.search(u) for u in user_turns)
    ):
        flags["4_conversation_flow_voice_ux"].append("Abrupt bot-initiated termination early in call")

    # --- 5. STT / TTS / Model Issues ---
    if stt_low_conf_count > 0:
        flags["5_stt_tts_model_issues"].append(f"STT low-confidence / ignored speech ({stt_low_conf_count}x Scribe v3)")
    if stt_errors > 0:
        flags["5_stt_tts_model_issues"].append(f"ElevenLabs STT WebSocket/API error ({stt_errors}x)")
    if llm_timeouts > 0:
        flags["5_stt_tts_model_issues"].append(f"LLM first-token timeout >7s ({llm_timeouts}x)")
    if disp_errors > 0:
        flags["5_stt_tts_model_issues"].append(f"Disposition agent recursion/execution error ({disp_errors}x)")
    slow_llm = [x for x in llm_latencies_ms if x >= 3000]
    if slow_llm:
        flags["5_stt_tts_model_issues"].append(f"High LLM turn latency >=3s ({len(slow_llm)} turns, max {max(slow_llm):.0f}ms)")
    slow_v2v = [x for x in v2v_latencies_ms if x >= 3500]
    if slow_v2v:
        flags["5_stt_tts_model_issues"].append(f"High voice-to-voice delay >=3.5s ({len(slow_v2v)} turns, max {max(slow_v2v):.0f}ms)")

    return flags


def classify_outcome(
    turns: list[dict[str, Any]],
    booking_success: bool,
    booking_triggered: bool,
    bot_claimed_link_sent: bool,
    book_check_info: dict[str, Any],
    disp_code: str,
    call_duration_s: float | None,
) -> tuple[str, bool, list[str]]:
    """Mutually exclusive primary outcome + agreed flag + secondary tags."""
    user_turns = [t["text"] for t in turns if t["role"] == "user"]
    user_text = " ".join(user_turns)
    secondary: list[str] = []

    if RE_DND.search(user_text) or disp_code == "DISP_DND":
        secondary.append("DND / Stop Calling")
    if RE_BUSY.search(user_text) or disp_code == "DISP_WARM_CB":
        secondary.append("Busy / Callback Requested")
    if RE_DECLINED_TO_TALK.search(user_text) or disp_code in {
        "DISP_COLD_EXPLR",
        "DISP_COLD_COMPETITOR",
        "DISP_COLD_EXISTING",
        "DISP_COLD_WRONGNUM",
        "DISP_COLD_ABUSIVE",
        "DISP_COLD_COMPLAINT",
    }:
        secondary.append("Declined / Not Interested")
    if RE_VOICEMAIL_IVR.search(user_text) or disp_code == "DISP_NC_VM":
        secondary.append("Voicemail / IVR")
    if RE_HOLD_WAITING.search(user_text):
        secondary.append("On Hold / Call Waiting")

    bc_action = str(book_check_info.get("booking_action") or "")

    # 1. Agreed – Booking Link Sent (programmatically confirmed)
    if booking_success:
        return "Agreed for Connection – Booking Link Sent", True, secondary

    # 2. Agreed – Link Failed / Not Triggered (strictly verified agreement!)
    explicit_user_agreement = any(
        RE_EXPLICIT_AGREE_USER.search(u) and not RE_EXPLICIT_AGREE_NEG.search(u)
        for u in user_turns
    )
    if (
        booking_triggered
        or bot_claimed_link_sent
        or bc_action in {"CALL_CREATE_BOOKING", "NONE_UNVERIFIED_CONSENT", "NONE_NON_RETRYABLE", "NONE_MISSING_PARAMS", "NONE_RESULT_UNKNOWN"}
        or disp_code == "DISP_CONV_PAYTRIG"
        or explicit_user_agreement
    ):
        return "Agreed for Connection – Link Failed / Not Triggered", True, secondary

    # 3. Voicemail / Answering Machine / IVR (exclude call-screeners where a real human subsequently engaged)
    is_call_screener_only = bool(re.search(r"record your name and reason for calling", user_text, re.IGNORECASE))
    screener_failed = bool(re.search(r"(?:not available|after the tone|leave an additional message)", user_text, re.IGNORECASE))
    human_answered_after_screener = is_call_screener_only and not screener_failed and len(user_turns) >= 3
    if (disp_code in {"DISP_NC_VM", "DISP_NC_SWOFF"} or RE_VOICEMAIL_IVR.search(user_text)) and not human_answered_after_screener:
        return "Voicemail / Answering Machine / IVR", False, secondary

    # 4. Placed on Hold / Call Waiting
    if RE_HOLD_WAITING.search(user_text) and len(user_turns) <= 2 and not RE_DECLINED_TO_TALK.search(user_text):
        return "Placed on Hold / Call Waiting", False, secondary

    # 5. No Speech / Silent / Unreachable
    if len(user_turns) == 0:
        return "No Speech / Silent / Unreachable", False, secondary
    if disp_code in {"DISP_COLD_SHORT_PRE", "DISP_COLD_SHORT_POST", "DISP_NC_RNG", "DISP_NC_NETDROP", "DISP_NC_TECHDROP", "DISP_NC_REJECTED"}:
        if all(len(u.split()) <= 2 for u in user_turns) and not (
            RE_DECLINED_TO_TALK.search(user_text) or RE_DND.search(user_text) or RE_BUSY.search(user_text)
        ):
            if (call_duration_s or 0) < 20:
                return "No Speech / Silent / Unreachable", False, secondary
            return "Drop-off / Hung Up Mid-Conversation", False, secondary

    # 6. Explicit DND
    if disp_code == "DISP_DND" or RE_DND.search(user_text):
        return "Customer Declined to Talk / Not Interested / DND", False, secondary

    # 7. Callback Requested / Follow-up Needed
    if disp_code in {"DISP_WARM_CB", "DISP_HOT_AGENT", "DISP_WARM_TEMP"} or (
        RE_BUSY.search(user_text) and not RE_DECLINED_TO_TALK.search(user_text)
    ):
        return "Callback Requested / Follow-up Needed", False, secondary

    # 8. Customer Declined to Talk / Not Interested
    if disp_code in {
        "DISP_COLD_EXPLR",
        "DISP_COLD_COMPETITOR",
        "DISP_COLD_EXISTING",
        "DISP_COLD_WRONGNUM",
        "DISP_COLD_ABUSIVE",
        "DISP_COLD_COMPLAINT",
        "DISP_WARM_PRICE",
        "DISP_WARM_XPROD",
        "WIFI_ADDRESS_RTN_CHANGE_UNSUPPORTED",
    } or RE_DECLINED_TO_TALK.search(user_text):
        return "Customer Declined to Talk / Not Interested / DND", False, secondary

    # 9. Drop-off / Hung Up Mid-Conversation
    if len(user_turns) >= 1:
        return "Drop-off / Hung Up Mid-Conversation", False, secondary

    return "Other / Unclear", False, secondary


def main() -> int:
    global WIN_START_UTC, WIN_END_UTC
    parser = argparse.ArgumentParser(description="Analyze extracted Langfuse v4 call logs for an IST window.")
    parser.add_argument("--data-dir", default="/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_0900-1100")
    parser.add_argument("--out-dir", default="/Users/B0049593/voice-bot-langfuse-insights/reports/2026-12-29_0900-1100")
    parser.add_argument("--date", default="2026-12-29")
    parser.add_argument("--start-hour-ist", type=int, default=9)
    parser.add_argument("--end-hour-ist", type=int, default=11)
    args = parser.parse_args()

    day_ist = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=IST)
    win_start_ist = day_ist.replace(hour=args.start_hour_ist, minute=0, second=0)
    win_end_ist = day_ist.replace(hour=args.end_hour_ist, minute=0, second=0)
    WIN_START_UTC = win_start_ist.astimezone(timezone.utc)
    WIN_END_UTC = win_end_ist.astimezone(timezone.utc)

    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    obs = [json.loads(line) for line in (data_dir / "raw_observations.jsonl").open(encoding="utf-8")]
    scores = [json.loads(line) for line in (data_dir / "raw_scores.jsonl").open(encoding="utf-8")]

    trace_to_sess: dict[str, str] = {}
    for o in obs:
        if o.get("traceId") and o.get("sessionId"):
            trace_to_sess[o["traceId"]] = o["sessionId"]

    by_sess: dict[str, list[dict[str, Any]]] = defaultdict(list)
    orphan_obs = 0
    for o in obs:
        sid = o.get("sessionId") or trace_to_sess.get(o.get("traceId") or "", "")
        if sid:
            by_sess[sid].append(o)
        else:
            orphan_obs += 1

    calls_out: list[dict[str, Any]] = []
    excluded_outside_window = 0

    for sid, s_obs in by_sess.items():
        s_obs.sort(key=lambda x: x.get("startTime") or "")

        live_times = [
            parse_ts(o.get("startTime"))
            for o in s_obs
            if (o.get("name") or "").split(" #")[0] in LIVE_VOICE_SPAN_NAMES or (o.get("name") or "").startswith("voice-turn")
        ]
        live_times = [t for t in live_times if t is not None]
        all_times = [parse_ts(o.get("startTime")) for o in s_obs]
        all_times = [t for t in all_times if t is not None]
        call_start_utc = min(live_times) if live_times else (min(all_times) if all_times else None)

        if call_start_utc is None or not (WIN_START_UTC <= call_start_utc < WIN_END_UTC):
            excluded_outside_window += 1
            continue

        primary_trace = next(
            (o.get("traceId") for o in s_obs if o.get("name") in {"call-summary", "voice-call", "voice-turn #1", "voice-turn"}),
            s_obs[0].get("traceId") or "",
        )
        call_id_meta = next(
            ((o.get("metadata") or {}).get("call_id") for o in s_obs if isinstance(o.get("metadata"), dict) and (o.get("metadata") or {}).get("call_id")),
            "",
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
        models_seen = sorted({str(o.get("model")) for o in s_obs if o.get("model")})

        cs_out: dict[str, Any] = {}
        for o in s_obs:
            if o.get("name") == "call-summary":
                parsed = safe_parse_obj(o.get("output"))
                if isinstance(parsed, dict):
                    cs_out = parsed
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
            live_end_times = [
                parse_ts(o.get("endTime") or o.get("startTime"))
                for o in s_obs
                if (o.get("name") or "").split(" #")[0] in LIVE_VOICE_SPAN_NAMES or (o.get("name") or "").startswith("voice-turn")
            ]
            live_end_times = [t for t in live_end_times if t is not None]
            if live_times and live_end_times:
                span_dur = (max(live_end_times) - min(live_times)).total_seconds()
                if span_dur > 0:
                    call_duration_s = round(span_dur, 2)
                    duration_source = "live_spans_elapsed"

        end_reason = str(cs_out.get("end_reason") or "")
        term_reason = str((cs_out.get("fields") or {}).get("call_termination_reason") or "")

        llm_latencies_ms: list[float] = []
        llm_ttft_ms: list[float] = []
        stt_span_latencies_ms: list[float] = []
        stt_cs_ms: list[float] = []
        tts_latencies_ms: list[float] = []
        tts_ttft_ms: list[float] = []
        v2v_latencies_ms: list[float] = []
        max_tts_audio_ms = 0.0

        stt_low_conf_count = 0
        stt_errors = 0
        tts_bargeins = 0
        tts_reasks = 0
        tts_fillers = 0
        llm_timeouts = 0
        disp_errors = 0
        interrupted_events = 0
        total_cost_usd = 0.0

        by_id = {o["id"]: o for o in s_obs}

        def is_under_disposition(o: dict[str, Any]) -> bool:
            cur = o
            for _ in range(8):
                pid = cur.get("parentObservationId")
                if not pid or pid not in by_id:
                    return False
                cur = by_id[pid]
                if cur.get("name") in {"disposition_agent", "wifi_disposition_agent_v4"}:
                    return True
            return False

        for o in s_obs:
            name = str(o.get("name") or "")
            otype = str(o.get("type") or "")
            lat = o.get("latency")
            ttft = o.get("timeToFirstToken")
            status_msg = str(o.get("statusMessage") or "")
            if isinstance(o.get("totalCost"), (int, float)):
                total_cost_usd += float(o["totalCost"])

            if name == "interrupted" and otype == "EVENT":
                interrupted_events += 1
            if "interrupted (caller barge-in)" in status_msg.lower():
                tts_bargeins += 1
            if "LlmFirstTokenTimeout" in status_msg:
                llm_timeouts += 1
            if "STTError" in status_msg:
                stt_errors += 1
            if "Node disposition_agent failed" in status_msg:
                disp_errors += 1

            if name == "stt.low_confidence":
                stt_low_conf_count += 1
            elif name == "stt" and otype == "GENERATION":
                if isinstance(lat, (int, float)) and lat > 0:
                    stt_span_latencies_ms.append(round(lat * 1000.0, 1))
            elif name == "tts (reask)":
                tts_reasks += 1
            elif name == "tts (filler)":
                tts_fillers += 1
            elif name == "tts" and otype == "GENERATION":
                if isinstance(lat, (int, float)) and lat > 0:
                    tts_latencies_ms.append(round(lat * 1000.0, 1))
                if isinstance(ttft, (int, float)) and ttft > 0:
                    tts_ttft_ms.append(round(ttft * 1000.0, 1))
                out_p = safe_parse_obj(o.get("output"))
                if isinstance(out_p, dict) and isinstance(out_p.get("audio_ms"), (int, float)):
                    max_tts_audio_ms = max(max_tts_audio_ms, float(out_p["audio_ms"]))
            elif name == "llm" and otype == "GENERATION":
                if isinstance(lat, (int, float)) and lat > 0:
                    llm_latencies_ms.append(round(lat * 1000.0, 1))
                if isinstance(ttft, (int, float)) and ttft > 0:
                    llm_ttft_ms.append(round(ttft * 1000.0, 1))
            elif name == "ChatGoogleGenerativeAI" and otype == "GENERATION" and not is_under_disposition(o):
                if isinstance(lat, (int, float)) and lat > 0:
                    llm_latencies_ms.append(round(lat * 1000.0, 1))
                if isinstance(ttft, (int, float)) and ttft > 0:
                    llm_ttft_ms.append(round(ttft * 1000.0, 1))

        cs_lat = cs_out.get("latency") if isinstance(cs_out.get("latency"), dict) else {}
        if isinstance(cs_lat.get("stt_ms"), dict) and cs_lat["stt_ms"].get("p50"):
            stt_cs_ms.append(float(cs_lat["stt_ms"]["p50"]))
        if isinstance(cs_lat.get("voice_to_voice_ms"), dict) and cs_lat["voice_to_voice_ms"].get("p50"):
            v2v_latencies_ms.append(float(cs_lat["voice_to_voice_ms"]["p50"]))
        elif isinstance(cs_lat.get("model_first_audio_ms"), dict) and cs_lat["model_first_audio_ms"].get("p50"):
            v2v_latencies_ms.append(float(cs_lat["model_first_audio_ms"]["p50"]))

        plans_catalog: list[dict[str, Any]] = []
        cbo_records: list[dict[str, Any]] = []
        other_tool_errors: list[str] = []
        gpp_failed_missing_circle = False
        sdc_errors = 0
        sdc_succeeded = False
        tool_counts: Counter[str] = Counter()
        disp_submissions: list[dict[str, Any]] = []
        book_check_info: dict[str, Any] = {}

        for o in s_obs:
            name = str(o.get("name") or "")
            otype = str(o.get("type") or "")

            if name == "book_check":
                out_p = safe_parse_obj(o.get("output"))
                if isinstance(out_p, dict):
                    no = (out_p.get("node_outputs") or {}).get("book_check")
                    if isinstance(no, dict):
                        book_check_info = no

            if otype != "TOOL":
                continue
            tool_counts[name] += 1
            inp = safe_parse_obj(o.get("input"))
            out = safe_parse_obj(o.get("output"))
            out_str = json.dumps(out, ensure_ascii=False, default=str) if isinstance(out, (dict, list)) else str(out or "")
            is_err = (
                (o.get("level") == "ERROR")
                or ("error calling tool" in out_str.lower())
                or ('"status":"error"' in out_str.lower())
                or ("trigger_event_failed" in out_str.lower())
                or ("400 client error" in out_str.lower())
            )

            if name in {"get_prospective_plans", "get_prospective_plan_details"}:
                if isinstance(out, dict):
                    plans_catalog.extend(out.get("availablePlans") or [])
                if "circleid is required" in out_str.lower():
                    gpp_failed_missing_circle = True
                elif is_err:
                    other_tool_errors.append(f"{name} error: {out_str[:80]}")

            elif name == "create_booking_order":
                in_post_call = is_under_disposition(o)
                success = False
                order_id = ""
                payment_link = ""
                payment_amount = ""
                whatsapp_send = None
                err_msg = ""
                if isinstance(out, dict):
                    inner = safe_parse_obj(out.get("content")) if "content" in out else out
                    if isinstance(inner, dict):
                        success = str(inner.get("status") or "").upper() == "SUCCESS"
                        order_id = str(inner.get("orderId") or "")
                        payment_link = str(inner.get("paymentLink") or "")
                        payment_amount = str(inner.get("paymentAmount") or "")
                        whatsapp_send = inner.get("whatsappSend")
                        if not success:
                            err_msg = str(inner.get("message") or inner.get("error") or out_str[:160])
                    else:
                        err_msg = str(inner)[:160]
                else:
                    success = '"status": "SUCCESS"' in out_str or '"status":"SUCCESS"' in out_str
                    if not success:
                        err_msg = out_str[:160]

                cbo_records.append(
                    {
                        "trace_id": o.get("traceId"),
                        "in_post_call": in_post_call,
                        "success": success,
                        "order_id": order_id,
                        "payment_link": payment_link,
                        "payment_amount": payment_amount,
                        "whatsapp_send": whatsapp_send,
                        "error": err_msg,
                        "latency_ms": round(float(o.get("latency") or 0) * 1000.0, 1),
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
                other_tool_errors.append(f"{name} error: {out_str[:80]}")

        last_disp = disp_submissions[-1] if disp_submissions else {}
        disp_code = str(last_disp.get("disposition_code") or "")
        disp_l1 = str(last_disp.get("disposition") or "")
        disp_subtype = str(last_disp.get("sub_type") or "")
        disp_remarks = str(last_disp.get("remarks") or "")

        turns = extract_transcript(s_obs)
        user_turns = [t["text"] for t in turns if t["role"] == "user"]
        bot_turns = [t["text"] for t in turns if t["role"] == "bot"]

        booking_triggered = len(cbo_records) > 0
        booking_success = any(c["success"] for c in cbo_records)
        bot_claimed_link_sent = any(RE_BOT_CLAIMED_LINK_SENT.search(bt) for bt in bot_turns)

        outcome, agreed_flag, secondary_tags = classify_outcome(
            turns=turns,
            booking_success=booking_success,
            booking_triggered=booking_triggered,
            bot_claimed_link_sent=bot_claimed_link_sent,
            book_check_info=book_check_info,
            disp_code=disp_code,
            call_duration_s=call_duration_s,
        )

        misbehaviors = detect_misbehaviors(
            turns=turns,
            cbo_records=cbo_records,
            book_check_info=book_check_info,
            gpp_failed_missing_circle=gpp_failed_missing_circle,
            sdc_errors=sdc_errors,
            sdc_succeeded=sdc_succeeded,
            other_tool_errors=other_tool_errors,
            plans_catalog=plans_catalog,
            stt_low_conf_count=stt_low_conf_count,
            stt_errors=stt_errors,
            tts_bargeins=tts_bargeins,
            tts_reasks=tts_reasks,
            llm_timeouts=llm_timeouts,
            disp_errors=disp_errors,
            llm_latencies_ms=llm_latencies_ms,
            v2v_latencies_ms=v2v_latencies_ms,
            max_tts_audio_ms=max_tts_audio_ms,
            booking_success=booking_success,
            bot_claimed_link_sent=bot_claimed_link_sent,
            call_duration_s=call_duration_s,
            end_reason=end_reason,
        )
        # In-call misbehaviors (excluding post-call CRM 400 error so live voice quality rate is crystal-clear too)
        in_call_flags = [
            item
            for cat, items in misbehaviors.items()
            for item in items
            if not item.startswith("submit_disposition_code 400")
        ]
        all_misbehavior_flat = [item for items in misbehaviors.values() for item in items]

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

        is_non_human_or_silent = outcome in {
            "Voicemail / Answering Machine / IVR",
            "No Speech / Silent / Unreachable",
        }
        is_connected_human = not is_non_human_or_silent
        is_engaged = is_connected_human and len(user_turns) >= 2 and (call_duration_s or 0) >= 15.0

        first_user = anonymize_text(user_turns[0][:80]) if user_turns else "(no user speech)"
        summary_str = anonymize_text(disp_remarks) if disp_remarks else f"{outcome}; first user utterance: {first_user}"

        calls_out.append(
            {
                "session_id": sid,
                "trace_id": primary_trace,
                "call_id": call_id_meta,
                "timestamp_ist": call_start_utc.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
                "duration_seconds": call_duration_s,
                "duration_source": duration_source,
                "duration_bucket": duration_bucket(call_duration_s),
                "live_model_family": live_model_family,
                "disposition_model": disp_model,
                "models_seen": ", ".join(models_seen),
                "total_turns": len(turns),
                "user_turns": len(user_turns),
                "bot_turns": len(bot_turns),
                "is_connected_human": is_connected_human,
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
                "book_check_status": str(book_check_info.get("booking_status") or ""),
                "book_check_action": str(book_check_info.get("booking_action") or ""),
                "airtel_disp_code": disp_code,
                "airtel_disp_l1": disp_l1,
                "airtel_disp_subtype": disp_subtype,
                "disp_submit_count": len(disp_submissions),
                "end_reason": end_reason,
                "call_termination_reason": term_reason,
                "llm_latencies_ms": llm_latencies_ms,
                "llm_ttft_ms": llm_ttft_ms,
                "stt_span_latencies_ms": stt_span_latencies_ms,
                "stt_cs_ms": stt_cs_ms,
                "tts_latencies_ms": tts_latencies_ms,
                "tts_ttft_ms": tts_ttft_ms,
                "v2v_latencies_ms": v2v_latencies_ms,
                "p50_llm_ms": percentile(llm_latencies_ms, 50),
                "p95_llm_ms": percentile(llm_latencies_ms, 95),
                "p50_ttft_ms": percentile(llm_ttft_ms, 50),
                "stt_low_conf_count": stt_low_conf_count,
                "stt_errors": stt_errors,
                "tts_bargeins": tts_bargeins,
                "interrupted_events": interrupted_events,
                "tts_reasks": tts_reasks,
                "tts_fillers": tts_fillers,
                "llm_timeouts": llm_timeouts,
                "disp_errors": disp_errors,
                "silence_reprompts": int(cs_out.get("silence_reprompts") or 0),
                "total_cost_usd": round(total_cost_usd, 6),
                "tool_counts": dict(tool_counts),
                "misbehaviors_by_cat": misbehaviors,
                "has_in_call_misbehavior": len(in_call_flags) > 0,
                "has_any_misbehavior": len(all_misbehavior_flat) > 0,
                "misbehavior_flags": "; ".join(all_misbehavior_flat),
                "summary": summary_str,
                "transcript_anonymized": [
                    {"role": t["role"], "text": anonymize_text(t["text"])} for t in turns
                ],
            }
        )

    calls_out.sort(key=lambda c: c["timestamp_ist"])

    # Write calls_analyzed.csv
    csv_path = out_dir / "calls_analyzed.csv"
    csv_fields = [
        "session_id",
        "trace_id",
        "timestamp_ist",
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
        "summary",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields, extrasaction="ignore")
        writer.writeheader()
        for row in calls_out:
            writer.writerow(row)

    # Windowed v3 latency scores
    window_scores: dict[str, list[float]] = defaultdict(list)
    for s in scores:
        ts = parse_ts(s.get("timestamp"))
        if ts and WIN_START_UTC <= ts < WIN_END_UTC and isinstance(s.get("value"), (int, float)):
            window_scores[str(s.get("name"))].append(float(s["value"]))

    score_stats = {
        name: {
            "n": len(vals),
            "p50": percentile(vals, 50),
            "p95": percentile(vals, 95),
            "max": round(max(vals), 1),
        }
        for name, vals in sorted(window_scores.items())
    }

    total = len(calls_out)
    connected = sum(1 for c in calls_out if c["is_connected_human"])
    engaged = sum(1 for c in calls_out if c["is_engaged"])
    agreed_cnt = sum(1 for c in calls_out if c["agreed"])
    cbo_trig = sum(1 for c in calls_out if c["booking_link_triggered"])
    cbo_sent = sum(1 for c in calls_out if c["booking_link_sent_confirmed"])
    claimed_total = sum(1 for c in calls_out if c["bot_claimed_link_sent"])
    claimed_no_tool = sum(1 for c in calls_out if c["bot_claimed_link_sent"] and not c["booking_link_sent_confirmed"])

    bucket_order = ["Missing / 0s", "< 10 secs", "10–15 secs", "15–30 secs", "30–60 secs", "60–120 secs", "> 120 secs"]
    bucket_stats = []
    for b in bucket_order:
        grp = [c for c in calls_out if c["duration_bucket"] == b]
        if b == "Missing / 0s" and not grp:
            continue
        ag = sum(1 for c in grp if c["agreed"])
        top_exit = Counter(c["outcome"] for c in grp).most_common(1)[0][0] if grp else "N/A"
        bucket_stats.append(
            {
                "bucket": b,
                "count": len(grp),
                "pct_total": round((len(grp) / total) * 100, 1) if total else 0,
                "agreed": ag,
                "pct_agreed": round((ag / len(grp)) * 100, 1) if grp else 0,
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

    misbehavior_summary: dict[str, dict[str, Any]] = {}
    for cat in [
        "1_tool_call_failures",
        "2_incorrect_or_hallucinated",
        "3_poor_query_or_objection_handling",
        "4_conversation_flow_voice_ux",
        "5_stt_tts_model_issues",
    ]:
        affected = [c for c in calls_out if c["misbehaviors_by_cat"][cat]]
        sub_counter: Counter[str] = Counter()
        for c in affected:
            for item in c["misbehaviors_by_cat"][cat]:
                norm = re.sub(r"\([^)]*\)", "", item).strip()
                sub_counter[norm] += 1
        misbehavior_summary[cat] = {
            "affected_calls": len(affected),
            "pct_calls": round((len(affected) / total) * 100, 1) if total else 0,
            "breakdown": dict(sub_counter.most_common(12)),
        }

    model_comparison: dict[str, Any] = {}
    for fam in ["GPT-4.1 (gpt-4.1-wifi-bot)", "Gemini (gemini-3.5-flash)"]:
        grp = [c for c in calls_out if c["live_model_family"] == fam]
        if not grp:
            continue
        all_llm = [x for c in grp for x in c["llm_latencies_ms"]]
        all_ttft = [x for c in grp for x in c["llm_ttft_ms"]]
        all_stt_cs = [x for c in grp for x in c["stt_cs_ms"]]
        all_stt_span = [x for c in grp for x in c["stt_span_latencies_ms"]]
        all_tts = [x for c in grp for x in c["tts_latencies_ms"]]
        all_tts_ttft = [x for c in grp for x in c["tts_ttft_ms"]]
        c_human = sum(1 for c in grp if c["is_connected_human"])
        c_agreed = sum(1 for c in grp if c["agreed"])
        c_sent = sum(1 for c in grp if c["booking_link_sent_confirmed"])
        c_mis_incall = sum(1 for c in grp if c["has_in_call_misbehavior"])
        c_mis_any = sum(1 for c in grp if c["has_any_misbehavior"])
        c_incall_err = sum(
            1 for c in grp
            if c["cbo_failures"] > 0 or c["gpp_failed_missing_circle"] or c["llm_timeouts"] > 0 or c["stt_errors"] > 0
        )
        c_sdc_err = sum(1 for c in grp if c["sdc_errors"] > 0)
        model_comparison[fam] = {
            "calls": len(grp),
            "connected_human": c_human,
            "llm_turns_logged": len(all_llm),
            "p50_llm_ms": percentile(all_llm, 50),
            "p95_llm_ms": percentile(all_llm, 95),
            "p50_ttft_ms": percentile(all_ttft, 50),
            "p95_ttft_ms": percentile(all_ttft, 95),
            "p50_stt_true_ms": percentile(all_stt_cs, 50) if all_stt_cs else percentile(all_stt_span, 50),
            "p95_stt_true_ms": percentile(all_stt_cs, 95) if all_stt_cs else percentile(all_stt_span, 95),
            "p50_tts_ms": percentile(all_tts, 50),
            "p95_tts_ms": percentile(all_tts, 95),
            "p50_tts_ttft_ms": percentile(all_tts_ttft, 50),
            "in_call_error_or_tool_fail_calls": c_incall_err,
            "in_call_error_rate_pct": round((c_incall_err / len(grp)) * 100, 1),
            "post_call_disp_400_calls": c_sdc_err,
            "post_call_disp_400_rate_pct": round((c_sdc_err / len(grp)) * 100, 1),
            "in_call_misbehavior_calls": c_mis_incall,
            "in_call_misbehavior_rate_pct": round((c_mis_incall / len(grp)) * 100, 1),
            "any_misbehavior_calls": c_mis_any,
            "any_misbehavior_rate_pct": round((c_mis_any / len(grp)) * 100, 1),
            "agreed_calls": c_agreed,
            "agreed_rate_total_pct": round((c_agreed / len(grp)) * 100, 1),
            "agreed_rate_connected_pct": round((c_agreed / c_human) * 100, 1) if c_human else 0,
            "booking_link_sent_calls": c_sent,
            "conversion_rate_total_pct": round((c_sent / len(grp)) * 100, 1),
            "conversion_rate_connected_pct": round((c_sent / c_human) * 100, 1) if c_human else 0,
        }

    # Exact Unique Tool Request Success / Failure Reliability Table
    win_sids = {c["session_id"] for c in calls_out}
    tool_by_sess: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for o in obs:
        if o.get("type") != "TOOL":
            continue
        sid = o.get("sessionId") or trace_to_sess.get(o.get("traceId") or "", "")
        if sid not in win_sids:
            continue
        tname = str(o.get("name") or "")
        out_raw = safe_parse_obj(o.get("output"))
        out_str = json.dumps(out_raw, ensure_ascii=False, default=str) if isinstance(out_raw, (dict, list)) else str(out_raw or "")
        out_low = out_str.lower()
        if tname == "create_booking_order":
            inner = safe_parse_obj(out_raw.get("content")) if isinstance(out_raw, dict) and "content" in out_raw else out_raw
            if isinstance(inner, dict):
                is_err = str(inner.get("status") or "").upper() != "SUCCESS"
            else:
                is_err = True
        else:
            is_err = (
                o.get("level") == "ERROR"
                or "error calling tool" in out_low
                or '"status":"error"' in out_low
                or '"status": "error"' in out_low
                or "trigger_event_failed" in out_low
                or "400 client error" in out_low
                or "circleid is required" in out_low
            )
        tool_by_sess[tname][sid].append({"is_err": is_err, "out": out_str[:140]})

    tool_reliability: list[dict[str, Any]] = []
    for tname, smap in sorted(tool_by_sess.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        raw_total = sum(len(v) for v in smap.values())
        raw_ok = sum(1 for v in smap.values() for x in v if not x["is_err"])
        raw_err = raw_total - raw_ok
        uniq_req = len(smap)
        uniq_first = sum(1 for v in smap.values() if all(not x["is_err"] for x in v))
        uniq_retry = sum(1 for v in smap.values() if any(not x["is_err"] for x in v) and any(x["is_err"] for x in v))
        uniq_ok = uniq_first + uniq_retry
        uniq_fail = sum(1 for v in smap.values() if all(x["is_err"] for x in v))
        top_err = Counter(x["out"][:110] for v in smap.values() for x in v if x["is_err"]).most_common(2)
        tool_reliability.append(
            {
                "tool": tname,
                "unique_requests": uniq_req,
                "unique_succeeded": uniq_ok,
                "unique_first_try": uniq_first,
                "unique_recovered_retry": uniq_retry,
                "unique_failed": uniq_fail,
                "unique_success_rate_pct": round((uniq_ok / uniq_req) * 100, 1) if uniq_req else 0.0,
                "raw_invocations": raw_total,
                "raw_ok": raw_ok,
                "raw_err": raw_err,
                "top_errors": [e[0] for e in top_err],
            }
        )

    # Hourly IST breakdown
    hourly_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in calls_out:
        hr = c["timestamp_ist"][11:13]
        hourly_map[f"{hr}:00–{int(hr)+1:02d}:00 IST"].append(c)
    hourly_breakdown = []
    for hr_lbl in sorted(hourly_map.keys()):
        grp = hourly_map[hr_lbl]
        conn_h = sum(1 for c in grp if c["is_connected_human"])
        ag_h = sum(1 for c in grp if c["agreed"])
        sent_h = sum(1 for c in grp if c["booking_link_sent_confirmed"])
        sdc_err_h = sum(1 for c in grp if c["sdc_errors"] > 0)
        hourly_breakdown.append(
            {
                "hour_ist": hr_lbl,
                "total_calls": len(grp),
                "connected_human": conn_h,
                "agreed": ag_h,
                "booking_link_sent": sent_h,
                "conv_connected_pct": round((sent_h / conn_h) * 100, 1) if conn_h else 0.0,
                "disp_400_failed": sdc_err_h,
            }
        )

    window_label = (
        f"{win_start_ist.strftime('%Y-%m-%d %H:%M:%S IST')} to {win_end_ist.strftime('%H:%M:%S IST')} "
        f"({WIN_START_UTC.strftime('%Y-%m-%d %H:%M')}–{WIN_END_UTC.strftime('%H:%M UTC')})"
    )

    summary_payload = {
        "window": window_label,
        "total_sessions_in_raw_buffer": len(by_sess),
        "excluded_outside_window": excluded_outside_window,
        "orphan_observations_without_session": orphan_obs,
        "funnel": {
            "total_unique_calls": total,
            "connected_human_calls": connected,
            "non_human_or_silent_calls": total - connected,
            "engaged_calls": engaged,
            "immediate_dropoffs_lt15s": sum(1 for c in calls_out if (c["duration_seconds"] or 0) < 15),
            "agreed_calls": agreed_cnt,
            "booking_tool_triggered_calls": cbo_trig,
            "booking_tool_sent_confirmed_calls": cbo_sent,
            "bot_verbally_claimed_link_sent_calls": claimed_total,
            "bot_claimed_link_sent_without_tool_success": claimed_no_tool,
            "conversion_rate_total_pct": round((cbo_sent / total) * 100, 2) if total else 0,
            "conversion_rate_connected_pct": round((cbo_sent / connected) * 100, 2) if connected else 0,
            "agreement_rate_total_pct": round((agreed_cnt / total) * 100, 2) if total else 0,
            "agreement_rate_connected_pct": round((agreed_cnt / connected) * 100, 2) if connected else 0,
        },
        "duration_sources": dict(Counter(c["duration_source"] for c in calls_out)),
        "duration_buckets": bucket_stats,
        "outcomes": outcomes,
        "declined_subcounts": declined_sub,
        "airtel_disp_codes": dict(Counter(c["airtel_disp_code"] or "<missing>" for c in calls_out).most_common(30)),
        "tool_reliability": tool_reliability,
        "hourly_breakdown": hourly_breakdown,
        "misbehavior_summary": misbehavior_summary,
        "calls_with_in_call_misbehavior": sum(1 for c in calls_out if c["has_in_call_misbehavior"]),
        "calls_with_any_misbehavior": sum(1 for c in calls_out if c["has_any_misbehavior"]),
        "model_comparison": model_comparison,
        "detached_v3_score_stats": score_stats,
        "all_tools_totals": dict(sum((Counter(c["tool_counts"]) for c in calls_out), Counter())),
        "total_cost_logged_usd": round(sum(c["total_cost_usd"] for c in calls_out), 4),
    }

    (data_dir / "analysis_summary.json").write_text(json.dumps(summary_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    (data_dir / "calls_structured.json").write_text(json.dumps(calls_out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote CSV: {csv_path} ({len(calls_out)} rows)")
    print(f"Wrote summary: {data_dir / 'analysis_summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
