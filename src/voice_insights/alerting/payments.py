"""Read-only TaskManager PROD payment counter for the hourly leadership Telegram digest.

Uses the exact approved TaskManager SQL definition:
  - task.organisation_process_path = 'AIRTEL.HOMES.ACQUISITION'
  - task.modified_date >= <day_start> AND task.created_date >= <day_start - 20 days>
  - task.txn_id IN (
      SELECT DISTINCT txn_id FROM task_history
      WHERE organisation_process_path = 'AIRTEL.HOMES.ACQUISITION'
        AND modified_date >= <day_start> AND modified_date < <window_end>
        AND status = 'PAYMENT_SUCCESS'
        AND pending_with_role = 'Bot'
    )
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

DEFAULT_STATEMENT_TIMEOUT_SEC = 90
DEFAULT_CONNECT_TIMEOUT_SEC = 15
DEFAULT_MAX_ATTEMPTS = 2
RETRY_BACKOFF_SEC = 2.0


@dataclass
class PaymentStats:
    today_total: int
    today_by_circle: dict[str, int]
    yesterday_total: int
    yesterday_by_circle: dict[str, int]
    today_rows: list[tuple[str, str, str, str]] = field(default_factory=list)  # kept for backwards compatibility


# Single-pass query for BOTH today and yesterday same-window Bot payments.
# Semantically identical to running the approved per-day SQL twice, while scanning
# task_history_status_idx (~20.8M entries on the 9 TB unpartitioned task_history table)
# only ONCE instead of twice.
_COMBINED_PAYMENT_COUNT_SQL = """
WITH th AS (
    SELECT
        txn_id,
        BOOL_OR(modified_date >= %s::timestamp AND modified_date < %s::timestamp) AS in_today,
        BOOL_OR(modified_date >= %s::timestamp AND modified_date < %s::timestamp) AS in_yesterday
    FROM task_history
    WHERE organisation_process_path = 'AIRTEL.HOMES.ACQUISITION'
      AND (
          (modified_date >= %s::timestamp AND modified_date < %s::timestamp)
          OR (modified_date >= %s::timestamp AND modified_date < %s::timestamp)
      )
      AND status = 'PAYMENT_SUCCESS'
      AND pending_with_role = 'Bot'
    GROUP BY txn_id
)
SELECT
    t.circle,
    COUNT(DISTINCT t.txn_id) FILTER (
        WHERE th.in_today
          AND t.modified_date >= %s::timestamp
          AND t.created_date >= %s::timestamp
    ) AS today_paid,
    COUNT(DISTINCT t.txn_id) FILTER (
        WHERE th.in_yesterday
          AND t.modified_date >= %s::timestamp
          AND t.created_date >= %s::timestamp
    ) AS yesterday_paid
FROM task t
JOIN th ON th.txn_id = t.txn_id
WHERE t.organisation_process_path = 'AIRTEL.HOMES.ACQUISITION'
  AND t.modified_date >= %s::timestamp
  AND t.created_date >= %s::timestamp
GROUP BY t.circle;
"""


def _window_bounds(report_date: str, window_end_hour: int, window_end_minute: int) -> tuple[datetime, datetime, datetime]:
    day_start = datetime.strptime(report_date, "%Y-%m-%d")
    win_end = day_start + timedelta(hours=window_end_hour, minutes=window_end_minute)
    created_cutoff = day_start - timedelta(days=20)
    return day_start, win_end, created_cutoff


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def fetch_taskmanager_payments(
    report_date: str,
    window_end_hour: int,
    window_end_minute: int = 0,
    env_file: str | Path | None = None,
) -> PaymentStats | None:
    """Query TaskManager PROD read-only for day-to-date and yesterday-same-window Bot payments.

    Returns None gracefully if TASKMANAGER_DB_* env vars are unset, psycopg2 is unavailable,
    or the DB query fails/times out after retries so the hourly digest is never blocked.
    """
    if env_file:
        load_dotenv(dotenv_path=env_file, override=False)

    host = os.getenv("TASKMANAGER_DB_HOST", "").strip()
    dbname = os.getenv("TASKMANAGER_DB_NAME", "").strip()
    user = os.getenv("TASKMANAGER_DB_USER", "").strip()
    password = os.getenv("TASKMANAGER_DB_PASSWORD", "").strip()
    port = _env_int("TASKMANAGER_DB_PORT", 5432, minimum=1)

    if not (host and dbname and user and password):
        return None

    try:
        import psycopg2
    except ImportError:
        logger.warning("psycopg2 is not installed; skipping TaskManager payment query.")
        return None

    statement_timeout_sec = _env_int("TASKMANAGER_DB_STATEMENT_TIMEOUT_SEC", DEFAULT_STATEMENT_TIMEOUT_SEC, minimum=10)
    connect_timeout_sec = _env_int("TASKMANAGER_DB_CONNECT_TIMEOUT_SEC", DEFAULT_CONNECT_TIMEOUT_SEC, minimum=5)
    max_attempts = _env_int("TASKMANAGER_DB_MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS, minimum=1)

    t_start, t_end, t_created = _window_bounds(report_date, window_end_hour, window_end_minute)
    y_start = t_start - timedelta(days=1)
    y_end = t_end - timedelta(days=1)
    y_created = y_start - timedelta(days=20)

    params = (
        t_start, t_end,
        y_start, y_end,
        t_start, t_end,
        y_start, y_end,
        t_start, t_created,
        y_start, y_created,
        y_start, y_created,
    )

    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        conn = None
        try:
            conn = psycopg2.connect(
                host=host,
                port=port,
                dbname=dbname,
                user=user,
                password=password,
                connect_timeout=connect_timeout_sec,
            )
            conn.set_session(readonly=True, autocommit=True)
            conn.set_client_encoding("UTF8")
            with conn.cursor() as cur:
                cur.execute("SET statement_timeout = %s;", (f"{statement_timeout_sec}s",))
                cur.execute(_COMBINED_PAYMENT_COUNT_SQL, params)
                rows = cur.fetchall()

            today_by_circle: dict[str, int] = {}
            y_by_circle: dict[str, int] = {}
            for circle, today_cnt, y_cnt in rows:
                c_s = str(circle or "UNKNOWN")
                t_n = int(today_cnt or 0)
                y_n = int(y_cnt or 0)
                if t_n > 0:
                    today_by_circle[c_s] = today_by_circle.get(c_s, 0) + t_n
                if y_n > 0:
                    y_by_circle[c_s] = y_by_circle.get(c_s, 0) + y_n

            return PaymentStats(
                today_total=sum(today_by_circle.values()),
                today_by_circle=today_by_circle,
                yesterday_total=sum(y_by_circle.values()),
                yesterday_by_circle=y_by_circle,
            )
        except Exception as exc:
            last_exc = exc
            if attempt < max_attempts:
                logger.warning(
                    "TaskManager payment query attempt %d/%d failed (%s); retrying in %.0fs...",
                    attempt,
                    max_attempts,
                    str(exc).strip(),
                    RETRY_BACKOFF_SEC,
                )
                time.sleep(RETRY_BACKOFF_SEC)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    logger.warning(
        "TaskManager payment query failed after %d attempt(s) (%s); continuing digest without payment counts.",
        max_attempts,
        str(last_exc).strip() if last_exc else "unknown error",
    )
    return None
