"""Fast, parallel, resumable Langfuse v4 extractor for 15-Dec-2026 to 28-Dec-2026 (IST).

Pulls 100% of calls across all 14 days using limit=1000 and targeted streams
(TOOL + GENERATION + stt/tts io + call-summary + voice-call + disposition_agent)
to avoid downloading redundant LangGraph wrapper spans and 50KB prompt payloads.
Saves one merged, deduplicated JSONL file per IST day under:
  /Users/B0049593/voice-bot-langfuse-insights/data/2026-12-15_to_28/days/YYYY-MM-DD/
"""

from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, "/Users/B0049593/voice-bot-langfuse-insights/src")
from voice_insights.config import AppConfig

IST = timezone(timedelta(hours=5, minutes=30))
DATA_ROOT = Path("/Users/B0049593/voice-bot-langfuse-insights/data/2026-12-15_to_28/days")
DROP_META_KEYS = {"system_prompt_override_raw", "system_prompt_override"}


def slim_obs(obs: dict[str, Any]) -> dict[str, Any]:
    meta = obs.get("metadata")
    if isinstance(meta, dict) and any(k in meta for k in DROP_META_KEYS):
        obs = dict(obs)
        obs["metadata"] = {k: v for k, v in meta.items() if k not in DROP_META_KEYS}
    return obs


def req_retry(client: httpx.Client, path: str, params: dict[str, Any], max_retries: int = 8) -> dict[str, Any]:
    backoff = 2.0
    last_err: Exception | None = None
    cur_params = dict(params)
    for attempt in range(max_retries + 1):
        try:
            resp = client.get(path, params=cur_params)
            if resp.status_code in {429, 500, 502, 503, 504}:
                if attempt < max_retries:
                    time.sleep(min(backoff, 20.0))
                    backoff *= 1.6
                    if resp.status_code == 504 and cur_params.get("limit", 1000) > 250:
                        cur_params["limit"] = cur_params["limit"] // 2
                    continue
            resp.raise_for_status()
            return resp.json()
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
            last_err = exc
            if attempt < max_retries:
                if isinstance(exc, httpx.TimeoutException) and cur_params.get("limit", 1000) > 250:
                    cur_params["limit"] = cur_params["limit"] // 2
                time.sleep(min(backoff, 20.0))
                backoff *= 1.6
                continue
            raise
    raise RuntimeError(f"Failed {path}: {last_err}")


def paginate_stream(
    client: httpx.Client,
    params: dict[str, Any],
    label: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    page = 0
    while True:
        page += 1
        p = dict(params)
        if cursor:
            p["cursor"] = cursor
        payload = req_retry(client, "/api/public/v2/observations", p)
        batch = payload.get("data", [])
        if not batch:
            break
        for item in batch:
            rows.append(slim_obs(item))
        cursor = (payload.get("meta") or {}).get("cursor")
        if not cursor:
            break
    return rows


def extract_one_day(cfg: AppConfig, date_str: str) -> dict[str, Any]:
    day_dir = DATA_ROOT / date_str
    day_dir.mkdir(parents=True, exist_ok=True)
    done_file = day_dir / "done.json"
    out_jsonl = day_dir / "observations.jsonl"

    if done_file.exists() and out_jsonl.exists():
        meta = json.loads(done_file.read_text(encoding="utf-8"))
        print(f"  [{date_str}] CACHED: {meta['total_obs']:,} obs, {meta['unique_sessions']:,} sessions", flush=True)
        return meta

    t0 = time.time()
    day_ist = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=IST)
    # 2-minute buffer on edges for calls spanning midnight
    start_utc = (day_ist - timedelta(minutes=2)).astimezone(timezone.utc)
    end_utc = (day_ist + timedelta(days=1, minutes=2)).astimezone(timezone.utc)
    s_iso = start_utc.isoformat().replace("+00:00", "Z")
    e_iso = end_utc.isoformat().replace("+00:00", "Z")

    streams = [
        ("TOOL", {"limit": 1000, "type": "TOOL", "fromStartTime": s_iso, "toStartTime": e_iso, "fields": "core,basic,time,io,metadata"}),
        ("GENERATION", {"limit": 1000, "type": "GENERATION", "fromStartTime": s_iso, "toStartTime": e_iso, "fields": "core,basic,time,metadata,model,usage"}),
        ("stt_io", {"limit": 1000, "name": "stt", "fromStartTime": s_iso, "toStartTime": e_iso, "fields": "core,time,io"}),
        ("tts_io", {"limit": 1000, "name": "tts", "fromStartTime": s_iso, "toStartTime": e_iso, "fields": "core,time,io"}),
        ("call-summary", {"limit": 1000, "name": "call-summary", "fromStartTime": s_iso, "toStartTime": e_iso, "fields": "core,basic,time,io,metadata"}),
        ("voice-call", {"limit": 1000, "name": "voice-call", "fromStartTime": s_iso, "toStartTime": e_iso, "fields": "core,basic,time,metadata"}),
        ("disposition_agent", {"limit": 1000, "name": "disposition_agent", "fromStartTime": s_iso, "toStartTime": e_iso, "fields": "core,basic,time,metadata"}),
    ]

    by_id: dict[str, dict[str, Any]] = {}
    stream_counts: dict[str, int] = {}

    with httpx.Client(
        base_url=cfg.base_url,
        auth=(cfg.langfuse_public_key, cfg.langfuse_secret_key),
        verify=cfg.verify_ssl,
        trust_env=cfg.trust_env,
        timeout=httpx.Timeout(connect=30.0, read=90.0, write=30.0, pool=30.0),
    ) as client:
        for sname, sparams in streams:
            rows = paginate_stream(client, sparams, f"{date_str}:{sname}")
            stream_counts[sname] = len(rows)
            for r in rows:
                oid = r.get("id")
                if not oid:
                    continue
                if oid not in by_id:
                    by_id[oid] = r
                else:
                    # Merge io fields from stt_io/tts_io onto full GENERATION row
                    existing = by_id[oid]
                    if r.get("input") is not None and existing.get("input") is None:
                        existing["input"] = r["input"]
                    if r.get("output") is not None and existing.get("output") is None:
                        existing["output"] = r["output"]
                    if r.get("metadata") and not existing.get("metadata"):
                        existing["metadata"] = r["metadata"]

    sessions = {o.get("sessionId") for o in by_id.values() if o.get("sessionId")}
    tmp_file = day_dir / "observations.jsonl.tmp"
    with tmp_file.open("w", encoding="utf-8") as f:
        for o in by_id.values():
            f.write(json.dumps(o, ensure_ascii=False) + "\n")
    tmp_file.replace(out_jsonl)

    elapsed = round(time.time() - t0, 1)
    meta = {
        "date_ist": date_str,
        "total_obs": len(by_id),
        "unique_sessions": len(sessions),
        "stream_counts": stream_counts,
        "elapsed_s": elapsed,
    }
    done_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(
        f"  [{date_str}] DONE in {elapsed:5.1f}s | {len(by_id):6,d} obs | {len(sessions):5,d} sessions | "
        f"TOOL={stream_counts['TOOL']:,} GEN={stream_counts['GENERATION']:,} CS={stream_counts['call-summary']:,} VC={stream_counts['voice-call']:,}",
        flush=True,
    )
    return meta


def main() -> int:
    cfg = AppConfig.from_env("/Users/B0049593/voice-bot-langfuse-insights/.env")
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    days = [f"2026-12-{d:02d}" for d in range(15, 29)]
    print(f"Starting parallel 14-day extraction ({days[0]} to {days[-1]} IST) with 6 workers...", flush=True)
    t_all = time.time()

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(extract_one_day, cfg, d): d for d in days}
        for fut in as_completed(futs):
            d = futs[fut]
            try:
                results.append(fut.result())
            except Exception as exc:
                print(f"  [{d}] FAILED: {exc}", file=sys.stderr, flush=True)
                raise

    results.sort(key=lambda x: x["date_ist"])
    summary = {
        "extracted_at_utc": datetime.now(timezone.utc).isoformat(),
        "days_extracted": len(results),
        "total_obs": sum(r["total_obs"] for r in results),
        "total_sessions_sum": sum(r["unique_sessions"] for r in results),
        "elapsed_s": round(time.time() - t_all, 1),
        "days": results,
    }
    (DATA_ROOT.parent / "extraction_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(
        f"\nALL 14 DAYS COMPLETE in {summary['elapsed_s']}s! "
        f"Total obs={summary['total_obs']:,}, sum daily sessions={summary['total_sessions_sum']:,}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
