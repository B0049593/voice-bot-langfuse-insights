"""CLI runner for hourly Telegram digests, 15-min P0 alerts, EOD summaries, and historical replay."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voice_insights.alerting.monitor import (
    IST,
    AlertThresholds,
    analyze_window,
    evaluate_alerts,
    fetch_langfuse_window,
    format_alert_message,
    format_executive_scorecard,
    format_hourly_digest,
)
from voice_insights.alerting.store import MetricsStore
from voice_insights.alerting.telegram import TelegramClient, TelegramConfig
from voice_insights.config import AppConfig

ENV_FILE = ROOT / ".env"
DB_PATH = ROOT / "data/alerts/metrics_history.db"


def _strip_html(s: str) -> str:
    import html
    import re
    return html.unescape(re.sub(r"<[^>]+>", "", s))


def main() -> int:
    parser = argparse.ArgumentParser(description="Wi-Fi Voice Bot Hourly Monitor & Telegram Alerter")
    parser.add_argument(
        "--mode",
        choices=["digest", "scorecard", "alerts", "eod", "replay"],
        default="digest",
        help="digest=pull last completed hour + send hourly ops digest; scorecard=pull last completed hour + send executive scorecard; alerts=pull last 60m + alert only on breaches; eod=send end-of-day summary; replay=replay a historical hour from SQLite",
    )
    parser.add_argument("--date", help="Override IST date YYYY-MM-DD (used with replay or manual backfill)")
    parser.add_argument("--hour", type=int, help="Override IST hour 0–23 (e.g. 15 means 15:00–16:00 IST)")
    parser.add_argument("--from-store", action="store_true", help="Build digest/scorecard from existing SQLite metrics without re-fetching Langfuse")
    parser.add_argument("--dry-run", action="store_true", help="Print formatted Telegram message without sending (also honored via DRY_RUN=1)")
    parser.add_argument("--no-cooldown", action="store_true", help="Ignore alert cooldown window (for testing)")
    args = parser.parse_args()

    dry_run = args.dry_run or os.getenv("DRY_RUN", "").strip().lower() in {"1", "true", "yes"}

    store = MetricsStore(DB_PATH)
    thresholds = AlertThresholds.from_env()
    now_ist = datetime.now(IST)

    # Determine target IST hour window
    if args.date is not None and args.hour is not None:
        win_start_ist = datetime.strptime(args.date, "%Y-%m-%d").replace(hour=args.hour, tzinfo=IST)
        win_end_ist = win_start_ist + timedelta(hours=1)
    elif args.mode == "eod":
        target_day = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=IST) if args.date else now_ist
        win_start_ist = target_day.replace(hour=20, minute=0, second=0, microsecond=0)
        win_end_ist = win_start_ist + timedelta(hours=1)
    elif args.mode == "alerts":
        # Rolling last 60 minutes (buckets into current hour for comparison)
        win_end_ist = now_ist
        win_start_ist = now_ist - timedelta(minutes=60)
    else:
        # Last completed full hour
        end_hr = now_ist.replace(minute=0, second=0, microsecond=0)
        win_start_ist = end_hr - timedelta(hours=1)
        win_end_ist = end_hr

    dt = win_start_ist.strftime("%Y-%m-%d")
    hr = win_start_ist.hour
    langfuse_host = ""

    if args.mode == "replay" or args.from_store:
        summary = store.get_hour_summary(dt, hr)
        if not summary:
            print(f"[ERROR] No seeded/stored data in {DB_PATH} for {dt} hour {hr:02d}. Run scripts/seed_alert_history.py first.", file=sys.stderr)
            return 1
        circles = store.get_hour_circles(dt, hr)
        models = store.get_hour_models(dt, hr)
        try:
            langfuse_host = AppConfig.from_env(ENV_FILE, require_langfuse=False).base_url
        except Exception:
            langfuse_host = ""
    else:
        cfg = AppConfig.from_env(ENV_FILE, require_langfuse=True)
        langfuse_host = cfg.base_url
        # For EOD, automatically backfill any missing active hours (09–19 IST) if laptop slept earlier
        if args.mode == "eod":
            for back_hr in range(thresholds.active_start_hour_ist, hr):
                if store.get_hour_summary(dt, back_hr) is None:
                    bs = win_start_ist.replace(hour=back_hr)
                    be = bs + timedelta(hours=1)
                    print(f"[EOD Backfill] Fetching missing hour {dt} {back_hr:02d}:00–{back_hr+1:02d}:00 IST...", flush=True)
                    b_obs, b_sc = fetch_langfuse_window(
                        cfg,
                        (bs - timedelta(minutes=5)).astimezone(timezone.utc),
                        (be + timedelta(minutes=5)).astimezone(timezone.utc),
                    )
                    b_sum, b_circ, b_mod = analyze_window(b_obs, b_sc, bs, be)
                    store.upsert_hour(b_sum, b_circ, b_mod)
        # Pull with 5-min overlap on each side so straddling spans aren't clipped
        fetch_start = (win_start_ist - timedelta(minutes=5)).astimezone(timezone.utc)
        fetch_end = (win_end_ist + timedelta(minutes=5)).astimezone(timezone.utc)
        print(f"[Langfuse] Fetching {win_start_ist.strftime('%Y-%m-%d %H:%M')}–{win_end_ist.strftime('%H:%M IST')}...", flush=True)
        obs, scores = fetch_langfuse_window(cfg, fetch_start, fetch_end)
        print(f"[Langfuse] Fetched {len(obs):,} observations, {len(scores):,} scores", flush=True)
        summary, circles, models = analyze_window(obs, scores, win_start_ist, win_end_ist)
        if args.mode in ("digest", "scorecard", "eod"):
            store.upsert_hour(summary, circles, models)

    # Skip noisy 0-call digest before calling starts (e.g. 08:00–09:00 IST)
    if args.mode in ("digest", "scorecard") and summary["all_connected"] == 0 and hr < thresholds.active_start_hour_ist:
        print(f"[SKIP] {dt} {hr:02d}:00–{hr+1:02d}:00 IST had 0 calls (pre-dialer window).")
        return 0

    alerts = evaluate_alerts(summary, circles, thresholds, langfuse_host=langfuse_host)

    # Filter alerts by cooldown when running live alert checks
    fresh_alerts = []
    for a in alerts:
        if args.no_cooldown or dry_run or args.mode == "replay" or not store.recently_alerted(a["key"], thresholds.cooldown_minutes):
            fresh_alerts.append(a)

    messages_to_send: list[tuple[str, str, bool]] = []  # (target_kind, html_text, silent)
    if args.mode in ("digest", "eod", "replay"):
        # Leadership hourly update is sent cleanly on its own (technical alerts stay decoupled via get_tech_alert_metrics)
        digest_html = format_hourly_digest(store, summary, circles, models, alerts, is_eod=(args.mode == "eod"))
        messages_to_send.append(("digest", digest_html, False))
    elif args.mode == "scorecard":
        scorecard_html = format_executive_scorecard(store, summary, circles, models)
        messages_to_send.append(("scorecard", scorecard_html, False))
    elif fresh_alerts and args.mode == "alerts":
        win_lbl = f"{win_start_ist.strftime('%H:%M')}–{win_end_ist.strftime('%H:%M IST')}"
        alert_html = format_alert_message(dt, hr, fresh_alerts, window_label=win_lbl)
        messages_to_send.append(("alert", alert_html, False))

    if not messages_to_send:
        print(f"[OK] {dt} {hr:02d}:00 IST — No alerts triggered (calls={summary['all_connected']}).")
        return 0

    if dry_run:
        for kind, msg, _ in messages_to_send:
            print(f"\n================ DRY-RUN TELEGRAM ({kind.upper()}) ================")
            print(_strip_html(msg))
            print("==================================================================")
        return 0

    tg_cfg = TelegramConfig.from_env(ENV_FILE, require_chat_id=True)
    tg = TelegramClient(tg_cfg)
    had_error = False
    for kind, msg, silent in messages_to_send:
        if kind == "alert":
            chat_ids = tg_cfg.alerts_chat_ids
            env_key = "TELEGRAM_ALERTS_CHAT_ID"
        elif kind == "scorecard":
            chat_ids = tg_cfg.scorecard_chat_ids
            env_key = "TELEGRAM_SCORECARD_CHAT_ID"
        else:
            chat_ids = tg_cfg.digest_chat_ids
            env_key = "TELEGRAM_CHAT_ID"
        if not chat_ids:
            print(f"[SKIP] Telegram {kind} not sent — {env_key} has no selected chat IDs.")
            continue
        sent_any = False
        for chat_id in chat_ids:
            try:
                tg.send_html(msg, chat_id=chat_id, disable_notification=silent)
                print(f"[SENT] Telegram {kind} -> chat_id={chat_id} ({len(msg)} chars)")
                sent_any = True
            except Exception as exc:
                had_error = True
                print(f"[ERROR] Telegram {kind} -> chat_id={chat_id} failed: {exc}", file=sys.stderr)
        if sent_any and kind == "alert" and args.mode != "replay":
            for a in fresh_alerts:
                store.record_alert(a["key"], a["severity"], dt, hr, a["title"])

    return 1 if had_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
