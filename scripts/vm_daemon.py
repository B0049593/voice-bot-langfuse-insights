"""Lightweight, zero-cron IST background scheduler for Linux VMs where `crontab` is restricted.

Triggers scripts/vm_cron_run.sh on exact IST wall-clock schedules:
  - Hourly Digest:        :05 past every hour from 10:05 to 21:05 IST
  - Executive Scorecard:  12:05, 15:05, 18:05, 21:05 IST daily
  - 15-min P0 Alerts:     :00, :15, :30, :45 from 09:00 to 21:00 IST
  - EOD Summary:          21:15 IST daily

Run via scripts/manage_vm_daemon.sh start|stop|restart|status
"""

from __future__ import annotations

import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
REPO_DIR = Path(__file__).resolve().parents[1]
RUNNER = REPO_DIR / "scripts" / "vm_cron_run.sh"

_STOP = False


def _handle_signal(signum: int, _frame: object) -> None:
    global _STOP
    print(f"[{datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S IST')}] Received signal {signum}; shutting down.", flush=True)
    _STOP = True


def _launch(mode: str) -> None:
    ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    print(f"[{ts}] Triggering mode={mode} via {RUNNER.name}", flush=True)
    try:
        # Spawn detached from scheduler loop so a slow fetch never delays other scheduled slots
        subprocess.Popen(
            ["/usr/bin/env", "bash", str(RUNNER), mode],
            cwd=str(REPO_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as exc:
        print(f"[{ts}] [ERROR] Failed to launch mode={mode}: {exc}", flush=True)


def main() -> int:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    fired_digest: set[tuple[str, int]] = set()
    fired_scorecard: set[tuple[str, int]] = set()
    fired_alerts: set[tuple[str, int, int]] = set()
    fired_eod: set[str] = set()

    now = datetime.now(IST)
    print(
        f"[{now.strftime('%Y-%m-%d %H:%M:%S IST')}] Wi-Fi Voice Bot VM daemon started "
        f"(digest=10:05-21:05 :05 | scorecard=12:05,15:05,18:05,21:05 | alerts=09:00-21:00 */15m | eod=21:15 IST)",
        flush=True,
    )

    while not _STOP:
        try:
            now = datetime.now(IST)
            day = now.strftime("%Y-%m-%d")
            hr = now.hour
            mn = now.minute

            # Hourly Ops Digest: :05 from 10:05 through 21:05 IST (first completed calling hour is 09:00-10:00)
            if 10 <= hr <= 21 and mn == 5 and (day, hr) not in fired_digest:
                fired_digest.add((day, hr))
                _launch("digest")

            # Executive Scorecard: 12:05, 15:05, 18:05, 21:05 IST daily
            if hr in (12, 15, 18, 21) and mn == 5 and (day, hr) not in fired_scorecard:
                fired_scorecard.add((day, hr))
                _launch("scorecard")

            # 15-min P0 Alert Watcher: :00, :15, :30, :45 from 09:00 through 21:00 IST
            if ((9 <= hr <= 20 and mn in (0, 15, 30, 45)) or (hr == 21 and mn == 0)) and (day, hr, mn) not in fired_alerts:
                fired_alerts.add((day, hr, mn))
                _launch("alerts")

            # End-of-Day Summary: 21:15 IST
            if hr == 21 and mn == 15 and day not in fired_eod:
                fired_eod.add(day)
                _launch("eod")

            # Prune old date keys once a day after midnight
            if hr == 0 and mn == 1:
                fired_digest = {k for k in fired_digest if k[0] == day}
                fired_scorecard = {k for k in fired_scorecard if k[0] == day}
                fired_alerts = {k for k in fired_alerts if k[0] == day}
                fired_eod = {k for k in fired_eod if k == day}
        except Exception as exc:
            print(f"[{datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S IST')}] [ERROR] Scheduler tick failed: {exc}", flush=True)

        # Sleep in short increments so SIGTERM exits cleanly within 1s
        for _ in range(15):
            if _STOP:
                break
            time.sleep(1)

    print(f"[{datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S IST')}] Wi-Fi Voice Bot VM daemon stopped.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
