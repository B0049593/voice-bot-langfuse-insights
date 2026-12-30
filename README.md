# Voice Bot Langfuse Insights

Analytics and executive presentation toolkit for an **outbound Wi-Fi lead qualification voice bot** logging to an **intranet / self-hosted Langfuse** instance.

## What It Generates

Running `voice-insights report` produces leadership-ready deliverables directly from your Langfuse call logs:

1. **PowerPoint Presentation (`.pptx`)** — 8-slide widescreen executive deck with **native editable PowerPoint charts** (KPI scorecard, qualification funnel, dispositions, drop-off depth, Wi-Fi objections & competitor ISPs, daily trends & voice latency SLA, unit economics & release comparison, and prioritized action plan).
2. **Interactive Executive HTML Report (`.html`)** — 100% offline-safe (no external CDN requests), print-to-PDF ready, with inline SVG charts and a searchable call transcript explorer.
3. **Executive Markdown Summary (`.md`)** — ready to paste into Confluence, Notion, or Slack.
4. **Rich Terminal Summary** — instant KPI overview and per-call transcript/latency drill-down.

---

## Quick Start

### 1. Activate the virtual environment

```bash
source .venv/bin/activate
```

### 2. Configure your intranet Langfuse `.env`

```bash
cp .env.example .env
```

Edit `.env` with your Langfuse credentials:

```dotenv
LANGFUSE_HOST=https://langfuse.your-intranet.local
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...

# Intranet TLS / Proxy options (adjust if needed):
LANGFUSE_VERIFY_SSL=true          # set to false for self-signed intranet certs
LANGFUSE_CA_BUNDLE=               # or point to your corporate root CA .pem file
LANGFUSE_TRUST_ENV=true           # set to false to bypass corporate HTTP_PROXY for intranet
```

### 3. Verify connectivity & inspect your call schema

```bash
voice-insights test-connection
voice-insights inspect --limit 20
```

`inspect` samples your recent traces/observations/scores, recommends whether `CALL_GROUP_BY` should be `session` or `trace`, and writes a diagnostic sample to `data/schema_sample.json`.

### 4. Generate leadership presentation & insights

```bash
# Fetch last 7 days and generate Terminal + PPTX + HTML + Markdown
voice-insights report --days 7 --format all

# Or sync once, then iterate offline from cache
voice-insights sync --days 14
voice-insights report --from-cache --format pptx,html

# Custom date range
voice-insights report --from 2026-12-01 --to 2026-12-28 --format all

# Inspect a single call transcript & turn latencies
voice-insights call <call_id>
```

### Optional: LLM-Powered Qualitative Transcript QA

If you have an internal LLM gateway (LiteLLM / vLLM / Azure OpenAI) or OpenAI key, set `LLM_API_KEY`, `LLM_BASE_URL`, and `LLM_MODEL` in `.env`, then run:

```bash
voice-insights report --from-cache --with-llm --format all
```

### Preview Without Langfuse Credentials (Demo Mode)

```bash
voice-insights demo
```

Generates synthetic outbound Wi-Fi voice bot call data and outputs the full `.pptx` deck, `.html` dashboard, and `.md` report into `reports/`.
