"""Parallel, chunked, resumable Langfuse v4 extractor for 29-Dec-2026 00:00–16:00 IST.

Reuses already-downloaded 09:00–11:00 IST JSONL files, fetches remaining hourly/block
windows concurrently with retry/backoff and per-chunk checkpointing, then merges and
deduplicates all observations and scores by ID into one clean dataset directory.
"""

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

from voice_insights.config import AppConfig

IST = timezone(timedelta(hours=5, minutes=30))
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


def fetch_chunk(
    cfg: AppConfig,
    chunk_label: str,
    start_utc: datetime,
    end_utc: datetime,
    chunks_dir: Path,
) -> tuple[str, int, int]:
    start_iso = start_utc.isoformat().replace("+00:00", "Z")
    end_iso = end_utc.isoformat().replace("+00:00", "Z")

    obs_file = chunks_dir / f"obs_{chunk_label}.jsonl"
    obs_state = chunks_dir / f"obs_{chunk_label}.state.json"
    sc_file = chunks_dir / f"scores_{chunk_label}.jsonl"
    sc_state = chunks_dir / f"scores_{chunk_label}.state.json"

    with httpx.Client(
        base_url=cfg.base_url,
        auth=(cfg.langfuse_public_key, cfg.langfuse_secret_key),
        verify=cfg.verify_ssl,
        trust_env=cfg.trust_env,
        timeout=httpx.Timeout(connect=30.0, read=60.0, write=30.0, pool=30.0),
    ) as client:
        obs_cnt = _paginate(
            client,
            "/api/public/v2/observations",
            {
                "limit": 100,
                "fromStartTime": start_iso,
                "toStartTime": end_iso,
                "fields": "core,basic,time,io,metadata,model,usage",
            },
            obs_file,
            obs_state,
            f"obs:{chunk_label}",
            transform=_slim_observation,
        )
        sc_cnt = _paginate(
            client,
            "/api/public/v3/scores",
            {
                "limit": 100,
                "fromTimestamp": start_iso,
                "toTimestamp": end_iso,
            },
            sc_file,
            sc_state,
            f"scores:{chunk_label}",
        )
    return chunk_label, obs_cnt, sc_cnt


def _paginate(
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
        st = json.loads(state_file.read_text(encoding="utf-8"))
        if st.get("done"):
            print(f"  [{label}] cached ({st.get('total', 0):,} rows)", flush=True)
            return int(st.get("total", 0))
        cursor = st.get("cursor")
        page = int(st.get("page", 0))
        with out_jsonl.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    if r.get("id"):
                        seen_ids.add(r["id"])
                    total += 1
        print(f"  [{label}] resuming page={page} total={total:,}", flush=True)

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
            out_f.flush()
            next_cursor = (payload.get("meta") or {}).get("cursor")
            done = (not next_cursor) or (next_cursor == cursor)
            state_file.write_text(
                json.dumps({"done": done, "cursor": next_cursor, "page": page, "total": total}),
                encoding="utf-8",
            )
            if page % 25 == 0 or done:
                print(f"  [{label}] page={page} total={total:,} elapsed={time.time()-t0:.1f}s", flush=True)
            if done:
                break
            cursor = next_cursor
    return total


def main() -> int:
    cfg = AppConfig.from_env("/Users/B0049593/voice-bot-langfuse-insights/.env")
    out_dir = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_till_1600")
    chunks_dir = out_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)

    day = datetime(2026, 12, 29, 0, 0, 0, tzinfo=IST)
    # 09:00–11:00 IST is already downloaded in data/2026-12-29_0900-1100/
    existing_09_11 = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-29_0900-1100")

    # Fetch missing windows with small overlap (+4 min after 16:00 IST to catch post-call dispositions)
    chunk_specs = [
        ("0000_0900", day.replace(hour=0), day.replace(hour=9, minute=2)),
        ("1100_1200", day.replace(hour=10, minute=58), day.replace(hour=12, minute=2)),
        ("1200_1300", day.replace(hour=11, minute=58), day.replace(hour=13, minute=2)),
        ("1300_1400", day.replace(hour=12, minute=58), day.replace(hour=14, minute=2)),
        ("1400_1500", day.replace(hour=13, minute=58), day.replace(hour=15, minute=2)),
        ("1500_1604", day.replace(hour=14, minute=58), day.replace(hour=16, minute=4)),
    ]

    print(f"Fetching {len(chunk_specs)} chunks in parallel (4 workers) + reusing 09:00–11:00 IST...", flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(
                fetch_chunk,
                cfg,
                label,
                s_ist.astimezone(timezone.utc),
                e_ist.astimezone(timezone.utc),
                chunks_dir,
            )
            for label, s_ist, e_ist in chunk_specs
        ]
        for fut in as_completed(futures):
            lbl, oc, sc = fut.result()
            print(f"[DONE CHUNK] {lbl}: obs={oc:,}, scores={sc:,}", flush=True)

    # Merge & deduplicate observations and scores by ID
    obs_sources = [existing_09_11 / "raw_observations.jsonl"] + [chunks_dir / f"obs_{lbl}.jsonl" for lbl, _, _ in chunk_specs]
    sc_sources = [existing_09_11 / "raw_scores.jsonl"] + [chunks_dir / f"scores_{lbl}.jsonl" for lbl, _, _ in chunk_specs]

    seen_obs: set[str] = set()
    obs_total = 0
    sessions: set[str] = set()
    obs_models: Counter[str] = Counter()
    with (out_dir / "raw_observations.jsonl").open("w", encoding="utf-8") as out_f:
        for src in obs_sources:
            if not src.exists():
                continue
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
                        obs_models[str(o["model"])] += 1

    seen_sc: set[str] = set()
    sc_total = 0
    with (out_dir / "raw_scores.jsonl").open("w", encoding="utf-8") as out_f:
        for src in sc_sources:
            if not src.exists():
                continue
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
        "window_ist": "2026-12-29 00:00:00 IST to 16:00:00 IST",
        "total_observations": obs_total,
        "total_scores": sc_total,
        "unique_sessions_buffered": len(sessions),
        "obs_models": dict(obs_models),
    }
    (out_dir / "extraction_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print("\n=== MERGE COMPLETE ===", flush=True)
    print(json.dumps(meta, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
