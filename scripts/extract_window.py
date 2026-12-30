"""Full-pagination, resumable Langfuse v4 extractor for an IST time window.

Fetches all observations (/api/public/v2/observations) and scores (/api/public/v3/scores)
with full cursor pagination, retry/backoff, and page-level checkpointing so transient
VPN/intranet blips never lose progress.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from voice_insights.config import AppConfig

IST = timezone(timedelta(hours=5, minutes=30))

# Duplicate prompt blobs inside every middleware observation metadata bloat JSON by ~30x
PROMPT_META_KEYS = {"system_prompt_override_raw", "system_prompt_override"}


def _slim_observation(obs: dict[str, Any]) -> dict[str, Any]:
    meta = obs.get("metadata")
    if isinstance(meta, dict) and any(k in meta for k in PROMPT_META_KEYS):
        obs = dict(obs)
        obs["metadata"] = {k: v for k, v in meta.items() if k not in PROMPT_META_KEYS}
    return obs


def request_with_retry(
    client: httpx.Client,
    path: str,
    params: dict[str, Any],
    max_retries: int = 8,
) -> dict[str, Any]:
    backoff = 2.0
    last_err: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = client.get(path, params=params)
            if resp.status_code in {429, 500, 502, 503, 504}:
                if attempt < max_retries:
                    retry_after = resp.headers.get("Retry-After")
                    wait = float(retry_after) if retry_after and retry_after.isdigit() else backoff
                    time.sleep(min(wait, 20.0))
                    backoff *= 1.6
                    continue
            resp.raise_for_status()
            return resp.json()
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
            last_err = exc
            if attempt < max_retries:
                print(f"  [retry {attempt + 1}/{max_retries}] {path}: {exc}", file=sys.stderr, flush=True)
                time.sleep(min(backoff, 20.0))
                backoff *= 1.6
                continue
            raise
    raise RuntimeError(f"Failed request to {path}: {last_err}")


def fetch_paginated_jsonl(
    client: httpx.Client,
    path: str,
    base_params: dict[str, Any],
    out_jsonl: Path,
    state_file: Path,
    label: str,
    transform=None,
) -> int:
    cursor: str | None = None
    page = 0
    total = 0
    seen_ids: set[str] = set()

    if state_file.exists() and out_jsonl.exists():
        state = json.loads(state_file.read_text(encoding="utf-8"))
        if state.get("done"):
            print(f"  [{label}] already complete ({state.get('total')} rows)", flush=True)
            return int(state.get("total", 0))
        cursor = state.get("cursor")
        page = int(state.get("page", 0))
        with out_jsonl.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    rec = json.loads(line)
                    if rec.get("id"):
                        seen_ids.add(rec["id"])
                    total += 1
        print(f"  [{label}] resuming from page={page} total={total}", flush=True)

    mode = "a" if total > 0 else "w"
    t0 = time.time()
    with out_jsonl.open(mode, encoding="utf-8") as out_f:
        while True:
            page += 1
            params = dict(base_params)
            if cursor:
                params["cursor"] = cursor

            payload = request_with_retry(client, path, params)
            batch = payload.get("data", [])
            if not batch:
                state_file.write_text(json.dumps({"done": True, "page": page, "total": total}), encoding="utf-8")
                break

            written = 0
            for item in batch:
                oid = item.get("id")
                if oid and oid in seen_ids:
                    continue
                if oid:
                    seen_ids.add(oid)
                if transform:
                    item = transform(item)
                out_f.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
                total += 1
                written += 1
            out_f.flush()

            next_cursor = (payload.get("meta") or {}).get("cursor")
            done = (not next_cursor) or (next_cursor == cursor)
            state_file.write_text(
                json.dumps({"done": done, "cursor": next_cursor, "page": page, "total": total}),
                encoding="utf-8",
            )

            if page == 1 or page % 5 == 0 or done:
                elapsed = time.time() - t0
                print(
                    f"  [{label}] page={page} total={total:,} (+{written}) elapsed={elapsed:.1f}s",
                    flush=True,
                )

            if done:
                break
            cursor = next_cursor

    print(f"  [{label}] COMPLETE pages={page} total={total:,}", flush=True)
    return total


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract full paginated Langfuse v4 logs for an IST window.")
    parser.add_argument("--env-file", default="/Users/B0049593/voice-bot-langfuse-insights/.env")
    parser.add_argument("--date", default="2026-12-29", help="Date in IST YYYY-MM-DD")
    parser.add_argument("--start-hour-ist", type=int, default=9)
    parser.add_argument("--end-hour-ist", type=int, default=11)
    parser.add_argument("--out-dir", default="/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_0900-1100")
    args = parser.parse_args()

    cfg = AppConfig.from_env(args.env_file)
    d = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=IST)
    win_start_ist = d.replace(hour=args.start_hour_ist, minute=0, second=0)
    win_end_ist = d.replace(hour=args.end_hour_ist, minute=0, second=0)

    fetch_start_utc = (win_start_ist - timedelta(minutes=2)).astimezone(timezone.utc)
    fetch_end_utc = (win_end_ist + timedelta(minutes=4)).astimezone(timezone.utc)

    start_iso = fetch_start_utc.isoformat().replace("+00:00", "Z")
    end_iso = fetch_end_utc.isoformat().replace("+00:00", "Z")

    print(f"Window IST: {win_start_ist.isoformat()} -> {win_end_ist.isoformat()}", flush=True)
    print(f"Fetch UTC (buffered): {start_iso} -> {end_iso}", flush=True)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with httpx.Client(
        base_url=cfg.base_url,
        auth=(cfg.langfuse_public_key, cfg.langfuse_secret_key),
        verify=cfg.verify_ssl,
        trust_env=cfg.trust_env,
        timeout=httpx.Timeout(connect=30.0, read=60.0, write=30.0, pool=30.0),
    ) as client:
        proj = request_with_retry(client, "/api/public/projects", {})
        print("Project:", proj.get("data"), flush=True)

        obs_total = fetch_paginated_jsonl(
            client=client,
            path="/api/public/v2/observations",
            base_params={
                "limit": 100,
                "fromStartTime": start_iso,
                "toStartTime": end_iso,
                "fields": "core,basic,time,io,metadata,model,usage",
            },
            out_jsonl=out_dir / "raw_observations.jsonl",
            state_file=out_dir / "obs_state.json",
            label="observations",
            transform=_slim_observation,
        )

        scores_total = fetch_paginated_jsonl(
            client=client,
            path="/api/public/v3/scores",
            base_params={
                "limit": 100,
                "fromTimestamp": start_iso,
                "toTimestamp": end_iso,
            },
            out_jsonl=out_dir / "raw_scores.jsonl",
            state_file=out_dir / "scores_state.json",
            label="scores",
        )

    # Build quick summary
    obs_types: Counter[str] = Counter()
    obs_models: Counter[str] = Counter()
    sessions: set[str] = set()
    traces: set[str] = set()
    with (out_dir / "raw_observations.jsonl").open("r", encoding="utf-8") as f:
        for line in f:
            o = json.loads(line)
            obs_types[str(o.get("type") or "")] += 1
            if o.get("model"):
                obs_models[str(o["model"])] += 1
            if o.get("sessionId"):
                sessions.add(str(o["sessionId"]))
            if o.get("traceId"):
                traces.add(str(o["traceId"]))

    meta_summary = {
        "extracted_at_utc": datetime.now(timezone.utc).isoformat(),
        "window_ist_start": win_start_ist.isoformat(),
        "window_ist_end": win_end_ist.isoformat(),
        "fetch_utc_start": start_iso,
        "fetch_utc_end": end_iso,
        "projects": proj.get("data", []),
        "total_observations": obs_total,
        "total_scores": scores_total,
        "unique_sessions": len(sessions),
        "unique_traces": len(traces),
        "obs_types": dict(obs_types),
        "obs_models": dict(obs_models),
    }
    (out_dir / "extraction_meta.json").write_text(json.dumps(meta_summary, indent=2), encoding="utf-8")
    print(json.dumps(meta_summary, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
