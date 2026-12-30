#!/usr/bin/env bash
# Portable Linux/macOS cron wrapper for Wi-Fi Voice Bot Telegram Monitor.
# Usage:
#   scripts/vm_cron_run.sh digest [--dry-run]
#   scripts/vm_cron_run.sh alerts [--dry-run]
#   scripts/vm_cron_run.sh eod    [--dry-run]

set -euo pipefail

MODE="${1:-digest}"
shift || true

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="${REPO_DIR}/logs"
mkdir -p "${LOG_DIR}"
LOG_FILE="${LOG_DIR}/cron_${MODE}.log"

# Load .env (including optional PYTHON_BIN, HTTP_PROXY, HTTPS_PROXY, NO_PROXY)
if [[ -f "${REPO_DIR}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_DIR}/.env"
  set +a
fi

# Mirror uppercase/lowercase proxy vars for full curl/httpx compatibility
if [[ -n "${HTTP_PROXY:-}" && -z "${http_proxy:-}" ]]; then export http_proxy="${HTTP_PROXY}"; fi
if [[ -n "${HTTPS_PROXY:-}" && -z "${https_proxy:-}" ]]; then export https_proxy="${HTTPS_PROXY}"; fi
if [[ -n "${http_proxy:-}" && -z "${HTTP_PROXY:-}" ]]; then export HTTP_PROXY="${http_proxy}"; fi
if [[ -n "${https_proxy:-}" && -z "${HTTPS_PROXY:-}" ]]; then export HTTPS_PROXY="${https_proxy}"; fi

# Ensure intranet Langfuse always bypasses outbound internet proxy
DEFAULT_NO_PROXY="ama-langfuse.india.airtel.itm,.airtel.itm,localhost,127.0.0.1"
if [[ -z "${NO_PROXY:-}" ]]; then
  export NO_PROXY="${DEFAULT_NO_PROXY}"
elif [[ "${NO_PROXY}" != *"ama-langfuse.india.airtel.itm"* ]]; then
  export NO_PROXY="${NO_PROXY},${DEFAULT_NO_PROXY}"
fi
export no_proxy="${NO_PROXY}"

# Resolve Python 3.11+ interpreter
if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x "${REPO_DIR}/.venv/bin/python" ]]; then
    PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
  else
    PYTHON_BIN="$(command -v python3)"
  fi
fi

run_job() {
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S %Z')] START mode=${MODE} args=$* ==="
  "${PYTHON_BIN}" "${REPO_DIR}/scripts/run_telegram_monitor.py" --mode "${MODE}" "$@"
  echo "=== [$(date '+%Y-%m-%d %H:%M:%S %Z')] END mode=${MODE} ==="
}

# Prevent overlapping runs if flock is available
if command -v flock >/dev/null 2>&1; then
  LOCK_FILE="${LOG_DIR}/cron_${MODE}.lock"
  exec 9>"${LOCK_FILE}"
  if ! flock -n 9; then
    echo "=== [$(date '+%Y-%m-%d %H:%M:%S %Z')] SKIP mode=${MODE} (already running) ===" >> "${LOG_FILE}"
    exit 0
  fi
fi

if [[ " $* " == *" --dry-run "* || "${DRY_RUN:-}" == "1" ]]; then
  run_job "$@"
else
  run_job "$@" >> "${LOG_FILE}" 2>&1
fi
