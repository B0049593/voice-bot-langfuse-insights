"""Telegram Bot API client with HTML formatting, chunking, and chat-ID discovery."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

MAX_TELEGRAM_LEN = 4000


def _parse_bool(value: str | None, default: bool = True) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


@dataclass
class TelegramConfig:
    bot_token: str
    digest_chat_id: str
    alerts_chat_id: str
    api_base: str = "https://api.telegram.org"
    verify_ssl: bool = True
    trust_env: bool = True
    timeout_seconds: float = 20.0

    @classmethod
    def from_env(cls, env_file: str | Path | None = None, require_chat_id: bool = True) -> "TelegramConfig":
        if env_file:
            load_dotenv(dotenv_path=env_file, override=False)
        else:
            load_dotenv(override=False)

        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        digest_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        alerts_chat = os.getenv("TELEGRAM_ALERTS_CHAT_ID", "").strip() or digest_chat

        if not token:
            raise ValueError("Missing TELEGRAM_BOT_TOKEN in .env")
        if require_chat_id and not digest_chat:
            raise ValueError("Missing TELEGRAM_CHAT_ID in .env (run scripts/telegram_setup_check.py to discover it)")

        return cls(
            bot_token=token,
            digest_chat_id=digest_chat,
            alerts_chat_id=alerts_chat,
            api_base=os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/"),
            verify_ssl=_parse_bool(os.getenv("TELEGRAM_VERIFY_SSL"), default=True),
            trust_env=_parse_bool(os.getenv("TELEGRAM_TRUST_ENV"), default=True),
        )


def _split_chunks(text: str, limit: int = MAX_TELEGRAM_LEN) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in text.splitlines(keepends=True):
        if cur_len + len(line) > limit and cur:
            chunks.append("".join(cur).rstrip())
            cur = [line]
            cur_len = len(line)
        else:
            cur.append(line)
            cur_len += len(line)
    if cur:
        chunks.append("".join(cur).rstrip())
    return chunks


class TelegramClient:
    """Thin, dependency-free Telegram Bot API wrapper using httpx."""

    def __init__(self, cfg: TelegramConfig) -> None:
        self.cfg = cfg

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=f"{self.cfg.api_base}/bot{self.cfg.bot_token}",
            verify=self.cfg.verify_ssl,
            trust_env=self.cfg.trust_env,
            timeout=self.cfg.timeout_seconds,
        )

    def get_me(self) -> dict[str, Any]:
        with self._client() as client:
            resp = client.get("/getMe")
            resp.raise_for_status()
            return resp.json()

    def discover_chats(self) -> list[dict[str, Any]]:
        with self._client() as client:
            resp = client.get("/getUpdates", params={"limit": 50})
            resp.raise_for_status()
            data = resp.json()
        seen: dict[str, dict[str, Any]] = {}
        for upd in data.get("result", []):
            msg = upd.get("message") or upd.get("channel_post") or upd.get("my_chat_member", {}).get("chat")
            chat = msg.get("chat") if isinstance(msg, dict) and "chat" in msg else msg
            if isinstance(chat, dict) and chat.get("id") is not None:
                cid = str(chat["id"])
                seen[cid] = {
                    "chat_id": cid,
                    "type": chat.get("type", ""),
                    "title": chat.get("title") or " ".join(
                        p for p in (chat.get("first_name"), chat.get("last_name")) if p
                    ),
                    "username": chat.get("username", ""),
                }
        return list(seen.values())

    def send_html(
        self,
        text: str,
        chat_id: str | None = None,
        disable_notification: bool = False,
    ) -> list[dict[str, Any]]:
        target = chat_id or self.cfg.digest_chat_id
        results: list[dict[str, Any]] = []
        with self._client() as client:
            for chunk in _split_chunks(text):
                resp = client.post(
                    "/sendMessage",
                    json={
                        "chat_id": target,
                        "text": chunk,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                        "disable_notification": disable_notification,
                    },
                )
                resp.raise_for_status()
                results.append(resp.json())
        return results
