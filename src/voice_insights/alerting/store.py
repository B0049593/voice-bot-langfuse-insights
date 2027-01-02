"""SQLite historical store for hourly funnel, circle, model, tool, and alert cooldown state."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))


class MetricsStore:
    """Lightweight SQLite store enabling fast Same-Hour and Cumulative vs. Yesterday comparisons."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS hourly_summary (
                    date_ist TEXT NOT NULL,
                    hour_ist INTEGER NOT NULL,
                    all_connected INTEGER NOT NULL DEFAULT 0,
                    human_spoken INTEGER NOT NULL DEFAULT 0,
                    silent_calls INTEGER NOT NULL DEFAULT 0,
                    voicemail_calls INTEGER NOT NULL DEFAULT 0,
                    engaged_calls INTEGER NOT NULL DEFAULT 0,
                    lt10s_calls INTEGER NOT NULL DEFAULT 0,
                    agreed INTEGER NOT NULL DEFAULT 0,
                    cbo_triggered INTEGER NOT NULL DEFAULT 0,
                    booked INTEGER NOT NULL DEFAULT 0,
                    cbo_perm_fail INTEGER NOT NULL DEFAULT 0,
                    gpp_missing_circle INTEGER NOT NULL DEFAULT 0,
                    crm_400_fail INTEGER NOT NULL DEFAULT 0,
                    uniq_tool_total INTEGER NOT NULL DEFAULT 0,
                    uniq_tool_failed INTEGER NOT NULL DEFAULT 0,
                    perf_well_human INTEGER NOT NULL DEFAULT 0,
                    hard_halluc INTEGER NOT NULL DEFAULT 0,
                    halluc_links INTEGER NOT NULL DEFAULT 0,
                    wa_overpromises INTEGER NOT NULL DEFAULT 0,
                    stt_errors INTEGER NOT NULL DEFAULT 0,
                    llm_timeouts INTEGER NOT NULL DEFAULT 0,
                    disp_errors INTEGER NOT NULL DEFAULT 0,
                    p50_llm_ms REAL,
                    p95_llm_ms REAL,
                    p50_ttft_ms REAL,
                    p50_stt_ms REAL,
                    p95_stt_ms REAL,
                    p50_tts_ttfb_ms REAL,
                    p50_v2v_ms REAL,
                    p95_v2v_ms REAL,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    sample_traces_json TEXT NOT NULL DEFAULT '{}',
                    updated_at_ist TEXT NOT NULL,
                    PRIMARY KEY (date_ist, hour_ist)
                );

                CREATE TABLE IF NOT EXISTS hourly_circle (
                    date_ist TEXT NOT NULL,
                    hour_ist INTEGER NOT NULL,
                    circle TEXT NOT NULL,
                    all_connected INTEGER NOT NULL DEFAULT 0,
                    human_spoken INTEGER NOT NULL DEFAULT 0,
                    agreed INTEGER NOT NULL DEFAULT 0,
                    cbo_triggered INTEGER NOT NULL DEFAULT 0,
                    booked INTEGER NOT NULL DEFAULT 0,
                    cbo_perm_fail INTEGER NOT NULL DEFAULT 0,
                    gpp_missing_circle INTEGER NOT NULL DEFAULT 0,
                    crm_400_fail INTEGER NOT NULL DEFAULT 0,
                    uniq_tool_total INTEGER NOT NULL DEFAULT 0,
                    uniq_tool_failed INTEGER NOT NULL DEFAULT 0,
                    perf_well_human INTEGER NOT NULL DEFAULT 0,
                    hard_halluc INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (date_ist, hour_ist, circle)
                );

                CREATE TABLE IF NOT EXISTS hourly_model (
                    date_ist TEXT NOT NULL,
                    hour_ist INTEGER NOT NULL,
                    model_family TEXT NOT NULL,
                    all_connected INTEGER NOT NULL DEFAULT 0,
                    human_spoken INTEGER NOT NULL DEFAULT 0,
                    agreed INTEGER NOT NULL DEFAULT 0,
                    cbo_triggered INTEGER NOT NULL DEFAULT 0,
                    booked INTEGER NOT NULL DEFAULT 0,
                    cbo_perm_fail INTEGER NOT NULL DEFAULT 0,
                    crm_400_fail INTEGER NOT NULL DEFAULT 0,
                    uniq_tool_total INTEGER NOT NULL DEFAULT 0,
                    uniq_tool_failed INTEGER NOT NULL DEFAULT 0,
                    stt_errors INTEGER NOT NULL DEFAULT 0,
                    llm_timeouts INTEGER NOT NULL DEFAULT 0,
                    p50_llm_ms REAL,
                    p95_llm_ms REAL,
                    PRIMARY KEY (date_ist, hour_ist, model_family)
                );

                CREATE TABLE IF NOT EXISTS alert_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_key TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    date_ist TEXT NOT NULL,
                    hour_ist INTEGER NOT NULL,
                    sent_at_ist TEXT NOT NULL,
                    message_preview TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_alert_key_time
                    ON alert_log (alert_key, sent_at_ist);

                CREATE TABLE IF NOT EXISTS lead_models (
                    lead_key TEXT PRIMARY KEY,
                    model_family TEXT NOT NULL,
                    date_ist TEXT NOT NULL,
                    updated_at_ist TEXT NOT NULL
                );
                """
            )

    def upsert_hour(
        self,
        summary: dict[str, Any],
        circles: list[dict[str, Any]],
        models: list[dict[str, Any]],
    ) -> None:
        now_ist = datetime.now(IST).isoformat(timespec="seconds")
        dt = summary["date_ist"]
        hr = int(summary["hour_ist"])
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO hourly_summary (
                    date_ist, hour_ist, all_connected, human_spoken, silent_calls, voicemail_calls,
                    engaged_calls, lt10s_calls, agreed, cbo_triggered, booked, cbo_perm_fail,
                    gpp_missing_circle, crm_400_fail, uniq_tool_total, uniq_tool_failed,
                    perf_well_human, hard_halluc, halluc_links, wa_overpromises,
                    stt_errors, llm_timeouts, disp_errors,
                    p50_llm_ms, p95_llm_ms, p50_ttft_ms, p50_stt_ms, p95_stt_ms,
                    p50_tts_ttfb_ms, p50_v2v_ms, p95_v2v_ms, cost_usd, sample_traces_json, updated_at_ist
                ) VALUES (
                    :date_ist, :hour_ist, :all_connected, :human_spoken, :silent_calls, :voicemail_calls,
                    :engaged_calls, :lt10s_calls, :agreed, :cbo_triggered, :booked, :cbo_perm_fail,
                    :gpp_missing_circle, :crm_400_fail, :uniq_tool_total, :uniq_tool_failed,
                    :perf_well_human, :hard_halluc, :halluc_links, :wa_overpromises,
                    :stt_errors, :llm_timeouts, :disp_errors,
                    :p50_llm_ms, :p95_llm_ms, :p50_ttft_ms, :p50_stt_ms, :p95_stt_ms,
                    :p50_tts_ttfb_ms, :p50_v2v_ms, :p95_v2v_ms, :cost_usd, :sample_traces_json, :updated_at_ist
                )
                ON CONFLICT(date_ist, hour_ist) DO UPDATE SET
                    all_connected=excluded.all_connected,
                    human_spoken=excluded.human_spoken,
                    silent_calls=excluded.silent_calls,
                    voicemail_calls=excluded.voicemail_calls,
                    engaged_calls=excluded.engaged_calls,
                    lt10s_calls=excluded.lt10s_calls,
                    agreed=excluded.agreed,
                    cbo_triggered=excluded.cbo_triggered,
                    booked=excluded.booked,
                    cbo_perm_fail=excluded.cbo_perm_fail,
                    gpp_missing_circle=excluded.gpp_missing_circle,
                    crm_400_fail=excluded.crm_400_fail,
                    uniq_tool_total=excluded.uniq_tool_total,
                    uniq_tool_failed=excluded.uniq_tool_failed,
                    perf_well_human=excluded.perf_well_human,
                    hard_halluc=excluded.hard_halluc,
                    halluc_links=excluded.halluc_links,
                    wa_overpromises=excluded.wa_overpromises,
                    stt_errors=excluded.stt_errors,
                    llm_timeouts=excluded.llm_timeouts,
                    disp_errors=excluded.disp_errors,
                    p50_llm_ms=excluded.p50_llm_ms,
                    p95_llm_ms=excluded.p95_llm_ms,
                    p50_ttft_ms=excluded.p50_ttft_ms,
                    p50_stt_ms=excluded.p50_stt_ms,
                    p95_stt_ms=excluded.p95_stt_ms,
                    p50_tts_ttfb_ms=excluded.p50_tts_ttfb_ms,
                    p50_v2v_ms=excluded.p50_v2v_ms,
                    p95_v2v_ms=excluded.p95_v2v_ms,
                    cost_usd=excluded.cost_usd,
                    sample_traces_json=excluded.sample_traces_json,
                    updated_at_ist=excluded.updated_at_ist
                """,
                {
                    **summary,
                    "sample_traces_json": json.dumps(summary.get("sample_traces", {}), ensure_ascii=False),
                    "updated_at_ist": now_ist,
                },
            )

            conn.execute("DELETE FROM hourly_circle WHERE date_ist=? AND hour_ist=?", (dt, hr))
            for c in circles:
                conn.execute(
                    """
                    INSERT INTO hourly_circle (
                        date_ist, hour_ist, circle, all_connected, human_spoken, agreed,
                        cbo_triggered, booked, cbo_perm_fail, gpp_missing_circle,
                        crm_400_fail, uniq_tool_total, uniq_tool_failed, perf_well_human, hard_halluc
                    ) VALUES (
                        :date_ist, :hour_ist, :circle, :all_connected, :human_spoken, :agreed,
                        :cbo_triggered, :booked, :cbo_perm_fail, :gpp_missing_circle,
                        :crm_400_fail, :uniq_tool_total, :uniq_tool_failed, :perf_well_human, :hard_halluc
                    )
                    """,
                    {"date_ist": dt, "hour_ist": hr, **c},
                )

            conn.execute("DELETE FROM hourly_model WHERE date_ist=? AND hour_ist=?", (dt, hr))
            for m in models:
                conn.execute(
                    """
                    INSERT INTO hourly_model (
                        date_ist, hour_ist, model_family, all_connected, human_spoken, agreed,
                        cbo_triggered, booked, cbo_perm_fail, crm_400_fail,
                        uniq_tool_total, uniq_tool_failed, stt_errors, llm_timeouts,
                        p50_llm_ms, p95_llm_ms
                    ) VALUES (
                        :date_ist, :hour_ist, :model_family, :all_connected, :human_spoken, :agreed,
                        :cbo_triggered, :booked, :cbo_perm_fail, :crm_400_fail,
                        :uniq_tool_total, :uniq_tool_failed, :stt_errors, :llm_timeouts,
                        :p50_llm_ms, :p95_llm_ms
                    )
                    """,
                    {"date_ist": dt, "hour_ist": hr, **m},
                )

            lead_models = summary.get("lead_models") or {}
            if lead_models:
                conn.executemany(
                    """
                    INSERT INTO lead_models (lead_key, model_family, date_ist, updated_at_ist)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(lead_key) DO UPDATE SET
                        model_family=excluded.model_family,
                        date_ist=excluded.date_ist,
                        updated_at_ist=excluded.updated_at_ist
                    """,
                    [(str(k), str(v), dt, now_ist) for k, v in lead_models.items() if k],
                )

    def upsert_lead_models(self, mapping: dict[str, str], date_ist: str) -> None:
        if not mapping:
            return
        now_ist = datetime.now(IST).isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO lead_models (lead_key, model_family, date_ist, updated_at_ist)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(lead_key) DO UPDATE SET
                    model_family=excluded.model_family,
                    date_ist=excluded.date_ist,
                    updated_at_ist=excluded.updated_at_ist
                """,
                [(str(k), str(v), date_ist, now_ist) for k, v in mapping.items() if k],
            )

    def get_lead_models(self, keys: list[str]) -> dict[str, str]:
        clean = sorted({str(k).strip() for k in keys if k and str(k).strip()})
        if not clean:
            return {}
        out: dict[str, str] = {}
        with self._connect() as conn:
            for i in range(0, len(clean), 400):
                chunk = clean[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT lead_key, model_family FROM lead_models WHERE lead_key IN ({placeholders})",
                    chunk,
                ).fetchall()
                for r in rows:
                    out[str(r["lead_key"])] = str(r["model_family"])
        return out

    def get_hour_summary(self, date_ist: str, hour_ist: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM hourly_summary WHERE date_ist=? AND hour_ist=?",
                (date_ist, hour_ist),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["sample_traces"] = json.loads(d.get("sample_traces_json") or "{}")
            return d

    def get_cumulative_summary(self, date_ist: str, through_hour_ist: int) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(all_connected), 0) AS all_connected,
                    COALESCE(SUM(human_spoken), 0) AS human_spoken,
                    COALESCE(SUM(silent_calls), 0) AS silent_calls,
                    COALESCE(SUM(voicemail_calls), 0) AS voicemail_calls,
                    COALESCE(SUM(engaged_calls), 0) AS engaged_calls,
                    COALESCE(SUM(lt10s_calls), 0) AS lt10s_calls,
                    COALESCE(SUM(agreed), 0) AS agreed,
                    COALESCE(SUM(cbo_triggered), 0) AS cbo_triggered,
                    COALESCE(SUM(booked), 0) AS booked,
                    COALESCE(SUM(cbo_perm_fail), 0) AS cbo_perm_fail,
                    COALESCE(SUM(gpp_missing_circle), 0) AS gpp_missing_circle,
                    COALESCE(SUM(crm_400_fail), 0) AS crm_400_fail,
                    COALESCE(SUM(uniq_tool_total), 0) AS uniq_tool_total,
                    COALESCE(SUM(uniq_tool_failed), 0) AS uniq_tool_failed,
                    COALESCE(SUM(perf_well_human), 0) AS perf_well_human,
                    COALESCE(SUM(hard_halluc), 0) AS hard_halluc,
                    COALESCE(SUM(halluc_links), 0) AS halluc_links,
                    COALESCE(SUM(wa_overpromises), 0) AS wa_overpromises,
                    COALESCE(SUM(stt_errors), 0) AS stt_errors,
                    COALESCE(SUM(llm_timeouts), 0) AS llm_timeouts,
                    COALESCE(SUM(disp_errors), 0) AS disp_errors,
                    COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM hourly_summary
                WHERE date_ist=? AND hour_ist<=?
                """,
                (date_ist, through_hour_ist),
            ).fetchone()
            return dict(row)

    def get_multi_day_summary(
        self,
        end_date_ist: str,
        through_hour_ist: int,
        num_days: int = 3,
    ) -> dict[str, Any]:
        """Aggregate metrics across the rolling `num_days` window ending at `(end_date_ist, through_hour_ist)`."""
        end_dt = datetime.strptime(end_date_ist, "%Y-%m-%d")
        start_dt = end_dt - timedelta(days=max(0, num_days - 1))
        start_date_ist = start_dt.strftime("%Y-%m-%d")
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(all_connected), 0) AS all_connected,
                    COALESCE(SUM(human_spoken), 0) AS human_spoken,
                    COALESCE(SUM(engaged_calls), 0) AS engaged_calls,
                    COALESCE(SUM(booked), 0) AS booked,
                    COALESCE(SUM(hard_halluc), 0) AS hard_halluc,
                    COALESCE(SUM(halluc_links), 0) AS halluc_links,
                    COALESCE(SUM(stt_errors), 0) AS stt_errors,
                    COALESCE(SUM(llm_timeouts), 0) AS llm_timeouts
                FROM hourly_summary
                WHERE (date_ist >= ? AND date_ist < ?)
                   OR (date_ist = ? AND hour_ist <= ?)
                """,
                (start_date_ist, end_date_ist, end_date_ist, through_hour_ist),
            ).fetchone()
            result = dict(row)
            result["start_date_ist"] = start_date_ist
            result["end_date_ist"] = end_date_ist
            return result

    def get_hour_circles(self, date_ist: str, hour_ist: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM hourly_circle WHERE date_ist=? AND hour_ist=? ORDER BY all_connected DESC",
                (date_ist, hour_ist),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_cumulative_circles(self, date_ist: str, through_hour_ist: int) -> dict[str, dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    circle,
                    COALESCE(SUM(all_connected), 0) AS all_connected,
                    COALESCE(SUM(human_spoken), 0) AS human_spoken,
                    COALESCE(SUM(agreed), 0) AS agreed,
                    COALESCE(SUM(cbo_triggered), 0) AS cbo_triggered,
                    COALESCE(SUM(booked), 0) AS booked,
                    COALESCE(SUM(cbo_perm_fail), 0) AS cbo_perm_fail,
                    COALESCE(SUM(gpp_missing_circle), 0) AS gpp_missing_circle,
                    COALESCE(SUM(crm_400_fail), 0) AS crm_400_fail,
                    COALESCE(SUM(uniq_tool_total), 0) AS uniq_tool_total,
                    COALESCE(SUM(uniq_tool_failed), 0) AS uniq_tool_failed,
                    COALESCE(SUM(perf_well_human), 0) AS perf_well_human,
                    COALESCE(SUM(hard_halluc), 0) AS hard_halluc
                FROM hourly_circle
                WHERE date_ist=? AND hour_ist<=?
                GROUP BY circle
                ORDER BY all_connected DESC
                """,
                (date_ist, through_hour_ist),
            ).fetchall()
            return {r["circle"]: dict(r) for r in rows}

    def get_hour_models(self, date_ist: str, hour_ist: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM hourly_model WHERE date_ist=? AND hour_ist=? ORDER BY all_connected DESC",
                (date_ist, hour_ist),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_cumulative_models(self, date_ist: str, through_hour_ist: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    model_family,
                    COALESCE(SUM(all_connected), 0) AS all_connected,
                    COALESCE(SUM(human_spoken), 0) AS human_spoken,
                    COALESCE(SUM(agreed), 0) AS agreed,
                    COALESCE(SUM(cbo_triggered), 0) AS cbo_triggered,
                    COALESCE(SUM(booked), 0) AS booked,
                    COALESCE(SUM(cbo_perm_fail), 0) AS cbo_perm_fail,
                    COALESCE(SUM(crm_400_fail), 0) AS crm_400_fail,
                    COALESCE(SUM(uniq_tool_total), 0) AS uniq_tool_total,
                    COALESCE(SUM(uniq_tool_failed), 0) AS uniq_tool_failed,
                    COALESCE(SUM(stt_errors), 0) AS stt_errors,
                    COALESCE(SUM(llm_timeouts), 0) AS llm_timeouts,
                    AVG(p50_llm_ms) AS p50_llm_ms,
                    MAX(p95_llm_ms) AS p95_llm_ms
                FROM hourly_model
                WHERE date_ist=? AND hour_ist<=?
                GROUP BY model_family
                ORDER BY all_connected DESC
                """,
                (date_ist, through_hour_ist),
            ).fetchall()
            return [dict(r) for r in rows]

    def recently_alerted(self, alert_key: str, cooldown_minutes: int = 60) -> bool:
        cutoff = (datetime.now(IST) - timedelta(minutes=cooldown_minutes)).isoformat(timespec="seconds")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM alert_log WHERE alert_key=? AND sent_at_ist >= ? LIMIT 1",
                (alert_key, cutoff),
            ).fetchone()
            return row is not None

    def record_alert(self, alert_key: str, severity: str, date_ist: str, hour_ist: int, preview: str) -> None:
        now_ist = datetime.now(IST).isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO alert_log (alert_key, severity, date_ist, hour_ist, sent_at_ist, message_preview)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (alert_key, severity, date_ist, hour_ist, now_ist, preview[:300]),
            )
