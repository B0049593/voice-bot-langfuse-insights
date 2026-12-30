"""Optional OpenAI-compatible LLM qualitative transcript evaluator (cloud or intranet)."""

from __future__ import annotations

import json
from typing import Any, Callable

import httpx

from .config import AppConfig
from .models import CallRecord

SYSTEM_PROMPT = """You are an expert QA analyst reviewing outbound voice bot calls selling Wi-Fi / broadband connections.
Return ONLY valid JSON with these exact keys:
{
  "disposition": one of ["Qualified Lead", "Callback Requested", "Not Interested", "Already Has Wi-Fi", "Unserviceable / Wrong Location", "No Answer / Voicemail / Short Drop", "DNC / Do Not Call", "Technical / Bot Error", "Unclassified / Partial"],
  "primary_objection": short string or "None",
  "bot_quality_score": integer 1 to 5,
  "failure_modes": list of zero or more from ["Repetition / Looping", "Awkward Latency / Interruption", "Off-Script / Hallucination", "Poor Objection Handling", "Missed Qualification Slot", "Language / ASR Misunderstanding"],
  "summary": concise 1-sentence executive summary of the call
}"""


def analyze_calls_with_llm(
    calls: list[CallRecord],
    config: AppConfig,
    max_calls: int = 50,
    on_progress: Callable[[int, int], None] | None = None,
) -> int:
    """Evaluate up to `max_calls` transcripts via an OpenAI-compatible endpoint."""
    if not config.has_llm_config:
        raise ValueError(
            "LLM_API_KEY (or OPENAI_API_KEY) is not configured in .env. "
            "Set LLM_API_KEY / LLM_BASE_URL / LLM_MODEL or omit --with-llm."
        )

    candidates = [c for c in calls if c.full_transcript.strip()][:max_calls]
    evaluated = 0

    with httpx.Client(
        base_url=config.llm_base_url,
        timeout=config.timeout_seconds,
        verify=config.llm_verify_ssl,
        trust_env=config.trust_env,
        headers={
            "Authorization": f"Bearer {config.llm_api_key}",
            "Content-Type": "application/json",
        },
    ) as client:
        for idx, call in enumerate(candidates, start=1):
            transcript_excerpt = call.full_transcript[:4000]
            payload: dict[str, Any] = {
                "model": config.llm_model,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": (
                            f"Call ID: {call.call_id}\n"
                            f"Duration: {call.duration_sec}s | Errors: {call.error_count}\n\n"
                            f"Transcript:\n{transcript_excerpt}"
                        ),
                    },
                ],
            }
            try:
                resp = client.post("/chat/completions", json=payload)
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = json.loads(content)
                if isinstance(parsed, dict):
                    call.llm_evaluation = parsed
                    evaluated += 1
            except Exception:
                # Non-fatal: deterministic classifier handles any call that fails LLM eval
                pass

            if on_progress:
                on_progress(idx, len(candidates))

    return evaluated
