"""Synthetic Langfuse dataset generator for previewing presentations & dashboards."""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any


SCENARIOS: list[dict[str, Any]] = [
    {
        "weight": 20,
        "duration": (95, 195),
        "tools": ["check_serviceability", "qualify_lead"],
        "score": "qualified_lead",
        "turns": [
            ("assistant", "Hi! I'm calling from FiberNet Wi-Fi with a 200 Mbps unlimited plan starting at 699 rupees with free router installation. Are you currently using home Wi-Fi?"),
            ("user", "Yes, I use Airtel right now, paying around 999 a month, and the speed drops in the evening."),
            ("assistant", "We can save you 300 rupees a month with dedicated fiber and zero evening throttling. May I check coverage for your pincode?"),
            ("user", "Sure, my pincode is 560102 in HSR Layout."),
            ("assistant", "Great news, 560102 is fully fiber-ready! Would you like our technician to visit tomorrow morning at 11 AM for free installation?"),
            ("user", "Yes please, sounds good. Go ahead and confirm tomorrow at 11 AM."),
        ],
    },
    {
        "weight": 15,
        "duration": (55, 110),
        "tools": ["schedule_callback"],
        "score": "callback_requested",
        "turns": [
            ("assistant", "Hello! Calling from FiberNet regarding our new 150 Mbps high-speed Wi-Fi connection in your area with free installation."),
            ("user", "I'm actually driving right now and in between meetings, not a good time."),
            ("assistant", "Completely understand! When would be a convenient time for a quick 2-minute callback?"),
            ("user", "Please call me back tomorrow evening around 6 PM. I'm currently using JioFiber and open to checking plans."),
            ("assistant", "Scheduled for tomorrow at 6 PM. Have a safe drive!"),
        ],
    },
    {
        "weight": 18,
        "duration": (38, 85),
        "tools": [],
        "score": "already_has_wifi",
        "turns": [
            ("assistant", "Hi! We just launched high-speed fiber Wi-Fi in your locality with free dual-band router. Would you like to hear our launch offer?"),
            ("user", "No thanks, I already have ACT Fibernet and I'm happy with it. Plus I'm on an annual plan with 5 months left."),
            ("assistant", "Got it, thank you for sharing! We also offer contract buyout credits when you're closer to renewal."),
            ("user", "Okay, not switching right now, thanks."),
        ],
    },
    {
        "weight": 14,
        "duration": (45, 95),
        "tools": [],
        "score": "not_interested",
        "turns": [
            ("assistant", "Hello! Calling about FiberNet's 300 Mbps unlimited Wi-Fi plans starting at 899 rupees per month."),
            ("user", "That sounds too expensive for me. My local cable broadband is cheaper at 500 rupees."),
            ("assistant", "We also have a 100 Mbps value plan at 549 rupees with much higher reliability."),
            ("user", "Still not interested, I need to check with my family anyway. No thanks."),
        ],
    },
    {
        "weight": 16,
        "duration": (5, 13),
        "tools": [],
        "score": "short_drop",
        "turns": [
            ("assistant", "Hello! I'm calling from FiberNet Wi-Fi with an exclusive broadband upgrade offer for your area—"),
        ],
    },
    {
        "weight": 7,
        "duration": (40, 75),
        "tools": ["check_serviceability"],
        "score": "unserviceable",
        "turns": [
            ("assistant", "Hi! Calling from FiberNet regarding high-speed Wi-Fi connections. Could I check if your pincode is covered?"),
            ("user", "Sure, I recently shifted to 411045."),
            ("assistant", "Let me check 411045. Unfortunately, that area is not serviceable yet, though we're expanding next quarter."),
            ("user", "Okay, no problem."),
        ],
    },
    {
        "weight": 6,
        "duration": (18, 35),
        "tools": ["mark_dnc"],
        "score": "dnc",
        "turns": [
            ("assistant", "Hello! Calling from FiberNet Wi-Fi with a special broadband offer."),
            ("user", "Stop calling me and remove my number from your list, do not call again."),
            ("assistant", "Apologies for the inconvenience. I have added your number to our Do Not Call list immediately."),
        ],
    },
    {
        "weight": 4,
        "duration": (12, 24),
        "tools": [],
        "score": "error",
        "error": True,
        "turns": [
            ("assistant", "Hello! Calling from FiberNet Wi-Fi regarding our broadband plans."),
            ("user", "Hello? I can't hear you properly, there is a long pause."),
        ],
    },
]


def build_demo_dataset(num_calls: int = 80, seed: int = 42) -> dict[str, Any]:
    """Generate a realistic 7-day Langfuse traces/observations/scores dataset."""
    rng = random.Random(seed)
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    traces: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    scores: list[dict[str, Any]] = []

    weights = [s["weight"] for s in SCENARIOS]
    releases = ["v1.4-baseline", "v1.5-short-hook"]

    for i in range(1, num_calls + 1):
        scenario = rng.choices(SCENARIOS, weights=weights, k=1)[0]
        day_offset = rng.randint(0, 6)
        hour = rng.choices(
            [9, 10, 11, 12, 14, 15, 16, 17, 18, 19],
            weights=[6, 12, 14, 10, 10, 12, 12, 10, 9, 5],
            k=1,
        )[0]
        minute = rng.randint(0, 59)
        start_dt = (now - timedelta(days=day_offset)).replace(hour=hour, minute=minute)
        duration = round(rng.uniform(*scenario["duration"]), 1)
        release = releases[0] if day_offset >= 3 else releases[1]

        trace_id = f"trace-wifi-{i:04d}"
        session_id = f"call-sess-{i:04d}"
        has_error = bool(scenario.get("error"))

        traces.append(
            {
                "id": trace_id,
                "sessionId": session_id,
                "name": "wifi-outbound-qualification-call",
                "timestamp": start_dt.isoformat().replace("+00:00", "Z"),
                "release": release,
                "environment": "production",
                "tags": ["outbound", "wifi-sales", release],
                "metadata": {
                    "call_duration_sec": duration,
                    "campaign": "Q4-Fiber-Acquisition",
                    "direction": "outbound",
                },
            }
        )

        # Build chronological STT, LLM generation, and TTS observations
        cur_dt = start_dt
        history: list[dict[str, str]] = [
            {"role": "system", "content": "You are a polite outbound Wi-Fi lead qualification voice agent."}
        ]
        for t_idx, (role, text) in enumerate(scenario["turns"]):
            if role == "user":
                stt_ms = rng.uniform(180, 420)
                stt_end = cur_dt + timedelta(milliseconds=stt_ms)
                observations.append(
                    {
                        "id": f"{trace_id}-stt-{t_idx}",
                        "traceId": trace_id,
                        "type": "SPAN",
                        "name": "deepgram-stt",
                        "startTime": cur_dt.isoformat().replace("+00:00", "Z"),
                        "endTime": stt_end.isoformat().replace("+00:00", "Z"),
                        "output": {"transcript": text},
                    }
                )
                history.append({"role": "user", "content": text})
                cur_dt = stt_end + timedelta(milliseconds=120)
            else:
                base_lat = rng.uniform(650, 1450) if release == "v1.5-short-hook" else rng.uniform(900, 2150)
                if has_error:
                    base_lat = rng.uniform(2600, 3800)
                ttft_ms = base_lat * rng.uniform(0.35, 0.55)
                gen_end = cur_dt + timedelta(milliseconds=base_lat)
                comp_start = cur_dt + timedelta(milliseconds=ttft_ms)
                prompt_toks = rng.randint(320, 780)
                comp_toks = rng.randint(25, 75)
                cost = round((prompt_toks * 0.0000006) + (comp_toks * 0.0000024), 6)

                out_payload: dict[str, Any] = {"role": "assistant", "content": text}
                if scenario["tools"] and t_idx == len(scenario["turns"]) - 1:
                    out_payload["tool_calls"] = [
                        {"function": {"name": tn}} for tn in scenario["tools"]
                    ]

                observations.append(
                    {
                        "id": f"{trace_id}-gen-{t_idx}",
                        "traceId": trace_id,
                        "type": "GENERATION",
                        "name": "llm-turn-response",
                        "model": "gpt-4o-mini",
                        "level": "ERROR" if has_error else "DEFAULT",
                        "startTime": cur_dt.isoformat().replace("+00:00", "Z"),
                        "completionStartTime": comp_start.isoformat().replace("+00:00", "Z"),
                        "endTime": gen_end.isoformat().replace("+00:00", "Z"),
                        "input": list(history),
                        "output": out_payload,
                        "usage": {"input": prompt_toks, "output": comp_toks},
                        "calculatedTotalCost": cost,
                    }
                )
                history.append({"role": "assistant", "content": text})

                tts_ms = rng.uniform(210, 460)
                tts_end = gen_end + timedelta(milliseconds=tts_ms)
                observations.append(
                    {
                        "id": f"{trace_id}-tts-{t_idx}",
                        "traceId": trace_id,
                        "type": "SPAN",
                        "name": "cartesia-tts",
                        "startTime": gen_end.isoformat().replace("+00:00", "Z"),
                        "endTime": tts_end.isoformat().replace("+00:00", "Z"),
                    }
                )
                cur_dt = tts_end + timedelta(seconds=rng.uniform(4, 12))

        scores.append(
            {
                "id": f"score-{trace_id}-disp",
                "traceId": trace_id,
                "name": "call_disposition",
                "stringValue": scenario["score"],
            }
        )
        scores.append(
            {
                "id": f"score-{trace_id}-csat",
                "traceId": trace_id,
                "name": "voice_naturalness",
                "value": round(rng.uniform(3.2, 4.9) if not has_error else rng.uniform(1.5, 2.5), 2),
            }
        )

    return {
        "host": "demo://synthetic-intranet-langfuse",
        "from_timestamp": (now - timedelta(days=7)).isoformat().replace("+00:00", "Z"),
        "to_timestamp": now.isoformat().replace("+00:00", "Z"),
        "api_versions": {"traces": "demo", "observations": "demo"},
        "traces": traces,
        "observations": observations,
        "scores": scores,
    }
