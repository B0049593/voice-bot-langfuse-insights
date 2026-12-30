"""Environment configuration loading for intranet/self-hosted or cloud Langfuse."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Union

from dotenv import load_dotenv


def _parse_bool(value: str | None, default: bool = True) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def _parse_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass
class AppConfig:
    """Validated runtime settings loaded from .env and environment variables."""

    langfuse_host: str
    langfuse_public_key: str
    langfuse_secret_key: str
    verify_ssl: Union[bool, str] = True
    timeout_seconds: float = 30.0
    trust_env: bool = True
    call_group_by: str = "auto"  # auto | session | trace
    trace_name_filter: str | None = None
    tags_filter: list[str] = field(default_factory=list)
    environment_filter: str | None = None

    # Optional OpenAI-compatible LLM config (supports intranet gateways too)
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_verify_ssl: Union[bool, str] = True

    data_dir: Path = field(default_factory=lambda: Path("data"))
    reports_dir: Path = field(default_factory=lambda: Path("reports"))

    @property
    def base_url(self) -> str:
        return self.langfuse_host.rstrip("/")

    @property
    def has_llm_config(self) -> bool:
        return bool(self.llm_api_key)

    @classmethod
    def from_env(cls, env_file: str | Path | None = None, require_langfuse: bool = True) -> "AppConfig":
        """Load configuration from .env file and OS environment."""
        if env_file:
            load_dotenv(dotenv_path=env_file, override=False)
        else:
            load_dotenv(override=False)

        host = (
            os.getenv("LANGFUSE_HOST")
            or os.getenv("LANGFUSE_BASE_URL")
            or ""
        ).strip()
        public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
        secret_key = os.getenv("LANGFUSE_SECRET_KEY", "").strip()

        if require_langfuse:
            missing = []
            if not host:
                missing.append("LANGFUSE_HOST (or LANGFUSE_BASE_URL)")
            if not public_key:
                missing.append("LANGFUSE_PUBLIC_KEY")
            if not secret_key:
                missing.append("LANGFUSE_SECRET_KEY")
            if missing:
                raise ValueError(
                    "Missing required Langfuse environment variable(s): "
                    + ", ".join(missing)
                    + ". Copy .env.example to .env and fill in your credentials."
                )

        ca_bundle = os.getenv("LANGFUSE_CA_BUNDLE", "").strip()
        verify_ssl: Union[bool, str] = ca_bundle if ca_bundle else _parse_bool(
            os.getenv("LANGFUSE_VERIFY_SSL"), default=True
        )

        llm_ca_bundle = os.getenv("LLM_CA_BUNDLE", "").strip()
        llm_verify_ssl: Union[bool, str] = (
            llm_ca_bundle
            if llm_ca_bundle
            else _parse_bool(os.getenv("LLM_VERIFY_SSL"), default=True)
        )

        timeout_raw = os.getenv("LANGFUSE_TIMEOUT", "30").strip()
        try:
            timeout = float(timeout_raw) if timeout_raw else 30.0
        except ValueError:
            timeout = 30.0

        group_by = os.getenv("CALL_GROUP_BY", "auto").strip().lower()
        if group_by not in {"auto", "session", "trace"}:
            group_by = "auto"

        llm_api_key = (
            os.getenv("LLM_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or ""
        ).strip() or None

        return cls(
            langfuse_host=host,
            langfuse_public_key=public_key,
            langfuse_secret_key=secret_key,
            verify_ssl=verify_ssl,
            timeout_seconds=timeout,
            trust_env=_parse_bool(os.getenv("LANGFUSE_TRUST_ENV"), default=True),
            call_group_by=group_by,
            trace_name_filter=os.getenv("LANGFUSE_TRACE_NAME", "").strip() or None,
            tags_filter=_parse_csv(os.getenv("LANGFUSE_TAGS")),
            environment_filter=os.getenv("LANGFUSE_ENVIRONMENT", "").strip() or None,
            llm_api_key=llm_api_key,
            llm_base_url=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/"),
            llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
            llm_verify_ssl=llm_verify_ssl,
        )
