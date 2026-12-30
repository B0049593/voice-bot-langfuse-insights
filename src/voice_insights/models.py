"""Typed data models for normalized voice calls and leadership insights."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class CallTurn:
    """Single conversational turn or logged interaction within a call."""

    role: str  # user | assistant | system | tool
    text: str
    timestamp: datetime | None = None
    latency_ms: float | None = None
    ttft_ms: float | None = None
    observation_name: str | None = None
    model: str | None = None
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    tool_calls: list[str] = field(default_factory=list)
    is_error: bool = False


@dataclass
class CallRecord:
    """Unified representation of one outbound voice bot call."""

    call_id: str
    session_id: str | None = None
    trace_ids: list[str] = field(default_factory=list)
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_sec: float = 0.0
    user_id: str | None = None
    release: str | None = None
    environment: str | None = None
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    turns: list[CallTurn] = field(default_factory=list)
    scores: dict[str, Any] = field(default_factory=dict)
    tool_calls: list[str] = field(default_factory=list)

    total_cost_usd: float = 0.0
    total_tokens: int = 0
    llm_latencies_ms: list[float] = field(default_factory=list)
    ttft_latencies_ms: list[float] = field(default_factory=list)
    stt_latencies_ms: list[float] = field(default_factory=list)
    tts_latencies_ms: list[float] = field(default_factory=list)
    error_count: int = 0

    # Domain analytics fields (populated by analytics / LLM evaluator)
    disposition: str = "Unclassified / Partial"
    qualification_slots: dict[str, str] = field(default_factory=dict)
    objections: list[str] = field(default_factory=list)
    competitors_mentioned: list[str] = field(default_factory=list)
    llm_evaluation: dict[str, Any] | None = None

    @property
    def turn_count(self) -> int:
        return sum(1 for t in self.turns if t.role in {"user", "assistant"})

    @property
    def user_turn_count(self) -> int:
        return sum(1 for t in self.turns if t.role == "user")

    @property
    def assistant_turn_count(self) -> int:
        return sum(1 for t in self.turns if t.role == "assistant")

    @property
    def full_transcript(self) -> str:
        lines = []
        for t in self.turns:
            if t.role in {"user", "assistant"} and t.text.strip():
                speaker = "Prospect" if t.role == "user" else "Voice Bot"
                lines.append(f"{speaker}: {t.text.strip()}")
        return "\n".join(lines)

    @property
    def avg_llm_latency_ms(self) -> float | None:
        if not self.llm_latencies_ms:
            return None
        return sum(self.llm_latencies_ms) / len(self.llm_latencies_ms)

    @property
    def p95_llm_latency_ms(self) -> float | None:
        if not self.llm_latencies_ms:
            return None
        ordered = sorted(self.llm_latencies_ms)
        idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
        return ordered[idx]


@dataclass
class FunnelStage:
    name: str
    count: int
    pct_of_total: float
    conversion_from_prev_pct: float


@dataclass
class DailyMetric:
    date: str
    total_calls: int
    qualified_calls: int
    callback_calls: int
    positive_rate_pct: float
    avg_duration_sec: float
    total_cost_usd: float


@dataclass
class HourlyMetric:
    hour: int
    label: str
    total_calls: int
    engaged_calls: int
    positive_calls: int
    positive_rate_pct: float


@dataclass
class ReleaseMetric:
    release: str
    total_calls: int
    positive_calls: int
    positive_rate_pct: float
    avg_duration_sec: float
    p95_latency_ms: float | None
    error_rate_pct: float
    avg_cost_usd: float


@dataclass
class InsightsReport:
    """Aggregated executive and operational insights across all analyzed calls."""

    generated_at: str
    period_label: str
    date_start: str
    date_end: str
    total_calls: int

    # Headline outcomes
    qualified_count: int
    callback_count: int
    positive_outcome_count: int
    positive_outcome_rate_pct: float
    qualified_rate_pct: float
    engaged_calls_count: int
    engaged_rate_pct: float
    early_dropoff_count: int
    early_dropoff_rate_pct: float

    # Duration & turns
    avg_duration_sec: float
    median_duration_sec: float
    avg_turns: float
    duration_buckets: dict[str, int]
    turn_dropoff_buckets: dict[str, int]

    # Latency & reliability
    p50_llm_latency_ms: float | None
    p90_llm_latency_ms: float | None
    p95_llm_latency_ms: float | None
    p50_ttft_ms: float | None
    p95_ttft_ms: float | None
    p50_stt_latency_ms: float | None
    p50_tts_latency_ms: float | None
    slow_turn_count: int
    slow_turn_rate_pct: float
    calls_with_errors: int
    error_rate_pct: float

    # Cost economics
    total_cost_usd: float
    avg_cost_per_call_usd: float
    cost_per_qualified_lead_usd: float | None
    cost_per_positive_outcome_usd: float | None
    total_tokens: int

    # Distributions & breakdowns
    funnel: list[FunnelStage]
    dispositions: dict[str, int]
    objections: dict[str, int]
    competitors: dict[str, int]
    slot_capture_rates: dict[str, float]
    score_averages: dict[str, float]
    daily_metrics: list[DailyMetric]
    hourly_metrics: list[HourlyMetric]
    release_metrics: list[ReleaseMetric]
    top_tools: dict[str, int]

    # Leadership narrative
    executive_takeaways: list[str]
    recommendations: list[dict[str, str]]  # [{"priority", "area", "action", "impact"}]
    best_calling_window: str | None = None
    llm_avg_quality_score: float | None = None
    llm_failure_modes: dict[str, int] = field(default_factory=dict)

    # Underlying normalized calls for drill-down / interactive HTML explorer
    calls: list[CallRecord] = field(default_factory=list)
