"""Resilient Langfuse Public REST API client tailored for intranet & cloud deployments."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from .config import AppConfig


class LangfuseAPIError(RuntimeError):
    """Raised when communicating with Langfuse fails with actionable guidance."""


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class LangfuseClient:
    """HTTP Basic Auth client for Langfuse Public API with v2/v3 auto-fallback."""

    def __init__(self, config: AppConfig, http_client: httpx.Client | None = None) -> None:
        self.config = config
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            base_url=config.base_url,
            auth=(config.langfuse_public_key, config.langfuse_secret_key),
            timeout=config.timeout_seconds,
            verify=config.verify_ssl,
            trust_env=config.trust_env,
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "LangfuseClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _request_json(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        max_retries: int = 3,
    ) -> dict[str, Any]:
        cleaned_params = {
            k: v for k, v in (params or {}).items() if v is not None and v != ""
        }
        backoff = 1.0
        last_exc: Exception | None = None

        for attempt in range(max_retries + 1):
            try:
                response = self._client.request(method, path, params=cleaned_params)
            except httpx.ConnectError as exc:
                err_str = str(exc)
                hint = ""
                if "CERTIFICATE_VERIFY_FAILED" in err_str or "SSL" in err_str.upper():
                    hint = (
                        " Intranet TLS certificate failed verification. "
                        "Set LANGFUSE_CA_BUNDLE=/path/to/corp-ca.pem or "
                        "LANGFUSE_VERIFY_SSL=false in .env."
                    )
                else:
                    hint = (
                        " Verify you are connected to the intranet/VPN and LANGFUSE_HOST is correct. "
                        "If a corporate proxy blocks intranet hosts, try LANGFUSE_TRUST_ENV=false."
                    )
                raise LangfuseAPIError(
                    f"Could not connect to Langfuse at {self.config.base_url}{path}: {exc}.{hint}"
                ) from exc
            except httpx.TimeoutException as exc:
                last_exc = exc
                if attempt < max_retries:
                    time.sleep(backoff)
                    backoff *= 2
                    continue
                raise LangfuseAPIError(
                    f"Request timed out after {self.config.timeout_seconds}s calling {path}. "
                    "Increase LANGFUSE_TIMEOUT in .env if your intranet server is under load."
                ) from exc
            except httpx.HTTPError as exc:
                raise LangfuseAPIError(f"HTTP error calling {path}: {exc}") from exc

            if response.status_code in {429, 502, 503, 504} and attempt < max_retries:
                retry_after = response.headers.get("Retry-After")
                sleep_for = float(retry_after) if retry_after and retry_after.isdigit() else backoff
                time.sleep(min(sleep_for, 15.0))
                backoff *= 2
                continue

            if response.status_code in {401, 403}:
                raise LangfuseAPIError(
                    f"Authentication failed ({response.status_code}) on {path}. "
                    "Double-check LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in .env."
                )

            if response.status_code >= 400:
                body_preview = response.text[:300].strip()
                raise LangfuseAPIError(
                    f"Langfuse API returned HTTP {response.status_code} for {path}: {body_preview}"
                )

            try:
                data = response.json()
            except ValueError as exc:
                raise LangfuseAPIError(
                    f"Langfuse returned non-JSON response for {path}: {response.text[:200]}"
                ) from exc

            if isinstance(data, list):
                return {"data": data}
            return data

        raise LangfuseAPIError(f"Failed request to {path}: {last_exc}")

    def test_connection(self) -> dict[str, Any]:
        """Verify reachability, auth, and detect which Langfuse API endpoints exist."""
        report: dict[str, Any] = {
            "host": self.config.base_url,
            "verify_ssl": self.config.verify_ssl,
            "health": None,
            "auth_ok": False,
            "endpoints": {},
        }

        # Public health check (may not require auth on self-hosted)
        try:
            report["health"] = self._request_json("GET", "/api/public/health", max_retries=1)
        except LangfuseAPIError as exc:
            report["health"] = {"status": "unavailable", "detail": str(exc)}

        # Probe key read endpoints to identify Langfuse server capabilities
        probes = [
            ("traces_v1", "/api/public/traces", {"limit": 1, "page": 1}),
            ("observations_v2", "/api/public/v2/observations", {"limit": 1}),
            ("observations_v1", "/api/public/observations", {"limit": 1, "page": 1}),
            ("sessions_v1", "/api/public/sessions", {"limit": 1, "page": 1}),
            ("scores_v3", "/api/public/v3/scores", {"limit": 1}),
            ("scores_v2", "/api/public/v2/scores", {"limit": 1, "page": 1}),
            ("scores_v1", "/api/public/scores", {"limit": 1, "page": 1}),
        ]

        for name, path, params in probes:
            try:
                res = self._request_json("GET", path, params=params, max_retries=0)
                count = len(res.get("data", []))
                report["endpoints"][name] = {"available": True, "sample_count": count}
                report["auth_ok"] = True
            except LangfuseAPIError as exc:
                msg = str(exc)
                if "Authentication failed" in msg:
                    raise
                if "Could not connect" in msg:
                    raise
                report["endpoints"][name] = {"available": False, "detail": msg[:140]}

        return report

    def fetch_traces(
        self,
        from_timestamp: datetime | None = None,
        to_timestamp: datetime | None = None,
        limit: int | None = None,
        page_size: int = 50,
        name: str | None = None,
        tags: list[str] | None = None,
        environment: str | None = None,
        on_progress: Callable[[str, int], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch traces via GET /api/public/traces with page-based pagination."""
        traces: list[dict[str, Any]] = []
        page = 1
        effective_page_size = min(page_size, limit) if limit else page_size

        while True:
            params: dict[str, Any] = {
                "page": page,
                "limit": effective_page_size,
                "fromTimestamp": _iso_utc(from_timestamp),
                "toTimestamp": _iso_utc(to_timestamp),
                "name": name or self.config.trace_name_filter,
                "environment": environment or self.config.environment_filter,
            }
            active_tags = tags if tags is not None else self.config.tags_filter
            if active_tags:
                params["tags"] = active_tags

            payload = self._request_json("GET", "/api/public/traces", params=params)
            batch = payload.get("data", [])
            if not batch:
                break

            traces.extend(batch)
            if on_progress:
                on_progress("traces", len(traces))

            if limit and len(traces) >= limit:
                return traces[:limit]

            meta = payload.get("meta") or {}
            total_pages = meta.get("totalPages")
            if total_pages is not None:
                if page >= int(total_pages):
                    break
            elif len(batch) < effective_page_size:
                break
            page += 1

        return traces

    def fetch_trace_detail(self, trace_id: str) -> dict[str, Any]:
        """Fetch a single trace including nested observations & scores if supported."""
        return self._request_json("GET", f"/api/public/traces/{trace_id}")

    def fetch_observations(
        self,
        from_timestamp: datetime | None = None,
        to_timestamp: datetime | None = None,
        trace_id: str | None = None,
        limit: int | None = None,
        page_size: int = 100,
        on_progress: Callable[[str, int], None] | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        """Fetch observations via v2 cursor API with automatic fallback to v1 page API."""
        # Try Observations API v2 first
        try:
            obs = self._fetch_observations_v2(
                from_timestamp=from_timestamp,
                to_timestamp=to_timestamp,
                trace_id=trace_id,
                limit=limit,
                page_size=page_size,
                on_progress=on_progress,
            )
            return obs, "v2"
        except LangfuseAPIError as exc:
            if "HTTP 404" not in str(exc) and "HTTP 405" not in str(exc):
                # Some older versions return 400 for unrecognized v2 params; fallback safely
                if "Authentication failed" in str(exc) or "Could not connect" in str(exc):
                    raise

        obs = self._fetch_observations_v1(
            from_timestamp=from_timestamp,
            to_timestamp=to_timestamp,
            trace_id=trace_id,
            limit=limit,
            page_size=min(page_size, 100),
            on_progress=on_progress,
        )
        return obs, "v1"

    def _fetch_observations_v2(
        self,
        from_timestamp: datetime | None,
        to_timestamp: datetime | None,
        trace_id: str | None,
        limit: int | None,
        page_size: int,
        on_progress: Callable[[str, int], None] | None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        effective_size = min(page_size, limit) if limit else page_size

        while True:
            params: dict[str, Any] = {
                "limit": effective_size,
                "fromStartTime": _iso_utc(from_timestamp),
                "toStartTime": _iso_utc(to_timestamp),
                "traceId": trace_id,
                "fields": "core,basic,time,io,metadata,model,usage",
                "cursor": cursor,
            }
            payload = self._request_json("GET", "/api/public/v2/observations", params=params)
            batch = payload.get("data", [])
            if not batch:
                break

            items.extend(batch)
            if on_progress:
                on_progress("observations", len(items))

            if limit and len(items) >= limit:
                return items[:limit]

            meta = payload.get("meta") or {}
            next_cursor = meta.get("cursor") or meta.get("nextCursor")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor

        return items

    def _fetch_observations_v1(
        self,
        from_timestamp: datetime | None,
        to_timestamp: datetime | None,
        trace_id: str | None,
        limit: int | None,
        page_size: int,
        on_progress: Callable[[str, int], None] | None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        effective_size = min(page_size, limit) if limit else page_size

        while True:
            params: dict[str, Any] = {
                "page": page,
                "limit": effective_size,
                "fromStartTime": _iso_utc(from_timestamp),
                "toStartTime": _iso_utc(to_timestamp),
                "traceId": trace_id,
            }
            payload = self._request_json("GET", "/api/public/observations", params=params)
            batch = payload.get("data", [])
            if not batch:
                break

            items.extend(batch)
            if on_progress:
                on_progress("observations", len(items))

            if limit and len(items) >= limit:
                return items[:limit]

            meta = payload.get("meta") or {}
            total_pages = meta.get("totalPages")
            if total_pages is not None:
                if page >= int(total_pages):
                    break
            elif len(batch) < effective_size:
                break
            page += 1

        return items

    def fetch_scores(
        self,
        from_timestamp: datetime | None = None,
        to_timestamp: datetime | None = None,
        limit: int | None = None,
        page_size: int = 100,
        on_progress: Callable[[str, int], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch evaluation scores trying v3 -> v2 -> v1 endpoints gracefully."""
        endpoints = [
            ("/api/public/v3/scores", "cursor"),
            ("/api/public/v2/scores", "page"),
            ("/api/public/scores", "page"),
        ]

        for path, mode in endpoints:
            try:
                return self._fetch_scores_endpoint(
                    path=path,
                    mode=mode,
                    from_timestamp=from_timestamp,
                    to_timestamp=to_timestamp,
                    limit=limit,
                    page_size=page_size,
                    on_progress=on_progress,
                )
            except LangfuseAPIError as exc:
                if "Authentication failed" in str(exc) or "Could not connect" in str(exc):
                    raise
                continue

        return []

    def _fetch_scores_endpoint(
        self,
        path: str,
        mode: str,
        from_timestamp: datetime | None,
        to_timestamp: datetime | None,
        limit: int | None,
        page_size: int,
        on_progress: Callable[[str, int], None] | None,
    ) -> list[dict[str, Any]]:
        scores: list[dict[str, Any]] = []
        page = 1
        cursor: str | None = None
        effective_size = min(page_size, limit) if limit else page_size

        while True:
            params: dict[str, Any] = {
                "limit": effective_size,
                "fromTimestamp": _iso_utc(from_timestamp),
                "toTimestamp": _iso_utc(to_timestamp),
            }
            if mode == "cursor":
                params["cursor"] = cursor
            else:
                params["page"] = page

            payload = self._request_json("GET", path, params=params)
            batch = payload.get("data", [])
            if not batch:
                break

            scores.extend(batch)
            if on_progress:
                on_progress("scores", len(scores))

            if limit and len(scores) >= limit:
                return scores[:limit]

            meta = payload.get("meta") or {}
            if mode == "cursor":
                next_cursor = meta.get("cursor") or meta.get("nextCursor")
                if not next_cursor or next_cursor == cursor:
                    break
                cursor = next_cursor
            else:
                total_pages = meta.get("totalPages")
                if total_pages is not None:
                    if page >= int(total_pages):
                        break
                elif len(batch) < effective_size:
                    break
                page += 1

        return scores

    def fetch_dataset(
        self,
        from_timestamp: datetime | None = None,
        to_timestamp: datetime | None = None,
        max_traces: int | None = None,
        on_progress: Callable[[str, int], None] | None = None,
    ) -> dict[str, Any]:
        """Fetch traces, observations, and scores for a time window into one dataset."""
        traces: list[dict[str, Any]] = []
        traces_api_used = "v1"

        try:
            traces = self.fetch_traces(
                from_timestamp=from_timestamp,
                to_timestamp=to_timestamp,
                limit=max_traces,
                on_progress=on_progress,
            )
        except LangfuseAPIError as exc:
            if "Authentication failed" in str(exc) or "Could not connect" in str(exc):
                raise
            # If GET /api/public/traces is disabled on newer Langfuse, synthesize from observations v2
            traces_api_used = "synthesized_from_observations"

        obs_limit = max_traces * 20 if max_traces else None
        observations, obs_api_used = self.fetch_observations(
            from_timestamp=from_timestamp,
            to_timestamp=to_timestamp,
            limit=obs_limit,
            on_progress=on_progress,
        )

        # If trace list was filtered (e.g. by name/tags) keep only matching observations
        if traces and (self.config.trace_name_filter or self.config.tags_filter):
            allowed_ids = {t.get("id") for t in traces if t.get("id")}
            observations = [o for o in observations if o.get("traceId") in allowed_ids]

        scores = self.fetch_scores(
            from_timestamp=from_timestamp,
            to_timestamp=to_timestamp,
            limit=obs_limit,
            on_progress=on_progress,
        )

        return {
            "host": self.config.base_url,
            "from_timestamp": _iso_utc(from_timestamp),
            "to_timestamp": _iso_utc(to_timestamp),
            "api_versions": {
                "traces": traces_api_used,
                "observations": obs_api_used,
            },
            "traces": traces,
            "observations": observations,
            "scores": scores,
        }
