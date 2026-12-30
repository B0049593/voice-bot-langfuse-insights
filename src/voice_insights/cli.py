"""Command-line interface for Voice Bot Langfuse Insights."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from .analytics import compute_insights, enrich_call
from .cache import DatasetCache
from .client import LangfuseAPIError, LangfuseClient
from .config import AppConfig
from .demo import build_demo_dataset
from .inspector import inspect_langfuse_schema
from .llm_analyzer import analyze_calls_with_llm
from .normalizer import normalize_dataset
from .presentations import generate_pptx_presentation
from .reports import (
    generate_html_report,
    generate_markdown_report,
    render_single_call_terminal,
    render_terminal_report,
)

console = Console()


def _parse_date(date_str: str, end_of_day: bool = False) -> datetime:
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if end_of_day:
        dt = dt + timedelta(hours=23, minutes=59, seconds=59)
    return dt


def _resolve_time_window(args: argparse.Namespace) -> tuple[datetime, datetime, str]:
    now = datetime.now(timezone.utc)
    if getattr(args, "from_date", None):
        start = _parse_date(args.from_date, end_of_day=False)
        end = _parse_date(args.to_date, end_of_day=True) if getattr(args, "to_date", None) else now
        label = f"{start.strftime('%Y-%m-%d')} to {end.strftime('%Y-%m-%d')}"
        return start, end, label
    days = getattr(args, "days", 7) or 7
    start = now - timedelta(days=days)
    return start, now, f"Last {days} Days"


def cmd_test_connection(args: argparse.Namespace) -> int:
    config = AppConfig.from_env(env_file=args.env_file, require_langfuse=True)
    with console.status(f"Testing connection to {config.base_url} ..."):
        with LangfuseClient(config) as client:
            result = client.test_connection()

    tbl = Table(title=f"Langfuse Connectivity Check — {result['host']}")
    tbl.add_column("Endpoint", style="bold")
    tbl.add_column("Status")
    tbl.add_column("Details")
    for name, info in result["endpoints"].items():
        status = "[green]Available[/green]" if info["available"] else "[yellow]Unavailable[/yellow]"
        detail = (
            f"sample_count={info.get('sample_count', 0)}"
            if info["available"]
            else str(info.get("detail", ""))
        )
        tbl.add_row(name, status, detail)

    console.print(tbl)
    if result["auth_ok"]:
        console.print("[bold green]Authentication succeeded! Run `voice-insights inspect` next.[/bold green]")
        return 0
    console.print("[bold red]Connected, but no readable Langfuse endpoints responded.[/bold red]")
    return 1


def cmd_inspect(args: argparse.Namespace) -> int:
    config = AppConfig.from_env(env_file=args.env_file, require_langfuse=True)
    sample_path = config.data_dir / "schema_sample.json"

    with console.status(f"Inspecting up to {args.limit} recent traces from {config.base_url} ..."):
        with LangfuseClient(config) as client:
            summary = inspect_langfuse_schema(
                client,
                sample_limit=args.limit,
                save_sample_path=sample_path,
            )

    counts = summary["sample_counts"]
    console.print(
        Panel(
            f"[bold]Sampled:[/bold] {counts['traces']} traces, {counts['observations']} observations, {counts['scores']} scores\n"
            f"[bold]Recommended CALL_GROUP_BY:[/bold] [green]{summary['recommended_grouping']}[/green] — {summary['grouping_reason']}\n"
            f"[bold]API Versions Used:[/bold] {summary['api_versions']}\n"
            f"[bold]Saved Sample Payload:[/bold] {sample_path}",
            title="Langfuse Call Schema Diagnostics",
            border_style="cyan",
        )
    )

    for title, key in (
        ("Trace Names", "trace_names"),
        ("Observation Types", "observation_types"),
        ("Observation Names", "observation_names"),
        ("Metadata Keys", "metadata_keys"),
        ("Score Names", "score_names"),
        ("Releases", "releases"),
    ):
        data = summary.get(key) or {}
        if data:
            t = Table(title=title)
            t.add_column("Name", style="bold")
            t.add_column("Count", justify="right")
            for k, v in data.items():
                t.add_row(str(k), str(v))
            console.print(t)

    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    config = AppConfig.from_env(env_file=args.env_file, require_langfuse=True)
    start, end, label = _resolve_time_window(args)
    cache = DatasetCache(config.data_dir)

    with Progress(SpinnerColumn(), TextColumn("{task.description}"), console=console) as progress:
        task_id = progress.add_task(f"Syncing Langfuse logs ({label}) ...", total=None)

        def _on_progress(kind: str, count: int) -> None:
            progress.update(task_id, description=f"Fetched {count:,} {kind} from {config.base_url} ...")

        with LangfuseClient(config) as client:
            dataset = client.fetch_dataset(
                from_timestamp=start,
                to_timestamp=end,
                max_traces=args.limit,
                on_progress=_on_progress,
            )

    path = cache.save(dataset, label=f"d{args.days or 'custom'}")
    console.print(
        f"[bold green]Synced successfully![/bold green] "
        f"Traces: {len(dataset['traces']):,}, Observations: {len(dataset['observations']):,}, "
        f"Scores: {len(dataset['scores']):,}\nCached to: [cyan]{path}[/cyan]"
    )
    return 0


def _write_outputs(
    report,
    formats: set[str],
    output_dir: Path,
    prefix: str,
) -> list[Path]:
    created: list[Path] = []
    stamp = datetime.now().strftime("%Y-%m-%d")

    if "terminal" in formats or "all" in formats:
        render_terminal_report(report, console=console)

    if "markdown" in formats or "all" in formats:
        md_path = generate_markdown_report(report, output_dir / f"{prefix}_{stamp}.md")
        created.append(md_path)

    if "html" in formats or "all" in formats:
        html_path = generate_html_report(report, output_dir / f"{prefix}_{stamp}.html")
        created.append(html_path)

    if "pptx" in formats or "all" in formats:
        pptx_path = generate_pptx_presentation(report, output_dir / f"{prefix}_{stamp}.pptx")
        created.append(pptx_path)

    if "json" in formats:
        json_path = output_dir / f"{prefix}_{stamp}.json"
        json_path.parent.mkdir(parents=True, exist_ok=True)
        summary_dict = {
            "generated_at": report.generated_at,
            "period_label": report.period_label,
            "date_start": report.date_start,
            "date_end": report.date_end,
            "total_calls": report.total_calls,
            "qualified_count": report.qualified_count,
            "callback_count": report.callback_count,
            "positive_outcome_rate_pct": report.positive_outcome_rate_pct,
            "early_dropoff_rate_pct": report.early_dropoff_rate_pct,
            "avg_duration_sec": report.avg_duration_sec,
            "p50_llm_latency_ms": report.p50_llm_latency_ms,
            "p95_llm_latency_ms": report.p95_llm_latency_ms,
            "error_rate_pct": report.error_rate_pct,
            "total_cost_usd": report.total_cost_usd,
            "cost_per_qualified_lead_usd": report.cost_per_qualified_lead_usd,
            "dispositions": report.dispositions,
            "objections": report.objections,
            "competitors": report.competitors,
            "slot_capture_rates": report.slot_capture_rates,
            "executive_takeaways": report.executive_takeaways,
            "recommendations": report.recommendations,
        }
        json_path.write_text(json.dumps(summary_dict, indent=2), encoding="utf-8")
        created.append(json_path)

    return created


def cmd_report(args: argparse.Namespace) -> int:
    config = AppConfig.from_env(env_file=args.env_file, require_langfuse=not args.from_cache)
    cache = DatasetCache(config.data_dir)

    if args.from_cache:
        dataset = cache.load(args.cache_file) if args.cache_file else cache.load_latest()
        period_label = f"Cached Snapshot ({dataset.get('cached_at', '')[:10]})"
    else:
        start, end, period_label = _resolve_time_window(args)
        with console.status(f"Fetching Langfuse logs ({period_label}) from {config.base_url} ..."):
            with LangfuseClient(config) as client:
                dataset = client.fetch_dataset(
                    from_timestamp=start,
                    to_timestamp=end,
                    max_traces=args.limit,
                )
        cache.save(dataset, label="report")

    group_by = args.group_by or config.call_group_by
    calls = normalize_dataset(dataset, group_by=group_by)

    if args.with_llm:
        with Progress(SpinnerColumn(), TextColumn("{task.description}"), console=console) as progress:
            task = progress.add_task("Running qualitative LLM evaluation ...", total=None)

            def _llm_prog(done: int, total: int) -> None:
                progress.update(task, description=f"LLM evaluated {done}/{total} call transcripts ...")

            count = analyze_calls_with_llm(calls, config, max_calls=args.llm_max_calls, on_progress=_llm_prog)
        console.print(f"[green]Completed LLM evaluation on {count} calls.[/green]")

    report = compute_insights(calls, period_label=period_label)
    formats = {f.strip().lower() for f in args.format.split(",") if f.strip()}
    output_dir = Path(args.output_dir)
    created = _write_outputs(report, formats=formats, output_dir=output_dir, prefix="wifi_voice_bot_insights")

    if created:
        console.print("\n[bold green]Generated Deliverables:[/bold green]")
        for p in created:
            console.print(f"  • [cyan]{p.resolve()}[/cyan]")
    return 0


def cmd_call(args: argparse.Namespace) -> int:
    config = AppConfig.from_env(env_file=args.env_file, require_langfuse=False)
    cache = DatasetCache(config.data_dir)
    dataset = cache.load(args.cache_file) if args.cache_file else cache.load_latest()
    calls = normalize_dataset(dataset, group_by=args.group_by or config.call_group_by)

    match = next(
        (c for c in calls if c.call_id == args.call_id or args.call_id in c.trace_ids or c.session_id == args.call_id),
        None,
    )
    if not match:
        console.print(f"[red]Call '{args.call_id}' not found in cached dataset ({len(calls)} calls).[/red]")
        return 1

    enrich_call(match)
    render_single_call_terminal(match, console=console)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    dataset = build_demo_dataset(num_calls=args.calls)
    cache = DatasetCache(Path("data"))
    cache_path = cache.save(dataset, label="demo")

    calls = normalize_dataset(dataset, group_by="trace")
    report = compute_insights(calls, period_label="Demo — Last 7 Days (Synthetic)")
    output_dir = Path(args.output_dir)
    formats = {f.strip().lower() for f in args.format.split(",") if f.strip()}
    created = _write_outputs(report, formats=formats, output_dir=output_dir, prefix="demo_wifi_voice_bot_insights")

    console.print(f"\n[bold green]Demo cache saved to:[/bold green] [cyan]{cache_path.resolve()}[/cyan]")
    if created:
        console.print("[bold green]Generated Presentation & Report Deliverables:[/bold green]")
        for p in created:
            console.print(f"  • [cyan]{p.resolve()}[/cyan]")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voice-insights",
        description="Read outbound Wi-Fi voice bot logs from Langfuse and generate leadership presentations & call insights.",
    )
    parser.add_argument("--env-file", default=None, help="Path to .env file (defaults to ./.env)")
    sub = parser.add_subparsers(dest="command", required=True)

    # test-connection
    p_test = sub.add_parser("test-connection", help="Verify intranet Langfuse connectivity, SSL, and API auth")
    p_test.set_defaults(func=cmd_test_connection)

    # inspect
    p_insp = sub.add_parser("inspect", help="Sample recent Langfuse logs and detect your call schema")
    p_insp.add_argument("--limit", type=int, default=20, help="Number of recent traces to sample (default: 20)")
    p_insp.set_defaults(func=cmd_inspect)

    # sync
    p_sync = sub.add_parser("sync", help="Fetch and cache Langfuse call logs locally")
    p_sync.add_argument("--days", type=int, default=7, help="Number of past days to fetch (default: 7)")
    p_sync.add_argument("--from", dest="from_date", help="Start date YYYY-MM-DD (UTC)")
    p_sync.add_argument("--to", dest="to_date", help="End date YYYY-MM-DD (UTC)")
    p_sync.add_argument("--limit", type=int, default=None, help="Optional cap on number of traces")
    p_sync.set_defaults(func=cmd_sync)

    # report
    p_rep = sub.add_parser("report", help="Generate terminal summary, Markdown, interactive HTML, and Leadership PPTX deck")
    p_rep.add_argument("--days", type=int, default=7, help="Number of past days to analyze (default: 7)")
    p_rep.add_argument("--from", dest="from_date", help="Start date YYYY-MM-DD (UTC)")
    p_rep.add_argument("--to", dest="to_date", help="End date YYYY-MM-DD (UTC)")
    p_rep.add_argument("--limit", type=int, default=None, help="Optional cap on number of traces")
    p_rep.add_argument("--from-cache", action="store_true", help="Analyze previously synced cache without hitting Langfuse")
    p_rep.add_argument("--cache-file", default=None, help="Specific cache JSON path (with --from-cache)")
    p_rep.add_argument("--group-by", choices=["auto", "session", "trace"], default=None, help="Override CALL_GROUP_BY")
    p_rep.add_argument(
        "--format",
        default="all",
        help="Comma-separated formats: all | terminal | pptx | html | markdown | json (default: all)",
    )
    p_rep.add_argument("--output-dir", default="reports", help="Output directory for generated files (default: reports)")
    p_rep.add_argument("--with-llm", action="store_true", help="Run optional LLM qualitative QA on transcripts")
    p_rep.add_argument("--llm-max-calls", type=int, default=50, help="Max calls for --with-llm (default: 50)")
    p_rep.set_defaults(func=cmd_report)

    # call
    p_call = sub.add_parser("call", help="Inspect a single call's full transcript and turn latencies")
    p_call.add_argument("call_id", help="Call ID, session ID, or trace ID")
    p_call.add_argument("--cache-file", default=None, help="Optional cache file path")
    p_call.add_argument("--group-by", choices=["auto", "session", "trace"], default=None)
    p_call.set_defaults(func=cmd_call)

    # demo
    p_demo = sub.add_parser("demo", help="Generate sample Wi-Fi call insights & leadership PPTX/HTML without Langfuse")
    p_demo.add_argument("--calls", type=int, default=80, help="Number of synthetic calls (default: 80)")
    p_demo.add_argument("--format", default="all", help="Formats: all | terminal | pptx | html | markdown | json")
    p_demo.add_argument("--output-dir", default="reports", help="Output directory (default: reports)")
    p_demo.set_defaults(func=cmd_demo)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError, LangfuseAPIError) as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
