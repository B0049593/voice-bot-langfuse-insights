"""Normalize raw Langfuse traces, observations, and scores into CallRecord objects."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from .models import CallRecord, CallTurn

STT_HINTS = ("stt", "asr", "deepgram", "whisper", "transcrib", "speech_to_text", "sarvam_stt")
TTS_HINTS = ("tts", "elevenlabs", "cartesia", "polly", "playht", "text_to_speech", "synthesi", "sarvam_tts")


def parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        # Handle ms vs seconds
        ts = value / 1000.0 if value > 1e12 else float(value)
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    if isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _extract_text_from_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item.strip())
            elif isinstance(item, dict):
                text = item.get("text") or item.get("content") or item.get("transcript")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        return " ".join(p for p in parts if p)
    if isinstance(content, dict):
        for key in ("text", "content", "transcript", "message", "reply", "response", "utterance"):
            val = content.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, (list, dict)):
                nested = _extract_text_from_content(val)
                if nested:
                    return nested
    return ""


def _extract_tool_names(obj: Any) -> list[str]:
    tools: list[str] = []
    if isinstance(obj, dict):
        if "tool_calls" in obj and isinstance(obj["tool_calls"], list):
            for tc in obj["tool_calls"]:
                if isinstance(tc, dict):
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                    name = fn.get("name") or tc.get("name")
                    if name:
                        tools.append(str(name))
        if "function_call" in obj and isinstance(obj["function_call"], dict):
            name = obj["function_call"].get("name")
            if name:
                tools.append(str(name))
        if obj.get("type") in {"tool_use", "function_call"} and obj.get("name"):
            tools.append(str(obj["name"]))
    elif isinstance(obj, list):
        for item in obj:
            tools.extend(_extract_tool_names(item))
    return tools


def _extract_messages(payload: Any) -> list[tuple[str, str]]:
    """Extract (role, text) pairs from common Langfuse input/output payload shapes."""
    if payload is None:
        return []

    # OpenAI / Anthropic list of message dicts
    if isinstance(payload, list):
        pairs: list[tuple[str, str]] = []
        for item in payload:
            if isinstance(item, dict) and ("role" in item or "speaker" in item):
                role_raw = str(item.get("role") or item.get("speaker") or "").lower()
                role = _normalize_role(role_raw)
                text = _extract_text_from_content(
                    item.get("content") or item.get("text") or item.get("message")
                )
                if role and text:
                    pairs.append((role, text))
        return pairs

    if isinstance(payload, dict):
        # Nested messages / transcript list
        for key in ("messages", "transcript", "conversation", "history", "turns", "choices"):
            val = payload.get(key)
            if isinstance(val, list):
                if key == "choices":
                    extracted: list[tuple[str, str]] = []
                    for choice in val:
                        if isinstance(choice, dict):
                            msg = choice.get("message") or choice.get("delta") or choice
                            extracted.extend(_extract_messages(msg))
                    if extracted:
                        return extracted
                else:
                    extracted = _extract_messages(val)
                    if extracted:
                        return extracted

        # Single message dict with role
        if "role" in payload or "speaker" in payload:
            role = _normalize_role(str(payload.get("role") or payload.get("speaker") or ""))
            text = _extract_text_from_content(
                payload.get("content") or payload.get("text") or payload.get("message")
            )
            if role and text:
                return [(role, text)]

        # Explicit user/assistant fields
        explicit_pairs: list[tuple[str, str]] = []
        for u_key in ("user", "user_input", "prospect", "customer", "query", "prompt"):
            if isinstance(payload.get(u_key), str) and payload[u_key].strip():
                explicit_pairs.append(("user", payload[u_key].strip()))
        for a_key in ("assistant", "agent", "bot", "response", "reply", "answer"):
            if isinstance(payload.get(a_key), str) and payload[a_key].strip():
                explicit_pairs.append(("assistant", payload[a_key].strip()))
        if explicit_pairs:
            return explicit_pairs

    return []


def _normalize_role(raw: str) -> str | None:
    r = raw.strip().lower()
    if r in {"user", "human", "customer", "prospect", "caller", "callee", "lead"}:
        return "user"
    if r in {"assistant", "ai", "bot", "agent", "model"}:
        return "assistant"
    if r in {"system", "developer"}:
        return "system"
    if r in {"tool", "function"}:
        return "tool"
    return None


def _latency_ms(start: datetime | None, end: datetime | None, fallback_sec: Any = None) -> float | None:
    if start and end:
        delta = (end - start).total_seconds() * 1000.0
        if delta >= 0:
            return delta
    if isinstance(fallback_sec, (int, float)) and fallback_sec >= 0:
        # Langfuse latency field on traces/observations is usually in seconds
        return float(fallback_sec) * 1000.0
    return None


def _extract_usage(obs: dict[str, Any]) -> tuple[int, int, float]:
    usage = obs.get("usage") or obs.get("usageDetails") or {}
    tokens_in = int(
        usage.get("input")
        or usage.get("promptTokens")
        or usage.get("input_tokens")
        or obs.get("promptTokens")
        or 0
    )
    tokens_out = int(
        usage.get("output")
        or usage.get("completionTokens")
        or usage.get("output_tokens")
        or obs.get("completionTokens")
        or 0
    )
    cost = float(
        obs.get("calculatedTotalCost")
        or obs.get("totalCost")
        or (obs.get("costDetails") or {}).get("total")
        or usage.get("totalCost")
        or 0.0
    )
    return tokens_in, tokens_out, cost


def _resolve_grouping(traces: list[dict[str, Any]], mode: str) -> str:
    if mode in {"session", "trace"}:
        return mode
    session_ids = [t.get("sessionId") for t in traces if t.get("sessionId")]
    if not session_ids:
        return "trace"
    unique_sessions = set(session_ids)
    # If multiple traces belong to the same session, group by session
    if len(session_ids) / max(len(unique_sessions), 1) > 1.15:
        return "session"
    return "trace"


def normalize_dataset(
    dataset: dict[str, Any],
    group_by: str = "auto",
) -> list[CallRecord]:
    """Convert raw Langfuse traces, observations, and scores into sorted CallRecords."""
    raw_traces: list[dict[str, Any]] = list(dataset.get("traces") or [])
    raw_observations: list[dict[str, Any]] = list(dataset.get("observations") or [])
    raw_scores: list[dict[str, Any]] = list(dataset.get("scores") or [])

    # Synthesize stub trace records if observations exist without trace list
    traces_by_id: dict[str, dict[str, Any]] = {}
    for t in raw_traces:
        tid = t.get("id")
        if tid:
            traces_by_id[str(tid)] = t

    for obs in raw_observations:
        tid = obs.get("traceId")
        if tid and str(tid) not in traces_by_id:
            traces_by_id[str(tid)] = {
                "id": str(tid),
                "sessionId": obs.get("sessionId"),
                "name": obs.get("traceName"),
                "timestamp": obs.get("startTime"),
                "environment": obs.get("environment"),
                "metadata": obs.get("metadata") if isinstance(obs.get("metadata"), dict) else {},
                "tags": obs.get("tags") or [],
            }

    all_traces = list(traces_by_id.values())
    if not all_traces:
        return []

    effective_group = _resolve_grouping(all_traces, group_by)

    # Index observations and scores by traceId
    obs_by_trace: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for obs in raw_observations:
        tid = obs.get("traceId")
        if tid:
            obs_by_trace[str(tid)].append(obs)

    scores_by_trace: dict[str, list[dict[str, Any]]] = defaultdict(list)
    scores_by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sc in raw_scores:
        if sc.get("traceId"):
            scores_by_trace[str(sc["traceId"])].append(sc)
        if sc.get("sessionId"):
            scores_by_session[str(sc["sessionId"])].append(sc)

    # Group traces into calls
    grouped_traces: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in all_traces:
        if effective_group == "session" and t.get("sessionId"):
            key = str(t["sessionId"])
        else:
            key = str(t["id"])
        grouped_traces[key].append(t)

    calls: list[CallRecord] = []
    for call_id, group in grouped_traces.items():
        record = _build_call_record(
            call_id=call_id,
            traces=group,
            obs_by_trace=obs_by_trace,
            scores_by_trace=scores_by_trace,
            scores_by_session=scores_by_session,
        )
        calls.append(record)

    calls.sort(
        key=lambda c: c.started_at or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    return calls


def _build_call_record(
    call_id: str,
    traces: list[dict[str, Any]],
    obs_by_trace: dict[str, list[dict[str, Any]]],
    scores_by_trace: dict[str, list[dict[str, Any]]],
    scores_by_session: dict[str, list[dict[str, Any]]],
) -> CallRecord:
    traces_sorted = sorted(
        traces,
        key=lambda t: parse_timestamp(t.get("timestamp"))
        or datetime.min.replace(tzinfo=timezone.utc),
    )

    session_id = next((str(t["sessionId"]) for t in traces_sorted if t.get("sessionId")), None)
    user_id = next((str(t["userId"]) for t in traces_sorted if t.get("userId")), None)
    release = next((str(t["release"]) for t in traces_sorted if t.get("release")), None)
    environment = next((str(t["environment"]) for t in traces_sorted if t.get("environment")), None)

    tags_set: list[str] = []
    merged_metadata: dict[str, Any] = {}
    timestamps: list[datetime] = []
    total_cost = 0.0
    total_tokens = 0
    error_count = 0
    tool_calls: list[str] = []
    llm_latencies: list[float] = []
    ttft_latencies: list[float] = []
    stt_latencies: list[float] = []
    tts_latencies: list[float] = []
    scores_map: dict[str, Any] = {}
    turns: list[CallTurn] = []
    seen_turn_keys: set[tuple[str, str]] = set()

    trace_ids: list[str] = []
    call_obs: list[dict[str, Any]] = []

    for t in traces_sorted:
        tid = str(t.get("id", ""))
        if tid:
            trace_ids.append(tid)
        ts = parse_timestamp(t.get("timestamp"))
        if ts:
            timestamps.append(ts)
        for tag in t.get("tags") or []:
            if tag not in tags_set:
                tags_set.append(str(tag))
        meta = t.get("metadata")
        if isinstance(meta, dict):
            merged_metadata.update(meta)

        if t.get("totalCost"):
            try:
                total_cost += float(t["totalCost"])
            except (TypeError, ValueError):
                pass

        # Collect nested observations if trace detail already contains them
        nested_obs = t.get("observations")
        if isinstance(nested_obs, list) and nested_obs and isinstance(nested_obs[0], dict):
            call_obs.extend(nested_obs)
        call_obs.extend(obs_by_trace.get(tid, []))

        for sc in scores_by_trace.get(tid, []):
            _add_score(scores_map, sc)

    if session_id:
        for sc in scores_by_session.get(session_id, []):
            _add_score(scores_map, sc)

    # Deduplicate observations by ID and sort chronologically
    dedup_obs: dict[str, dict[str, Any]] = {}
    for idx, obs in enumerate(call_obs):
        oid = str(obs.get("id") or f"obs-{idx}")
        dedup_obs[oid] = obs
    ordered_obs = sorted(
        dedup_obs.values(),
        key=lambda o: parse_timestamp(o.get("startTime"))
        or datetime.min.replace(tzinfo=timezone.utc),
    )

    obs_cost_sum = 0.0
    for obs in ordered_obs:
        obs_type = str(obs.get("type") or "").upper()
        obs_name = str(obs.get("name") or "")
        obs_name_lower = obs_name.lower()

        start_dt = parse_timestamp(obs.get("startTime"))
        end_dt = parse_timestamp(obs.get("endTime"))
        comp_start_dt = parse_timestamp(obs.get("completionStartTime"))
        if start_dt:
            timestamps.append(start_dt)
        if end_dt:
            timestamps.append(end_dt)

        lat_ms = _latency_ms(start_dt, end_dt, fallback_sec=obs.get("latency"))
        ttft_ms = _latency_ms(start_dt, comp_start_dt)
        tokens_in, tokens_out, cost = _extract_usage(obs)
        total_tokens += tokens_in + tokens_out
        obs_cost_sum += cost

        is_error = str(obs.get("level") or "").upper() == "ERROR"
        if is_error:
            error_count += 1

        if any(h in obs_name_lower for h in STT_HINTS):
            if lat_ms is not None:
                stt_latencies.append(lat_ms)
            stt_text = _extract_text_from_content(obs.get("output"))
            if stt_text:
                _append_unique_turn(
                    turns,
                    seen_turn_keys,
                    CallTurn(
                        role="user",
                        text=stt_text,
                        timestamp=end_dt or start_dt,
                        latency_ms=lat_ms,
                        observation_name=obs_name,
                    ),
                )
        elif any(h in obs_name_lower for h in TTS_HINTS):
            if lat_ms is not None:
                tts_latencies.append(lat_ms)
        elif obs_type == "GENERATION" or obs.get("model"):
            if lat_ms is not None:
                llm_latencies.append(lat_ms)
            if ttft_ms is not None:
                ttft_latencies.append(ttft_ms)

        obs_tools = _extract_tool_names(obs.get("output")) + _extract_tool_names(obs.get("input"))
        if "tool" in obs_type.lower() and obs_name:
            obs_tools.append(obs_name)
        for tn in obs_tools:
            if tn not in tool_calls:
                tool_calls.append(tn)

        # Extract conversational turns from GENERATION observations (or spans with messages)
        if obs_type == "GENERATION" or obs.get("model") or any(
            k in obs_name_lower for k in ("llm", "chat", "agent", "turn", "conversation")
        ):
            in_pairs = _extract_messages(obs.get("input"))
            for role, text in in_pairs:
                if role == "system":
                    continue
                _append_unique_turn(
                    turns,
                    seen_turn_keys,
                    CallTurn(role=role, text=text, timestamp=start_dt, observation_name=obs_name),
                )
            if not in_pairs and isinstance(obs.get("input"), str) and obs["input"].strip():
                _append_unique_turn(
                    turns,
                    seen_turn_keys,
                    CallTurn(
                        role="user",
                        text=obs["input"].strip(),
                        timestamp=start_dt,
                        observation_name=obs_name,
                    ),
                )

            out_pairs = _extract_messages(obs.get("output"))
            if out_pairs:
                for role, text in out_pairs:
                    if role == "system":
                        continue
                    _append_unique_turn(
                        turns,
                        seen_turn_keys,
                        CallTurn(
                            role=role,
                            text=text,
                            timestamp=end_dt or start_dt,
                            latency_ms=lat_ms,
                            ttft_ms=ttft_ms,
                            observation_name=obs_name,
                            model=obs.get("model"),
                            cost_usd=cost,
                            tokens_in=tokens_in,
                            tokens_out=tokens_out,
                            tool_calls=obs_tools,
                            is_error=is_error,
                        ),
                    )
            else:
                out_text = _extract_text_from_content(obs.get("output"))
                if out_text:
                    _append_unique_turn(
                        turns,
                        seen_turn_keys,
                        CallTurn(
                            role="assistant",
                            text=out_text,
                            timestamp=end_dt or start_dt,
                            latency_ms=lat_ms,
                            ttft_ms=ttft_ms,
                            observation_name=obs_name,
                            model=obs.get("model"),
                            cost_usd=cost,
                            tokens_in=tokens_in,
                            tokens_out=tokens_out,
                            tool_calls=obs_tools,
                            is_error=is_error,
                        ),
                    )

    # Fallback: extract transcript directly from trace input/output if no turns found in observations
    if not turns:
        for t in traces_sorted:
            ts = parse_timestamp(t.get("timestamp"))
            in_pairs = _extract_messages(t.get("input"))
            for role, text in in_pairs:
                if role != "system":
                    _append_unique_turn(turns, seen_turn_keys, CallTurn(role=role, text=text, timestamp=ts))
            if not in_pairs:
                in_text = _extract_text_from_content(t.get("input"))
                if in_text:
                    _append_unique_turn(turns, seen_turn_keys, CallTurn(role="user", text=in_text, timestamp=ts))

            out_pairs = _extract_messages(t.get("output"))
            for role, text in out_pairs:
                if role != "system":
                    _append_unique_turn(turns, seen_turn_keys, CallTurn(role=role, text=text, timestamp=ts))
            if not out_pairs:
                out_text = _extract_text_from_content(t.get("output"))
                if out_text:
                    _append_unique_turn(turns, seen_turn_keys, CallTurn(role="assistant", text=out_text, timestamp=ts))

    # Prefer observation cost sum if trace totalCost wasn't populated
    if total_cost == 0.0 and obs_cost_sum > 0.0:
        total_cost = obs_cost_sum

    started_at = min(timestamps) if timestamps else None
    ended_at = max(timestamps) if timestamps else None

    # Compute call duration from metadata if explicitly logged, else timestamp span / trace latency
    duration_sec = _extract_duration_sec(merged_metadata, traces_sorted, started_at, ended_at)

    return CallRecord(
        call_id=call_id,
        session_id=session_id,
        trace_ids=trace_ids,
        started_at=started_at,
        ended_at=ended_at,
        duration_sec=duration_sec,
        user_id=user_id,
        release=release,
        environment=environment,
        tags=tags_set,
        metadata=merged_metadata,
        turns=turns,
        scores=scores_map,
        tool_calls=tool_calls,
        total_cost_usd=round(total_cost, 6),
        total_tokens=total_tokens,
        llm_latencies_ms=llm_latencies,
        ttft_latencies_ms=ttft_latencies,
        stt_latencies_ms=stt_latencies,
        tts_latencies_ms=tts_latencies,
        error_count=error_count,
    )


def _append_unique_turn(
    turns: list[CallTurn],
    seen: set[tuple[str, str]],
    turn: CallTurn,
) -> None:
    cleaned = " ".join(turn.text.split())
    if not cleaned:
        return
    key = (turn.role, cleaned.lower())
    if key in seen:
        return
    seen.add(key)
    turn.text = cleaned
    turns.append(turn)


def _add_score(scores_map: dict[str, Any], score: dict[str, Any]) -> None:
    name = score.get("name")
    if not name:
        return
    val = score.get("stringValue") if score.get("stringValue") is not None else score.get("value")
    if val is not None:
        scores_map[str(name)] = val


def _extract_duration_sec(
    metadata: dict[str, Any],
    traces: list[dict[str, Any]],
    started_at: datetime | None,
    ended_at: datetime | None,
) -> float:
    for key in ("call_duration_sec", "call_duration", "duration_sec", "duration_seconds", "duration"):
        val = metadata.get(key)
        if isinstance(val, (int, float)) and val > 0:
            # Guard against ms stored in duration
            return float(val) / 1000.0 if val > 7200 else float(val)

    if started_at and ended_at and ended_at > started_at:
        span = (ended_at - started_at).total_seconds()
        if span > 0:
            return round(span, 2)

    lat_sum = sum(
        float(t["latency"])
        for t in traces
        if isinstance(t.get("latency"), (int, float)) and t["latency"] > 0
    )
    return round(lat_sum, 2)
