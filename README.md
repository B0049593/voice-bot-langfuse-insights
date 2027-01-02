# Voice Bot Langfuse Insights

Analytics, executive presentation, and real-time Telegram monitoring toolkit for an **outbound Wi-Fi lead qualification voice bot** logging to an **intranet / self-hosted Langfuse** instance (with optional read-only PostgreSQL payment reconciliation).

---

## Key Capabilities

### 1. Executive Analytics & Presentation Generator (`voice-insights`)
Generates leadership-ready deliverables from Langfuse call logs:
- **PowerPoint Deck (`.pptx`)** — 8-slide widescreen executive presentation with native editable PowerPoint charts (KPI scorecard, qualification funnel, dispositions, drop-off depth, objections & competitor ISPs, daily trends & voice latency SLA, unit economics & release comparison, and prioritized action plan).
- **Interactive HTML Dashboard (`.html`)** — 100% offline-safe (no external CDN requests), print-to-PDF ready, with inline SVG charts and a searchable transcript explorer.
- **Executive Markdown Summary (`.md`)** — ready to paste into Confluence, Notion, or Slack.
- **Rich Terminal Summary** — instant KPI overview and per-call transcript/latency drill-down.
- **Optional LLM Qualitative QA** — transcript evaluation via any OpenAI-compatible internal gateway (LiteLLM, vLLM, Azure OpenAI, Gemini, or OpenAI).

### 2. Automated Telegram Leadership Digests & P0 Alerting
Continuous operational monitoring backed by a local SQLite historical store (`data/alerts/metrics_history.db`):
- **Hourly Leadership Digest (`digest` / `eod`)** — mobile-friendly (`<= 35`-char `<pre>` layout) day-to-date update compared against yesterday's exact same time window:
  - Health status banner (`🟢 HEALTHY`, `🟠 WATCH`, `🔴 P0`)
  - Bookings, conversion (`Conv (spoke)`, `Conv (all)`), booking-link failures, and bot accuracy (hallucinations & fake link claims)
  - Optional **Payment Metrics** (`Paid`, `Paid/Booked`, `Paid/Answered`, and per-circle `Pd` / `Pd%`) queried read-only from TaskManager PostgreSQL using a single-pass combined today/yesterday query with configurable timeout and retry (gracefully skipped if unconfigured or unavailable)
  - Circle-level performance table with compact display names, low-volume flagging, day-over-day arrows, and automated plain-English insights
  - AI model comparison (GPT-4.1 vs Gemini calls, bookings, conversion, and median P50 reply latency) and audio/speech health
  - Next-update timestamp (time-only during the day; next-day date + time on end-of-day updates)
- **Executive Scorecard (`scorecard`)** — concise leadership snapshot scheduled at **12:05, 15:05, 18:05, and 21:05 IST** daily (`TELEGRAM_SCORECARD_CHAT_ID`, opt-in):
  - Quality & Reliability (`Voice stability`, `Factual accuracy`, `Link accuracy`, `Booking success`)
  - Clean Call & Booking Funnel (`Answered`, `Spoke`, `Engaged`, `Bookings`, `Paid`, `Conversion (engaged)`, `Conversion (spoke)`)
  - Top 5 Performing Circles and rolling **3-Day Stability** trend
- **15-Minute P0 Technical Alert Watcher (`alerts`)** — monitors booking-link failure spikes, CRM disposition 400 errors, missing circle IDs, silent `<10s` call spikes, STT WebSocket errors, LLM timeouts, and P95 voice-to-voice latency with configurable thresholds and per-alert cooldowns.
- **Separate Multi-Chat Routing** — send hourly digests to one or more chats via `TELEGRAM_CHAT_ID` (comma-separated), while Executive Scorecards (`TELEGRAM_SCORECARD_CHAT_ID`) and P0 alerts (`TELEGRAM_ALERTS_CHAT_ID`) are strictly **opt-in** (never automatically broadcast to all digest groups if left blank).
- **Zero-Cron Scheduling** — includes a portable Linux VM background scheduler daemon (`scripts/vm_daemon.py`), a `systemd --user` unit template, a `flock`-protected cron wrapper, and a macOS `launchd` helper.

---

## Repository Access & Installation

### Prerequisites
- Python **3.11+**
- Git access to this repository (HTTPS with a GitHub Personal Access Token or SSH)
- Network reachability to your Langfuse instance (and outbound proxy configuration if required on your VM for Telegram / GitHub)

### 1. Clone the repository

```bash
git clone https://github.com/<org-or-user>/voice-bot-langfuse-insights.git
cd voice-bot-langfuse-insights
```

*(If your VM uses a corporate HTTP proxy for GitHub, configure it via `git config http.https://github.com.proxy http://<proxy-host>:<port>` and store your PAT using `git config --global credential.helper store` or `cache`.)*

### 2. Create a virtual environment and install dependencies

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e .
```

---

## Configuration (`.env`)

Copy the template and fill in your environment-specific values (`.env` is gitignored):

```bash
cp .env.example .env
```

### Main Configuration Sections

| Section | Variables | Purpose |
| --- | --- | --- |
| **Langfuse Connection** | `LANGFUSE_HOST` (or `LANGFUSE_BASE_URL`), `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Intranet / self-hosted Langfuse API credentials |
| **Intranet TLS & Proxy** | `LANGFUSE_VERIFY_SSL`, `LANGFUSE_CA_BUNDLE`, `LANGFUSE_TIMEOUT`, `LANGFUSE_TRUST_ENV`, `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` | Custom CA certs, self-signed SSL toggle, and corporate proxy bypass for intranet hosts |
| **Call Grouping** | `CALL_GROUP_BY` (`auto` \| `session` \| `trace`), `LANGFUSE_TRACE_NAME`, `LANGFUSE_TAGS`, `LANGFUSE_ENVIRONMENT` | Controls how Langfuse spans map to voice calls |
| **Telegram Delivery** | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_SCORECARD_CHAT_ID`, `TELEGRAM_ALERTS_CHAT_ID`, `TELEGRAM_VERIFY_SSL`, `TELEGRAM_TRUST_ENV` | Comma-separated chat IDs for Hourly Ops Digests (`TELEGRAM_CHAT_ID`), Executive Scorecards (`TELEGRAM_SCORECARD_CHAT_ID`), and opt-in P0 alerts (`TELEGRAM_ALERTS_CHAT_ID`) |
| **Alert Thresholds** | `ALERT_CBO_FAIL_PCT`, `ALERT_CBO_MIN_ATTEMPTS`, `ALERT_CIRCLE_CRM_400_PCT`, `ALERT_GLOBAL_CRM_400_PCT`, `ALERT_CIRCLE_MISSING_ID_PCT`, `ALERT_CIRCLE_MIN_CALLS`, `ALERT_SILENT_LT10S_PCT`, `ALERT_STT_WS_ERRORS_MIN`, `ALERT_LLM_TIMEOUTS_MIN`, `ALERT_P95_V2V_MS_MAX`, `ALERT_COOLDOWN_MINUTES` | Overrides for P0 alert triggers and cooldown window |
| **TaskManager Payments *(Optional)*** | `TASKMANAGER_DB_HOST`, `TASKMANAGER_DB_PORT`, `TASKMANAGER_DB_NAME`, `TASKMANAGER_DB_USER`, `TASKMANAGER_DB_PASSWORD`, `TASKMANAGER_DB_STATEMENT_TIMEOUT_SEC` (default `90`), `TASKMANAGER_DB_CONNECT_TIMEOUT_SEC` (default `15`), `TASKMANAGER_DB_MAX_ATTEMPTS` (default `2`) | Read-only PostgreSQL connection for Bot payment counts in hourly digests |
| **LLM Transcript QA *(Optional)*** | `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_VERIFY_SSL` | OpenAI-compatible gateway for `--with-llm` qualitative scoring |
| **Runtime *(Optional)*** | `PYTHON_BIN` | Explicit Python 3.11+ path used by wrapper scripts and the scheduler daemon |

> **Note on P0 Alert Routing:** `TELEGRAM_ALERTS_CHAT_ID` does **not** fall back to `TELEGRAM_CHAT_ID`. If `TELEGRAM_ALERTS_CHAT_ID` is empty, P0 alerts are skipped with a `[SKIP]` log message so adding new leadership groups to `TELEGRAM_CHAT_ID` never accidentally sends P0 alerts to them.

---

## Usage: Executive Reports & Presentations (`voice-insights`)

### 1. Verify connectivity & inspect call schema

```bash
voice-insights test-connection
voice-insights inspect --limit 20
```

`inspect` samples recent traces/observations/scores, recommends `session` vs `trace` grouping, and saves a diagnostic sample to `data/schema_sample.json`.

### 2. Generate presentations and reports

```bash
# Fetch last 7 days and generate Terminal + PPTX + HTML + Markdown
voice-insights report --days 7 --format all

# Sync once into local cache, then iterate offline
voice-insights sync --days 14
voice-insights report --from-cache --format pptx,html

# Custom date range
voice-insights report --from 2026-12-01 --to 2026-12-28 --format all

# Enable optional LLM qualitative QA on cached calls
voice-insights report --from-cache --with-llm --format all

# Drill into a single call's transcript and turn latencies
voice-insights call <call_id>
```

### 3. Preview without credentials (Demo Mode)

```bash
voice-insights demo
```

Generates synthetic outbound Wi-Fi voice bot call data and writes `.pptx`, `.html`, and `.md` outputs into `reports/`.

---

## Usage: Telegram Hourly Digests & P0 Alerts

### 1. Verify Telegram bot & discover chat IDs

After creating a bot via `@BotFather` and sending it a message (or adding it to your target groups), run:

```bash
python scripts/telegram_setup_check.py
```

Copy the discovered chat IDs into `TELEGRAM_CHAT_ID` (digests) and `TELEGRAM_ALERTS_CHAT_ID` (selected P0 alert recipients) in `.env`, then verify delivery:

```bash
python scripts/telegram_setup_check.py --send-test
```

### 2. Run digests, alerts, EOD, or historical replays manually

Use `scripts/vm_cron_run.sh` (automatically loads `.env`, proxy/no-proxy settings, and prevents overlapping runs via `flock`) or invoke `scripts/run_telegram_monitor.py` directly:

```bash
# Dry-run the latest completed hourly digest (prints message without sending)
scripts/vm_cron_run.sh digest --dry-run

# Send the latest completed hourly digest
scripts/vm_cron_run.sh digest

# Dry-run the Executive Scorecard (prints message without sending)
scripts/vm_cron_run.sh scorecard --dry-run

# Run a specific IST date & hour (e.g., hour 16 = 16:00–17:00 IST -> "Till 17:00 IST")
scripts/vm_cron_run.sh digest --date 2026-12-30 --hour 16 --dry-run

# Replay a stored historical hour from SQLite without re-fetching Langfuse
scripts/vm_cron_run.sh replay --date 2026-12-30 --hour 16 --dry-run

# Run rolling 60-minute P0 alert evaluation (optionally ignoring cooldown)
scripts/vm_cron_run.sh alerts --dry-run
scripts/vm_cron_run.sh alerts --no-cooldown --dry-run

# Run End-of-Day summary (auto-backfills any missing active hours into SQLite)
scripts/vm_cron_run.sh eod --dry-run
```

### 3. Seed historical SQLite baselines *(Optional)*

If you have exported prior daily analysis CSVs in `reports/`, you can seed `data/alerts/metrics_history.db` for immediate day-over-day comparisons:

```bash
python scripts/seed_alert_history.py
```

---

## Automated Scheduling

Default IST schedule (`scripts/vm_daemon.py`):
- **Hourly Leadership Digest:** `:05` past every hour from **10:05 to 21:05 IST** (first completed calling hour is 09:00–10:00 IST)
- **Executive Scorecard:** **12:05, 15:05, 18:05, 21:05 IST** daily
- **P0 Technical Alerts:** every 15 minutes (`:00`, `:15`, `:30`, `:45`) from **09:00 to 21:00 IST**
- **End-of-Day Summary:** **21:15 IST** daily

### Option A: `systemd --user` service (Recommended for Linux VMs)

Update paths in `scripts/wifibot-monitor.service` to match your checkout and virtualenv, then install and enable:

```bash
mkdir -p ~/.config/systemd/user
cp scripts/wifibot-monitor.service ~/.config/systemd/user/wifibot-monitor.service
systemctl --user daemon-reload
systemctl --user enable --now wifibot-monitor.service

# Check status / restart after updating vm_daemon.py
systemctl --user status wifibot-monitor.service
systemctl --user restart wifibot-monitor.service
```

*(Note: changes to Python modules under `src/` or `.env` take effect automatically on the next scheduled run without restarting the service; restart only when editing `scripts/vm_daemon.py`.)*

### Option B: Zero-cron background daemon script

For VMs without `crontab` or `systemd --user`:

```bash
scripts/manage_vm_daemon.sh start
scripts/manage_vm_daemon.sh status
scripts/manage_vm_daemon.sh restart
scripts/manage_vm_daemon.sh stop
```

### Option C: Standard Linux `cron`

Point `crontab -e` entries at `scripts/vm_cron_run.sh digest`, `scripts/vm_cron_run.sh alerts`, and `scripts/vm_cron_run.sh eod`.

### Option D: macOS `launchd`

```bash
scripts/manage_schedules.sh status|load|unload
```

### Logs & State Files
- `logs/vm_daemon.log` — scheduler daemon lifecycle and trigger timestamps
- `logs/cron_digest.log` — hourly digest fetch, payment query, and delivery logs
- `logs/cron_alerts.log` — 15-minute P0 alert evaluation and delivery logs
- `logs/cron_eod.log` — end-of-day summary logs
- `data/alerts/metrics_history.db` — SQLite store for hourly funnel, circle, model, and alert cooldown history

---

## Repository Structure

```text
.
├── src/voice_insights/
│   ├── cli.py                     # `voice-insights` CLI entry point
│   ├── config.py                  # Langfuse & LLM configuration loader
│   ├── client.py                  # Intranet-safe Langfuse REST client
│   ├── normalizer.py              # Session/trace grouping & call normalization
│   ├── analytics.py               # KPI, funnel, latency, and objection analytics
│   ├── llm_analyzer.py            # Optional LLM-based transcript QA
│   ├── presentations.py           # Native-chart PowerPoint (.pptx) generator
│   ├── reports.py                 # Offline HTML & Markdown report generators
│   ├── demo.py                    # Synthetic demo dataset generator
│   └── alerting/
│       ├── monitor.py             # Langfuse hourly window analyzer & P0 alert rules
│       ├── leadership_digest.py   # Mobile-formatted HTML <pre> leadership digest renderer
│       ├── payments.py            # Read-only TaskManager PostgreSQL payment counter
│       ├── store.py               # SQLite historical metrics & cooldown store
│       └── telegram.py            # Multi-chat Telegram Bot API client
├── scripts/
│   ├── run_telegram_monitor.py    # CLI runner for digest / alerts / eod / replay
│   ├── telegram_setup_check.py    # Bot connectivity & chat ID discovery tool
│   ├── vm_cron_run.sh             # Portable env/proxy/flock execution wrapper
│   ├── vm_daemon.py               # Zero-cron IST background scheduler
│   ├── manage_vm_daemon.sh        # Start/stop/restart/status helper for vm_daemon.py
│   ├── wifibot-monitor.service    # systemd user service unit template
│   ├── manage_schedules.sh        # macOS launchd schedule manager
│   ├── seed_alert_history.py      # SQLite baseline seeder from CSV exports
│   └── analyze_*.py / extract_*.py / verify_*.py  # Ad-hoc deep-dive & extraction scripts
├── tests/
│   ├── test_voice_insights.py     # Core client, normalization, and report tests
│   └── test_leadership_digest.py  # Digest maths, mobile width, payments, and Telegram routing tests
├── .env.example                   # Environment variable template
└── pyproject.toml                 # Package metadata & dependencies
```

---

## Running Tests

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```
