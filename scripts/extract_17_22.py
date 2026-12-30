"""Fetch 16:58–21:30 IST chunks in parallel and merge with 00:00–17:00 IST into 2026-12-29_full_day."""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, "/Users/B0049593/voice-bot-langfuse-insights/src")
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


def fetch_chunk(cfg: AppConfig, label: str, start_iso: str, end_iso: str, chunks_dir: Path) -> tuple[str, int, int, Path, Path]:
    obs_chunk = chunks_dir / f"obs_{label}.jsonl"
    sc_chunk = chunks_dir / f"scores_{label}.jsonl"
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
            f"obs:{label}",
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
            f"scores:{label}",
        )
    print(f"[DONE {label}] obs={oc:,}, scores={sc:,}", flush=True)
    return label, oc, sc, obs_chunk, sc_chunk


def main() -> int:
    cfg = AppConfig.from_env("/Users/B0049593/voice-bot-langfuse-insights/.env")
    prev_dir = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_till_1700")
    out_dir = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_full_day")
    chunks_dir = out_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)

    # 16:58–21:30 IST = 11:28–16:00 UTC
    windows = [
        ("1658_1801", "2026-12-29T11:28:00Z", "2026-12-29T12:31:00Z"),
        ("1800_1901", "2026-12-29T12:30:00Z", "2026-12-29T13:31:00Z"),
        ("1900_2001", "2026-12-29T13:30:00Z", "2026-12-29T14:31:00Z"),
        ("2000_2101", "2026-12-29T14:30:00Z", "2026-12-29T15:31:00Z"),
        ("2100_2130", "2026-12-29T15:30:00Z", "2026-12-29T16:00:00Z"),
    ]

    obs_chunks: list[Path] = []
    sc_chunks: list[Path] = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(fetch_chunk, cfg, lbl, s, e, chunks_dir) for lbl, s, e in windows]
        results = [f.result() for f in as_completed(futs)]
    results.sort(key=lambda x: x[0])
    for _, _, _, oc_p, sc_p in results:
        obs_chunks.append(oc_p)
        sc_chunks.append(sc_p)

    # Merge 00:00–17:00 IST + 16:58–21:30 IST deduplicated by ID
    seen_obs: set[str] = set()
    obs_total = 0
    sessions: set[str] = set()
    models: Counter[str] = Counter()
    max_start_utc = ""
    with (out_dir / "raw_observations.jsonl").open("w", encoding="utf-8") as out_f:
        for src in [prev_dir / "raw_observations.jsonl", *obs_chunks]:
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
                    st = o.get("startTime") or ""
                    if st > max_start_utc:
                        max_start_utc = st

    seen_sc: set[str] = set()
    sc_total = 0
    with (out_dir / "raw_scores.jsonl").open("w", encoding="utf-8") as out_f:
        for src in [prev_dir / "raw_scores.jsonl", *sc_chunks]:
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
        "extracted_at_ist": datetime.now(IST).isoformat(),
        "elapsed_sec": round(time.time() - t0, 1),
        "window_ist": "2026-12-29 00:00:00 IST to 21:30:00 IST (Full Day)",
        "last_observation_start_utc": max_start_utc,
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
