"""Schema discovery tool to inspect how a voice bot logs calls into Langfuse."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .client import LangfuseClient


def _shape_of(value: Any, depth: int = 0) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return f"str(len={len(value)})"
    if isinstance(value, list):
        if not value:
            return "list[]"
        if depth >= 2:
            return f"list[{len(value)}]"
        return f"list[{len(value)} x {_shape_of(value[0], depth + 1)}]"
    if isinstance(value, dict):
        if depth >= 2:
            return f"dict({len(value)} keys)"
        keys = list(value.keys())[:6]
        suffix = ", ..." if len(value) > 6 else ""
        return "dict{" + ", ".join(str(k) for k in keys) + suffix + "}"
    return type(value).__name__


def inspect_langfuse_schema(
    client: LangfuseClient,
    sample_limit: int = 20,
    save_sample_path: Path | None = None,
) -> dict[str, Any]:
    """Query recent traces, observations, and scores to diagnose call schema."""
    dataset = client.fetch_dataset(max_traces=sample_limit)
    traces = dataset.get("traces", [])
    observations = dataset.get("observations", [])
    scores = dataset.get("scores", [])

    trace_names = Counter(t.get("name") or "<unnamed>" for t in traces)
    releases = Counter(t.get("release") or "<none>" for t in traces)
    environments = Counter(t.get("environment") or "<default>" for t in traces)
    tags = Counter(tag for t in traces for tag in (t.get("tags") or []))

    session_ids = [t.get("sessionId") for t in traces if t.get("sessionId")]
    unique_sessions = set(session_ids)
    traces_per_session = (
        len(session_ids) / len(unique_sessions) if unique_sessions else 0.0
    )

    if session_ids and traces_per_session > 1.2:
        recommended_grouping = "session"
        grouping_reason = (
            f"{len(session_ids)}/{len(traces)} traces have sessionId with avg "
            f"{traces_per_session:.1f} traces/session (multi-turn per session)."
        )
    elif session_ids and len(unique_sessions) == len(session_ids):
        recommended_grouping = "trace"
        grouping_reason = (
            "Each trace has a 1:1 sessionId (one trace represents one full call)."
        )
    else:
        recommended_grouping = "trace"
        grouping_reason = "Most traces do not share a sessionId; grouping by traceId."

    metadata_keys = Counter()
    trace_input_shapes = Counter()
    trace_output_shapes = Counter()
    for t in traces:
        meta = t.get("metadata")
        if isinstance(meta, dict):
            metadata_keys.update(meta.keys())
        trace_input_shapes[_shape_of(t.get("input"))] += 1
        trace_output_shapes[_shape_of(t.get("output"))] += 1

    obs_types = Counter(o.get("type") or "<unknown>" for o in observations)
    obs_names = Counter(o.get("name") or "<unnamed>" for o in observations)
    obs_models = Counter(o.get("model") for o in observations if o.get("model"))
    obs_input_shapes = Counter(_shape_of(o.get("input")) for o in observations[:50])
    obs_output_shapes = Counter(_shape_of(o.get("output")) for o in observations[:50])

    score_names = Counter(s.get("name") or "<unnamed>" for s in scores)
    score_samples: dict[str, list[Any]] = {}
    for s in scores:
        name = s.get("name") or "<unnamed>"
        val = s.get("stringValue") if s.get("stringValue") is not None else s.get("value")
        bucket = score_samples.setdefault(name, [])
        if len(bucket) < 5 and val not in bucket:
            bucket.append(val)

    summary = {
        "api_versions": dataset.get("api_versions", {}),
        "sample_counts": {
            "traces": len(traces),
            "observations": len(observations),
            "scores": len(scores),
        },
        "recommended_grouping": recommended_grouping,
        "grouping_reason": grouping_reason,
        "trace_names": dict(trace_names.most_common(15)),
        "releases": dict(releases.most_common(10)),
        "environments": dict(environments.most_common(10)),
        "tags": dict(tags.most_common(15)),
        "metadata_keys": dict(metadata_keys.most_common(20)),
        "trace_input_shapes": dict(trace_input_shapes.most_common(5)),
        "trace_output_shapes": dict(trace_output_shapes.most_common(5)),
        "observation_types": dict(obs_types.most_common(10)),
        "observation_names": dict(obs_names.most_common(20)),
        "models": dict(obs_models.most_common(10)),
        "observation_input_shapes": dict(obs_input_shapes.most_common(5)),
        "observation_output_shapes": dict(obs_output_shapes.most_common(5)),
        "score_names": dict(score_names.most_common(15)),
        "score_sample_values": score_samples,
    }

    if save_sample_path:
        save_sample_path.parent.mkdir(parents=True, exist_ok=True)
        save_sample_path.write_text(
            json.dumps(
                {
                    "summary": summary,
                    "sample_trace": traces[0] if traces else None,
                    "sample_observations": observations[:5],
                    "sample_scores": scores[:5],
                },
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )

    return summary
