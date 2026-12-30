"""Fetch 15:58–17:01 IST chunk and merge with 00:00–16:00 IST into 2026-12-29_till_1700."""

from __future__ import annotations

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
PROMPT_META_KEYS = {"system_prompt_override_raw", "system_prompt_override"}


def _slim_observation(obs: dict[str, Any]) -> dict[str, Any]:
    meta = obs.get("metadata")
    if isinstance(meta, dict) and any(k in meta for k in PROMPT_META_KEYS):
        obs = dict(obs)
        obs["metadata"] = {k: v for k, v in meta.items() if k not in PROMPT_META_KEYS}
    return obs


def request_with_retry(client: httpx.Client, path: str, params: dict[str, Any], max_retries: int = 8) -> dict[str, Any]:
    backoff = 2.0
    for attempt in range(max_retries + 1):
        try:
            resp = client.get(path, params=params)
            if resp.status_code in {429, 500, 502, 503, 504} and attempt < max_retries:
                time.sleep(min(backoff, 20.0))
                backoff *= 1.6
                continue
            resp.raise_for_status()
            return resp.json()
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
            if attempt < max_retries:
                print(f"  [retry {attempt+1}/{max_retries}] {path}: {exc}", file=sys.stderr, flush=True)
                time.sleep(min(backoff, 20.0))
                backoff *= 1.6
                continue
            raise
    raise RuntimeError("unreachable")


def paginate(client: httpx.Client, path: str, base_params: dict[str, Any], out_file: Path, label: str, transform=None) -> int:
    cursor = None
    page = 0
    total = 0
    seen: set[str] = set()
    t0 = time.time()
    with out_file.open("w", encoding="utf-8") as f:
        while True:
            page += 1
            params = dict(base_params)
            if cursor:
                params["cursor"] = cursor
            payload = request_with_retry(client, path, params)
            batch = payload.get("data", [])
            if not batch:
                break
            for item in batch:
                oid = item.get("id")
                if oid and oid in seen:
                    continue
                if oid:
                    seen.add(oid)
                if transform:
                    item = transform(item)
                f.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
                total += 1
            f.flush()
            nxt = (payload.get("meta") or {}).get("cursor")
            if page % 25 == 0 or not nxt or nxt == cursor:
                print(f"  [{label}] page={page} total={total:,} elapsed={time.time()-t0:.1f}s", flush=True)
            if not nxt or nxt == cursor:
                break
            cursor = nxt
    return total


def main() -> int:
    cfg = AppConfig.from_env("/Users/B0049593/voice-bot-langfuse-insights/.env")
    prev_dir = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_till_1600")
    out_dir = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_till_1700")
    chunks_dir = out_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)

    # Fetch 15:58–17:01 IST (10:28–11:31 UTC)
    start_iso = "2026-12-29T10:28:00Z"
    end_iso = "2026-12-29T11:31:00Z"
    obs_chunk = chunks_dir / "obs_1600_1701.jsonl"
    sc_chunk = chunks_dir / "scores_1600_1701.jsonl"

    with httpx.Client(
        base_url=cfg.base_url,
        auth=(cfg.langfuse_public_key, cfg.langfuse_secret_key),
        verify=cfg.verify_ssl,
        trust_env=cfg.trust_env,
        timeout=httpx.Timeout(connect=30.0, read=60.0, write=30.0, pool=30.0),
    ) as client:
        oc = paginate(
            client,
            "/api/public/v2/observations",
            {
                "limit": 100,
                "fromStartTime": start_iso,
                "toStartTime": end_iso,
                "fields": "core,basic,time,io,metadata,model,usage",
            },
            obs_chunk,
            "obs:1600_1701",
            transform=_slim_observation,
        )
        sc = paginate(
            client,
            "/api/public/v3/scores",
            {
                "limit": 100,
                "fromTimestamp": start_iso,
                "toTimestamp": end_iso,
            },
            sc_chunk,
            "scores:1600_1701",
        )
    print(f"[DONE 16:00-17:00 IST] obs={oc:,}, scores={sc:,}", flush=True)

    # Merge with 00:00–16:00 IST cleanly deduplicated by ID
    seen_obs: set[str] = set()
    obs_total = 0
    sessions: set[str] = set()
    models: Counter[str] = Counter()
    with (out_dir / "raw_observations.jsonl").open("w", encoding="utf-8") as out_f:
        for src in (prev_dir / "raw_observations.jsonl", obs_chunk):
            with src.open("r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    o = json.loads(line)
                    oid = o.get("id")
                    if oid and oid in seen_obs:
                        continue
                    if oid:
                        seen_obs.add(oid)
                    out_f.write(json.dumps(o, ensure_ascii=False, default=str) + "\n")
                    obs_total += 1
                    if o.get("sessionId"):
                        sessions.add(str(o["sessionId"]))
                    if o.get("model"):
                        models[str(o["model"])] += 1

    seen_sc: set[str] = set()
    sc_total = 0
    with (out_dir / "raw_scores.jsonl").open("w", encoding="utf-8") as out_f:
        for src in (prev_dir / "raw_scores.jsonl", sc_chunk):
            with src.open("r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    s = json.loads(line)
                    sid = s.get("id")
                    if sid and sid in seen_sc:
                        continue
                    if sid:
                        seen_sc.add(sid)
                    out_f.write(json.dumps(s, ensure_ascii=False, default=str) + "\n")
                    sc_total += 1

    meta = {
        "extracted_at_utc": datetime.now(timezone.utc).isoformat(),
        "window_ist": "2026-12-29 00:00:00 IST to 17:00:00 IST",
        "total_observations": obs_total,
        "total_scores": sc_total,
        "unique_sessions_buffered": len(sessions),
        "obs_models": dict(models),
    }
    (out_dir / "extraction_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(json.dumps(meta, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
