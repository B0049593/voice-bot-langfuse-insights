"""Terminal, Markdown, and offline-safe interactive Executive HTML report generators."""

from __future__ import annotations

import html
import json
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .models import CallRecord, InsightsReport


def render_terminal_report(report: InsightsReport, console: Console | None = None) -> None:
    """Print an executive dashboard summary directly to the terminal."""
    out = console or Console()

    p95 = f"{report.p95_llm_latency_ms:.0f} ms" if report.p95_llm_latency_ms is not None else "N/A"
    p50 = f"{report.p50_llm_latency_ms:.0f} ms" if report.p50_llm_latency_ms is not None else "N/A"
    cpql = (
        f"${report.cost_per_qualified_lead_usd:.2f}"
        if report.cost_per_qualified_lead_usd is not None and report.total_cost_usd > 0
        else "N/A"
    )

    headline = (
        f"[bold cyan]Window:[/bold cyan] {report.date_start} -> {report.date_end} ({report.period_label})\n"
        f"[bold cyan]Total Calls:[/bold cyan] {report.total_calls:,}   "
        f"[bold green]Positive Rate:[/bold green] {report.positive_outcome_rate_pct:.1f}% "
        f"({report.qualified_count:,} Qualified, {report.callback_count:,} Callback)\n"
        f"[bold cyan]Engagement:[/bold cyan] {report.engaged_rate_pct:.1f}% (>15s)   "
        f"[bold yellow]Early Drop-off:[/bold yellow] {report.early_dropoff_rate_pct:.1f}%   "
        f"[bold cyan]Avg Duration:[/bold cyan] {report.avg_duration_sec:.1f}s ({report.avg_turns:.1f} turns)\n"
        f"[bold cyan]LLM Latency:[/bold cyan] P50 {p50} / P95 {p95}   "
        f"[bold red]Errors:[/bold red] {report.error_rate_pct:.1f}%   "
        f"[bold cyan]Spend:[/bold cyan] ${report.total_cost_usd:.2f} (Cost/Qualified: {cpql})"
    )
    out.print(Panel(headline, title="[bold]Outbound Wi-Fi Voice Bot — Executive Summary[/bold]", border_style="blue"))

    # Funnel Table
    funnel_tbl = Table(title="Lead Qualification Funnel", show_lines=False)
    funnel_tbl.add_column("Stage", style="bold")
    funnel_tbl.add_column("Calls", justify="right")
    funnel_tbl.add_column("% of Total", justify="right")
    funnel_tbl.add_column("Step Conversion", justify="right")
    for st in report.funnel:
        funnel_tbl.add_row(st.name, f"{st.count:,}", f"{st.pct_of_total:.1f}%", f"{st.conversion_from_prev_pct:.1f}%")
    out.print(funnel_tbl)

    # Dispositions & Objections side by side
    disp_tbl = Table(title="Call Dispositions")
    disp_tbl.add_column("Disposition", style="bold")
    disp_tbl.add_column("Calls", justify="right")
    disp_tbl.add_column("Share", justify="right")
    for name, cnt in report.dispositions.items():
        pct = (cnt / report.total_calls) * 100.0 if report.total_calls else 0.0
        disp_tbl.add_row(name, f"{cnt:,}", f"{pct:.1f}%")
    out.print(disp_tbl)

    if report.objections:
        obj_tbl = Table(title="Top Wi-Fi Sales Objections")
        obj_tbl.add_column("Objection", style="bold yellow")
        obj_tbl.add_column("Mentions", justify="right")
        obj_tbl.add_column("% of Calls", justify="right")
        for name, cnt in report.objections.items():
            pct = (cnt / report.total_calls) * 100.0 if report.total_calls else 0.0
            obj_tbl.add_row(name, f"{cnt:,}", f"{pct:.1f}%")
        out.print(obj_tbl)

    takeaway_text = "\n".join(f"• {t}" for t in report.executive_takeaways)
    out.print(Panel(takeaway_text, title="[bold green]Key Leadership Takeaways[/bold green]", border_style="green"))


def render_single_call_terminal(call: CallRecord, console: Console | None = None) -> None:
    """Print detailed telemetry and turn-by-turn transcript for a single call."""
    out = console or Console()
    p95 = f"{call.p95_llm_latency_ms:.0f} ms" if call.p95_llm_latency_ms is not None else "N/A"
    header = (
        f"[bold]Call ID:[/bold] {call.call_id}   [bold]Session:[/bold] {call.session_id or '-'}\n"
        f"[bold]Disposition:[/bold] [green]{call.disposition}[/green]   "
        f"[bold]Duration:[/bold] {call.duration_sec:.1f}s   [bold]Turns:[/bold] {call.turn_count}\n"
        f"[bold]Release:[/bold] {call.release or 'unversioned'}   "
        f"[bold]P95 LLM Latency:[/bold] {p95}   [bold]Cost:[/bold] ${call.total_cost_usd:.4f}   "
        f"[bold]Errors:[/bold] {call.error_count}\n"
        f"[bold]Objections:[/bold] {', '.join(call.objections) or 'None'}   "
        f"[bold]Competitors:[/bold] {', '.join(call.competitors_mentioned) or 'None'}\n"
        f"[bold]Slots Captured:[/bold] {call.qualification_slots or '{}'}\n"
        f"[bold]Langfuse Scores:[/bold] {call.scores or '{}'}"
    )
    out.print(Panel(header, title=f"Call Deep-Dive: {call.call_id}", border_style="cyan"))

    tbl = Table(title="Transcript & Turn Telemetry", show_lines=True)
    tbl.add_column("#", justify="right", width=3)
    tbl.add_column("Speaker", width=11)
    tbl.add_column("Message")
    tbl.add_column("Latency", justify="right", width=10)
    tbl.add_column("Model / Tools", width=20)
    for idx, turn in enumerate(call.turns, start=1):
        speaker = "[cyan]Prospect[/cyan]" if turn.role == "user" else "[green]Voice Bot[/green]"
        lat = f"{turn.latency_ms:.0f} ms" if turn.latency_ms is not None else "-"
        meta = turn.model or ""
        if turn.tool_calls:
            meta = f"{meta} [{', '.join(turn.tool_calls)}]".strip()
        tbl.add_row(str(idx), speaker, turn.text, lat, meta or "-")
    out.print(tbl)


def generate_markdown_report(report: InsightsReport, output_path: Path | str) -> Path:
    """Write a shareable Executive Markdown report."""
    p50 = f"{report.p50_llm_latency_ms:.0f} ms" if report.p50_llm_latency_ms is not None else "N/A"
    p95 = f"{report.p95_llm_latency_ms:.0f} ms" if report.p95_llm_latency_ms is not None else "N/A"
    cpql = (
        f"${report.cost_per_qualified_lead_usd:.2f}"
        if report.cost_per_qualified_lead_usd is not None and report.total_cost_usd > 0
        else "N/A"
    )

    lines: list[str] = [
        "# Outbound Wi-Fi Voice Bot — Leadership Insights Report",
        "",
        f"- **Analysis Window:** {report.date_start} to {report.date_end} ({report.period_label})",
        f"- **Generated:** {report.generated_at}",
        f"- **Total Calls Analyzed:** {report.total_calls:,}",
        "",
        "## Executive Summary",
        "",
        "| KPI | Value | Context |",
        "| :--- | ---: | :--- |",
        f"| Total Calls | {report.total_calls:,} | {report.engaged_rate_pct:.1f}% engaged (>15s & >=2 turns) |",
        f"| Positive Outcome Rate | {report.positive_outcome_rate_pct:.1f}% | {report.qualified_count:,} Qualified + {report.callback_count:,} Callbacks |",
        f"| Qualified Lead Rate | {report.qualified_rate_pct:.1f}% | {report.qualified_count:,} qualified leads |",
        f"| Early Drop-off Rate | {report.early_dropoff_rate_pct:.1f}% | {report.early_dropoff_count:,} calls (<15s or voicemail/no response) |",
        f"| Avg / Median Duration | {report.avg_duration_sec:.1f}s / {report.median_duration_sec:.1f}s | {report.avg_turns:.1f} average turns/call |",
        f"| LLM Latency (P50 / P95) | {p50} / {p95} | {report.slow_turn_rate_pct:.1f}% slow turns (>2s), {report.error_rate_pct:.1f}% error calls |",
        f"| Total Spend / Cost per Qualified | ${report.total_cost_usd:.2f} / {cpql} | Avg ${report.avg_cost_per_call_usd:.4f}/call |",
        "",
        "### Key Leadership Takeaways",
        "",
    ]
    for t in report.executive_takeaways:
        lines.append(f"- {t}")

    lines.extend(["", "## Lead Qualification Funnel", "", "| Stage | Calls | % of Total | Step Conversion |", "| :--- | ---: | ---: | ---: |"])
    for st in report.funnel:
        lines.append(f"| {st.name} | {st.count:,} | {st.pct_of_total:.1f}% | {st.conversion_from_prev_pct:.1f}% |")

    lines.extend(["", "## Call Dispositions", "", "| Disposition | Calls | Share |", "| :--- | ---: | ---: |"])
    for name, cnt in report.dispositions.items():
        pct = (cnt / report.total_calls) * 100.0 if report.total_calls else 0.0
        lines.append(f"| {name} | {cnt:,} | {pct:.1f}% |")

    if report.objections:
        lines.extend(["", "## Top Prospect Objections", "", "| Objection | Mentions | % of Calls |", "| :--- | ---: | ---: |"])
        for name, cnt in report.objections.items():
            pct = (cnt / report.total_calls) * 100.0 if report.total_calls else 0.0
            lines.append(f"| {name} | {cnt:,} | {pct:.1f}% |")

    if report.competitors:
        lines.extend(["", "## Competitor ISPs Mentioned", "", "| Competitor | Mentions | % of Calls |", "| :--- | ---: | ---: |"])
        for name, cnt in report.competitors.items():
            pct = (cnt / report.total_calls) * 100.0 if report.total_calls else 0.0
            lines.append(f"| {name} | {cnt:,} | {pct:.1f}% |")

    lines.extend(["", "## Qualification Slot Capture", "", "| Slot | Capture Rate |", "| :--- | ---: |"])
    for slot, pct in report.slot_capture_rates.items():
        lines.append(f"| {slot} | {pct:.1f}% |")

    if report.release_metrics:
        lines.extend(
            [
                "",
                "## Release / Version Comparison",
                "",
                "| Release | Calls | Positive Rate | Avg Duration | P95 Latency | Error Rate | Avg Cost |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for rm in report.release_metrics:
            lat = f"{rm.p95_latency_ms:.0f} ms" if rm.p95_latency_ms is not None else "N/A"
            lines.append(
                f"| {rm.release} | {rm.total_calls:,} | {rm.positive_rate_pct:.1f}% | "
                f"{rm.avg_duration_sec:.1f}s | {lat} | {rm.error_rate_pct:.1f}% | ${rm.avg_cost_usd:.4f} |"
            )

    if report.recommendations:
        lines.extend(["", "## Priority Recommendations", "", "| Priority | Focus Area | Action | Expected Impact |", "| :--- | :--- | :--- | :--- |"])
        for rec in report.recommendations:
            lines.append(f"| {rec['priority']} | {rec['area']} | {rec['action']} | {rec['impact']} |")

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def _svg_horizontal_bars(items: list[tuple[str, int]], color: str, total: int) -> str:
    if not items:
        return '<p class="muted">No data available.</p>'
    max_val = max(v for _, v in items) or 1
    rows = []
    for label, val in items:
        pct_bar = max(2.0, (val / max_val) * 100.0)
        share = (val / total) * 100.0 if total else 0.0
        rows.append(
            f"""
            <div class="bar-row">
              <div class="bar-label">{html.escape(label)}</div>
              <div class="bar-track">
                <div class="bar-fill" style="width:{pct_bar:.1f}%;background:{color};"></div>
              </div>
              <div class="bar-val">{val:,} <span>({share:.1f}%)</span></div>
            </div>
            """
        )
    return "\n".join(rows)


def _svg_daily_chart(report: InsightsReport) -> str:
    daily = report.daily_metrics[-14:]
    if not daily:
        return '<p class="muted">No dated call records available.</p>'
    w, h = 680, 220
    pad_l, pad_r, pad_t, pad_b = 36, 16, 18, 36
    max_v = max(d.total_calls for d in daily) or 1
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    group_w = plot_w / len(daily)
    bar_w = max(8.0, min(22.0, group_w * 0.34))

    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="Daily call volume chart">']
    # Grid lines
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        y = pad_t + plot_h * (1 - frac)
        val = int(round(max_v * frac))
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 6}" y="{y + 3:.1f}" text-anchor="end" font-size="10" fill="#64748b">{val}</text>')

    for idx, d in enumerate(daily):
        cx = pad_l + idx * group_w + group_w / 2.0
        h_tot = (d.total_calls / max_v) * plot_h
        pos = d.qualified_calls + d.callback_calls
        h_pos = (pos / max_v) * plot_h
        parts.append(
            f'<rect x="{cx - bar_w - 1:.1f}" y="{pad_t + plot_h - h_tot:.1f}" '
            f'width="{bar_w:.1f}" height="{h_tot:.1f}" rx="3" fill="#2563eb">'
            f'<title>{d.date}: {d.total_calls} total calls</title></rect>'
        )
        parts.append(
            f'<rect x="{cx + 1:.1f}" y="{pad_t + plot_h - h_pos:.1f}" '
            f'width="{bar_w:.1f}" height="{h_pos:.1f}" rx="3" fill="#0d9488">'
            f'<title>{d.date}: {pos} positive ({d.positive_rate_pct:.1f}%)</title></rect>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{h - 12}" text-anchor="middle" font-size="10" fill="#475569">{html.escape(d.date[5:])}</text>'
        )

    parts.append("</svg>")
    return "\n".join(parts)


def generate_html_report(report: InsightsReport, output_path: Path | str) -> Path:
    """Create a 100% offline-safe, printable interactive Executive HTML dashboard."""
    p50 = f"{report.p50_llm_latency_ms:.0f} ms" if report.p50_llm_latency_ms is not None else "N/A"
    p95 = f"{report.p95_llm_latency_ms:.0f} ms" if report.p95_llm_latency_ms is not None else "N/A"
    cpql = (
        f"${report.cost_per_qualified_lead_usd:.2f}"
        if report.cost_per_qualified_lead_usd is not None and report.total_cost_usd > 0
        else "N/A"
    )

    funnel_html = "\n".join(
        f"""
        <div class="bar-row">
          <div class="bar-label">{html.escape(st.name)}</div>
          <div class="bar-track">
            <div class="bar-fill" style="width:{max(2.0, st.pct_of_total):.1f}%;background:#2563eb;"></div>
          </div>
          <div class="bar-val">{st.count:,} <span>({st.pct_of_total:.1f}%)</span></div>
        </div>
        """
        for st in report.funnel
    )

    takeaways_html = "\n".join(f"<li>{html.escape(t)}</li>" for t in report.executive_takeaways)

    recs_html = "\n".join(
        f"""
        <tr>
          <td><span class="badge {'badge-p0' if 'P0' in r['priority'] else ('badge-p1' if 'P1' in r['priority'] else 'badge-p2')}">{html.escape(r['priority'])}</span></td>
          <td><strong>{html.escape(r['area'])}</strong></td>
          <td>{html.escape(r['action'])}</td>
          <td class="impact">{html.escape(r['impact'])}</td>
        </tr>
        """
        for r in report.recommendations
    )

    releases_html = "\n".join(
        f"""
        <tr>
          <td><strong>{html.escape(rm.release)}</strong></td>
          <td class="num">{rm.total_calls:,}</td>
          <td class="num">{rm.positive_rate_pct:.1f}%</td>
          <td class="num">{rm.avg_duration_sec:.1f}s</td>
          <td class="num">{f'{rm.p95_latency_ms:.0f} ms' if rm.p95_latency_ms is not None else 'N/A'}</td>
          <td class="num">{rm.error_rate_pct:.1f}%</td>
          <td class="num">${rm.avg_cost_usd:.4f}</td>
        </tr>
        """
        for rm in report.release_metrics
    )

    # Embed up to 250 recent calls for interactive transcript explorer
    explorer_calls = [
        {
            "call_id": c.call_id,
            "started_at": c.started_at.strftime("%Y-%m-%d %H:%M") if c.started_at else "",
            "disposition": c.disposition,
            "duration_sec": c.duration_sec,
            "turns": c.turn_count,
            "p95_ms": round(c.p95_llm_latency_ms, 0) if c.p95_llm_latency_ms is not None else None,
            "cost_usd": round(c.total_cost_usd, 4),
            "release": c.release or "unversioned",
            "objections": c.objections,
            "competitors": c.competitors_mentioned,
            "slots": c.qualification_slots,
            "transcript": [
                {"role": t.role, "text": t.text, "ms": round(t.latency_ms, 0) if t.latency_ms else None}
                for t in c.turns
                if t.role in {"user", "assistant"}
            ],
        }
        for c in report.calls[:250]
    ]
    calls_json = json.dumps(explorer_calls).replace("</", "<\\/")
    disposition_options = "\n".join(
        f'<option value="{html.escape(d)}">{html.escape(d)} ({cnt})</option>'
        for d, cnt in report.dispositions.items()
    )

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Outbound Wi-Fi Voice Bot — Executive Call Insights</title>
<style>
  :root {{
    --navy: #0f172a; --slate-800: #1e293b; --slate-600: #475569; --slate-400: #94a3b8;
    --bg: #f8fafc; --card: #ffffff; --border: #e2e8f0;
    --blue: #2563eb; --teal: #0d9488; --amber: #d97706; --red: #dc2626; --indigo: #4f46e5;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--slate-800); line-height: 1.5; }}
  .hero {{ background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%); color: #fff; padding: 36px 40px; }}
  .hero-inner {{ max-width: 1240px; margin: 0 auto; display: flex; justify-content: space-between; align-items: flex-end; flex-wrap: wrap; gap: 16px; }}
  .pill {{ display: inline-block; background: rgba(13,148,136,0.25); border: 1px solid #2dd4bf; color: #99f6e4; font-size: 11px; font-weight: 700; letter-spacing: 0.08em; padding: 4px 10px; border-radius: 999px; margin-bottom: 10px; }}
  .hero h1 {{ margin: 0 0 6px; font-size: 28px; }}
  .hero p {{ margin: 0; color: #cbd5e1; font-size: 14px; }}
  .print-btn {{ background: #fff; color: var(--navy); border: none; padding: 10px 16px; border-radius: 8px; font-weight: 600; cursor: pointer; font-size: 13px; }}
  .container {{ max-width: 1240px; margin: 0 auto; padding: 28px 24px 60px; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 16px; margin-bottom: 24px; }}
  .kpi {{ background: var(--card); border: 1px solid var(--border); border-top: 4px solid var(--blue); border-radius: 12px; padding: 18px 20px; box-shadow: 0 1px 3px rgba(15,23,42,0.04); }}
  .kpi.teal {{ border-top-color: var(--teal); }}
  .kpi.indigo {{ border-top-color: var(--indigo); }}
  .kpi.amber {{ border-top-color: var(--amber); }}
  .kpi.navy {{ border-top-color: var(--navy); }}
  .kpi-label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; font-weight: 700; color: var(--slate-600); }}
  .kpi-value {{ font-size: 30px; font-weight: 800; color: var(--navy); margin: 6px 0 4px; }}
  .kpi-sub {{ font-size: 12px; color: var(--slate-600); }}
  .grid-2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 20px; margin-bottom: 24px; }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 22px 24px; margin-bottom: 24px; box-shadow: 0 1px 3px rgba(15,23,42,0.04); }}
  .grid-2 .card {{ margin-bottom: 0; }}
  .card h2 {{ margin: 0 0 14px; font-size: 17px; color: var(--navy); }}
  .takeaways {{ margin: 0; padding-left: 20px; }}
  .takeaways li {{ margin-bottom: 8px; font-size: 14px; }}
  .bar-row {{ display: grid; grid-template-columns: 210px 1fr 110px; align-items: center; gap: 12px; margin-bottom: 10px; font-size: 13px; }}
  .bar-label {{ font-weight: 600; color: var(--slate-800); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  .bar-track {{ height: 14px; background: #f1f5f9; border-radius: 999px; overflow: hidden; }}
  .bar-fill {{ height: 100%; border-radius: 999px; }}
  .bar-val {{ text-align: right; font-weight: 700; color: var(--navy); }}
  .bar-val span {{ font-weight: 500; color: var(--slate-600); font-size: 12px; }}
  .chart-svg {{ width: 100%; height: auto; display: block; }}
  .legend {{ display: flex; gap: 16px; font-size: 12px; color: var(--slate-600); margin-bottom: 8px; }}
  .dot {{ width: 10px; height: 10px; border-radius: 3px; display: inline-block; margin-right: 5px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); }}
  th {{ background: #f1f5f9; color: var(--navy); font-weight: 700; font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }}
  td.num, th.num {{ text-align: right; }}
  .badge {{ display: inline-block; padding: 3px 8px; border-radius: 6px; font-size: 11px; font-weight: 700; white-space: nowrap; }}
  .badge-p0 {{ background: #fee2e2; color: #b91c1c; }}
  .badge-p1 {{ background: #fef3c7; color: #b45309; }}
  .badge-p2 {{ background: #ccfbf1; color: #0f766e; }}
  .impact {{ color: var(--teal); font-weight: 600; }}
  .muted {{ color: var(--slate-600); font-size: 13px; }}
  .controls {{ display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 16px; }}
  .controls input, .controls select {{ padding: 8px 12px; border: 1px solid var(--border); border-radius: 8px; font-size: 13px; background: #fff; }}
  .controls input {{ flex: 1; min-width: 240px; }}
  .call-item {{ border: 1px solid var(--border); border-radius: 10px; margin-bottom: 10px; overflow: hidden; }}
  .call-head {{ background: #f8fafc; padding: 12px 16px; cursor: pointer; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; font-size: 13px; }}
  .call-head:hover {{ background: #f1f5f9; }}
  .call-body {{ display: none; padding: 14px 16px; background: #fff; border-top: 1px solid var(--border); }}
  .call-item.open .call-body {{ display: block; }}
  .turn {{ margin-bottom: 8px; padding: 8px 12px; border-radius: 8px; font-size: 13px; }}
  .turn.user {{ background: #eff6ff; border-left: 3px solid var(--blue); }}
  .turn.assistant {{ background: #f0fdfa; border-left: 3px solid var(--teal); }}
  .turn-meta {{ font-size: 11px; color: var(--slate-600); font-weight: 700; margin-bottom: 2px; }}
  @media print {{
    .no-print {{ display: none !important; }}
    body {{ background: #fff; }}
    .card {{ break-inside: avoid; box-shadow: none; }}
  }}
</style>
</head>
<body>
<header class="hero">
  <div class="hero-inner">
    <div>
      <div class="pill">LEADERSHIP PERFORMANCE REPORT</div>
      <h1>Outbound Wi-Fi Voice Bot — Call Insights</h1>
      <p>Window: {html.escape(report.date_start)} to {html.escape(report.date_end)} ({html.escape(report.period_label)}) &nbsp;|&nbsp; Generated: {html.escape(report.generated_at)}</p>
    </div>
    <button class="print-btn no-print" onclick="window.print()">Print / Save as PDF</button>
  </div>
</header>

<main class="container">
  <section class="kpi-grid">
    <div class="kpi"><div class="kpi-label">Total Calls</div><div class="kpi-value">{report.total_calls:,}</div><div class="kpi-sub">{report.engaged_rate_pct:.1f}% engaged (&gt;15s &amp; &ge;2 turns)</div></div>
    <div class="kpi teal"><div class="kpi-label">Positive Outcome Rate</div><div class="kpi-value">{report.positive_outcome_rate_pct:.1f}%</div><div class="kpi-sub">{report.qualified_count:,} Qualified + {report.callback_count:,} Callbacks</div></div>
    <div class="kpi indigo"><div class="kpi-label">Avg Call Duration</div><div class="kpi-value">{report.avg_duration_sec:.0f}s</div><div class="kpi-sub">Median {report.median_duration_sec:.0f}s &bull; {report.avg_turns:.1f} turns/call</div></div>
    <div class="kpi amber"><div class="kpi-label">P95 Bot Latency</div><div class="kpi-value">{html.escape(p95)}</div><div class="kpi-sub">P50 {html.escape(p50)} &bull; {report.error_rate_pct:.1f}% error calls</div></div>
    <div class="kpi navy"><div class="kpi-label">Cost / Qualified Lead</div><div class="kpi-value">{html.escape(cpql)}</div><div class="kpi-sub">Total spend ${report.total_cost_usd:.2f} (${report.avg_cost_per_call_usd:.4f}/call)</div></div>
  </section>

  <section class="card">
    <h2>Key Leadership Takeaways</h2>
    <ul class="takeaways">{takeaways_html}</ul>
  </section>

  <section class="grid-2">
    <div class="card">
      <h2>Lead Qualification Funnel</h2>
      {funnel_html}
    </div>
    <div class="card">
      <h2>Call Dispositions</h2>
      {_svg_horizontal_bars(list(report.dispositions.items()), "#0d9488", report.total_calls)}
    </div>
  </section>

  <section class="grid-2">
    <div class="card">
      <h2>Top Wi-Fi Sales Objections</h2>
      {_svg_horizontal_bars(list(report.objections.items()), "#d97706", report.total_calls)}
    </div>
    <div class="card">
      <h2>Competitor ISPs Mentioned</h2>
      {_svg_horizontal_bars(list(report.competitors.items()), "#4f46e5", report.total_calls)}
    </div>
  </section>

  <section class="grid-2">
    <div class="card">
      <h2>Daily Volume &amp; Positive Outcomes</h2>
      <div class="legend">
        <span><i class="dot" style="background:#2563eb"></i>Total Calls</span>
        <span><i class="dot" style="background:#0d9488"></i>Qualified + Callback</span>
      </div>
      {_svg_daily_chart(report)}
    </div>
    <div class="card">
      <h2>Call Duration &amp; Drop-Off Buckets</h2>
      {_svg_horizontal_bars(list(report.duration_buckets.items()), "#2563eb", report.total_calls)}
      <p class="muted" style="margin-top:14px;"><strong>Peak Calling Window:</strong> {html.escape(report.best_calling_window or 'N/A')}</p>
    </div>
  </section>

  <section class="card">
    <h2>Release / Prompt Version Comparison</h2>
    <table>
      <thead><tr><th>Release</th><th class="num">Calls</th><th class="num">Positive Rate</th><th class="num">Avg Duration</th><th class="num">P95 Latency</th><th class="num">Error Rate</th><th class="num">Avg Cost</th></tr></thead>
      <tbody>{releases_html}</tbody>
    </table>
  </section>

  <section class="card">
    <h2>Priority Recommendations</h2>
    <table>
      <thead><tr><th>Priority</th><th>Focus Area</th><th>Recommended Action</th><th>Expected Impact</th></tr></thead>
      <tbody>{recs_html}</tbody>
    </table>
  </section>

  <section class="card no-print">
    <h2>Interactive Call Transcript Explorer (Latest {len(explorer_calls)} Calls)</h2>
    <div class="controls">
      <input id="searchInput" type="search" placeholder="Search transcripts, call ID, objections, or ISP (e.g. Airtel, pincode, expensive)..." />
      <select id="dispFilter"><option value="">All Dispositions</option>{disposition_options}</select>
    </div>
    <div id="callList"></div>
  </section>
</main>

<script>
const CALLS = {calls_json};
const listEl = document.getElementById('callList');
const searchEl = document.getElementById('searchInput');
const dispEl = document.getElementById('dispFilter');

function esc(s) {{
  return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}}

function renderCalls() {{
  const q = searchEl.value.trim().toLowerCase();
  const disp = dispEl.value;
  const filtered = CALLS.filter(c => {{
    if (disp && c.disposition !== disp) return false;
    if (!q) return true;
    const hay = [c.call_id, c.disposition, c.release, ...(c.objections||[]), ...(c.competitors||[]), ...(c.transcript||[]).map(t => t.text)].join(' ').toLowerCase();
    return hay.includes(q);
  }}).slice(0, 60);

  if (!filtered.length) {{
    listEl.innerHTML = '<p class="muted">No matching calls found.</p>';
    return;
  }}

  listEl.innerHTML = filtered.map(c => `
    <div class="call-item">
      <div class="call-head" onclick="this.parentElement.classList.toggle('open')">
        <div><strong>${{esc(c.call_id)}}</strong> &nbsp;&bull;&nbsp; ${{esc(c.started_at)}} &nbsp;&bull;&nbsp; <span class="badge badge-p2">${{esc(c.disposition)}}</span></div>
        <div class="muted">${{c.duration_sec}}s &bull; ${{c.turns}} turns &bull; P95 ${{c.p95_ms ? c.p95_ms + 'ms' : 'N/A'}} &bull; $${{c.cost_usd}}</div>
      </div>
      <div class="call-body">
        <p class="muted"><strong>Objections:</strong> ${{esc((c.objections||[]).join(', ') || 'None')}} &nbsp;|&nbsp; <strong>ISPs:</strong> ${{esc((c.competitors||[]).join(', ') || 'None')}} &nbsp;|&nbsp; <strong>Release:</strong> ${{esc(c.release)}}</p>
        ${{(c.transcript||[]).map(t => `
          <div class="turn ${{t.role}}">
            <div class="turn-meta">${{t.role === 'user' ? 'Prospect' : 'Voice Bot'}}${{t.ms ? ' (' + t.ms + ' ms)' : ''}}</div>
            <div>${{esc(t.text)}}</div>
          </div>
        `).join('') || '<p class="muted">No transcript messages extracted.</p>'}}
      </div>
    </div>
  `).join('');
}}

searchEl.addEventListener('input', renderCalls);
dispEl.addEventListener('change', renderCalls);
renderCalls();
</script>
</body>
</html>
"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")
    return out
