"""Interactive helper to verify Telegram reachability, validate bot token, discover chat IDs, and send a test ping."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voice_insights.alerting.telegram import TelegramClient, TelegramConfig

ENV_FILE = ROOT / ".env"


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Telegram bot token & auto-discover chat IDs")
    parser.add_argument("--send-test", action="store_true", help="Send a test message to TELEGRAM_CHAT_ID")
    args = parser.parse_args()

    try:
        cfg = TelegramConfig.from_env(ENV_FILE, require_chat_id=False)
    except ValueError as exc:
        print(f"[CONFIG ERROR] {exc}")
        print(f"Add TELEGRAM_BOT_TOKEN=<your_token> to {ENV_FILE} and re-run.")
        return 1

    tg = TelegramClient(cfg)
    try:
        me = tg.get_me()
    except Exception as exc:
        print(f"[NETWORK / AUTH ERROR] Could not reach Telegram API ({cfg.api_base}): {exc}")
        return 1

    bot = me.get("result", {})
    print(f"[OK] Connected to Telegram Bot: @{bot.get('username')} (name={bot.get('first_name')}, id={bot.get('id')})")

    chats = tg.discover_chats()
    if chats:
        print("\n[DISCOVERED CHATS] Copy one of these into TELEGRAM_CHAT_ID in .env:")
        for c in chats:
            print(f"  chat_id={c['chat_id']:<16s} | type={c['type']:<10s} | title={c['title']} (@{c['username']})")
    else:
        print("\n[INFO] No recent chats found in getUpdates yet.")
        print("       -> Open Telegram, search for your bot, send it 'hi' (or add it to a group and send a message), then re-run this script.")

    if args.send_test:
        targets = list(dict.fromkeys([*cfg.digest_chat_ids, *cfg.alerts_chat_ids]))
        if not targets:
            print("\n[ERROR] TELEGRAM_CHAT_ID is blank in .env. Set it first and re-run with --send-test.")
            return 1
        print(f"\n[CONFIG] digest_chat_ids={cfg.digest_chat_ids} | alerts_chat_ids={cfg.alerts_chat_ids}")
        for cid in targets:
            tg.send_html(
                "✅ <b>Test Alert Connected!</b>\nYour Airtel Wi-Fi Voice Bot Langfuse Monitor can now deliver hourly digests &amp; P0 alerts to this chat.",
                chat_id=cid,
            )
            print(f"[SENT] Test message delivered to chat_id={cid}!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
