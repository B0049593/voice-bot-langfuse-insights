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
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)


@dataclass
class PaymentStats:
    today_total: int
    today_by_circle: dict[str, int]
    yesterday_total: int
    yesterday_by_circle: dict[str, int]
    today_rows: list[tuple[str, str, str, str]]  # (circle, order_id, lead_id, txn_id)


_PAYMENT_ROWS_SQL = """
SELECT DISTINCT
    circle,
    order_id,
    lead_id,
    txn_id
FROM task
WHERE organisation_process_path = 'AIRTEL.HOMES.ACQUISITION'
  AND modified_date >= %s::timestamp
  AND created_date >= %s::timestamp
  AND txn_id IN (
      SELECT DISTINCT txn_id
      FROM task_history
      WHERE organisation_process_path = 'AIRTEL.HOMES.ACQUISITION'
        AND modified_date >= %s::timestamp
        AND modified_date < %s::timestamp
        AND status = 'PAYMENT_SUCCESS'
        AND pending_with_role = 'Bot'
  );
"""

_PAYMENT_COUNT_SQL = """
SELECT
    circle,
    COUNT(DISTINCT txn_id) AS paid_count
FROM task
WHERE organisation_process_path = 'AIRTEL.HOMES.ACQUISITION'
  AND modified_date >= %s::timestamp
  AND created_date >= %s::timestamp
  AND txn_id IN (
      SELECT DISTINCT txn_id
      FROM task_history
      WHERE organisation_process_path = 'AIRTEL.HOMES.ACQUISITION'
        AND modified_date >= %s::timestamp
        AND modified_date < %s::timestamp
        AND status = 'PAYMENT_SUCCESS'
        AND pending_with_role = 'Bot'
  )
GROUP BY circle;
"""


def _window_bounds(report_date: str, window_end_hour: int, window_end_minute: int) -> tuple[datetime, datetime, datetime]:
    day_start = datetime.strptime(report_date, "%Y-%m-%d")
    win_end = day_start + timedelta(hours=window_end_hour, minutes=window_end_minute)
    created_cutoff = day_start - timedelta(days=20)
    return day_start, win_end, created_cutoff


def fetch_taskmanager_payments(
    report_date: str,
    window_end_hour: int,
    window_end_minute: int = 0,
    env_file: str | Path | None = None,
) -> PaymentStats | None:
    """Query TaskManager PROD read-only for day-to-date and yesterday-same-window Bot payments.

    Returns None gracefully if TASKMANAGER_DB_* env vars are unset, psycopg2 is unavailable,
    or the DB query fails/times out so the hourly digest is never blocked.
    """
    if env_file:
        load_dotenv(dotenv_path=env_file, override=False)

    host = os.getenv("TASKMANAGER_DB_HOST", "").strip()
    dbname = os.getenv("TASKMANAGER_DB_NAME", "").strip()
    user = os.getenv("TASKMANAGER_DB_USER", "").strip()
    password = os.getenv("TASKMANAGER_DB_PASSWORD", "").strip()
    port = int(os.getenv("TASKMANAGER_DB_PORT", "5432").strip() or "5432")

    if not (host and dbname and user and password):
        return None

    try:
        import psycopg2
    except ImportError:
        logger.warning("psycopg2 is not installed; skipping TaskManager payment query.")
        return None

    t_start, t_end, t_created = _window_bounds(report_date, window_end_hour, window_end_minute)
    y_start = t_start - timedelta(days=1)
    y_end = t_end - timedelta(days=1)
    y_created = y_start - timedelta(days=20)

    conn = None
    try:
        conn = psycopg2.connect(
            host=host,
            port=port,
            dbname=dbname,
            user=user,
            password=password,
            connect_timeout=8,
        )
        conn.set_session(readonly=True, autocommit=True)
        conn.set_client_encoding("UTF8")
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '25s';")

            cur.execute(_PAYMENT_ROWS_SQL, (t_start, t_created, t_start, t_end))
            raw_today = cur.fetchall()
            # Deduplicate by txn_id so totals match COUNT(DISTINCT txn_id) exactly
            seen_txns: set[str] = set()
            today_rows: list[tuple[str, str, str, str]] = []
            today_by_circle: dict[str, int] = {}
            for circ, oid, lid, tid in raw_today:
                tid_s = str(tid or "")
                if tid_s in seen_txns:
                    continue
                seen_txns.add(tid_s)
                c_s = str(circ or "UNKNOWN")
                today_rows.append((c_s, str(oid or ""), str(lid or ""), tid_s))
                today_by_circle[c_s] = today_by_circle.get(c_s, 0) + 1

            cur.execute(_PAYMENT_COUNT_SQL, (y_start, y_created, y_start, y_end))
            y_by_circle = {str(c or "UNKNOWN"): int(n) for c, n in cur.fetchall()}

        return PaymentStats(
            today_total=len(today_rows),
            today_by_circle=today_by_circle,
            yesterday_total=sum(y_by_circle.values()),
            yesterday_by_circle=y_by_circle,
            today_rows=today_rows,
        )
    except Exception as exc:
        logger.warning("TaskManager payment query failed (%s); continuing digest without payment counts.", exc)
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
