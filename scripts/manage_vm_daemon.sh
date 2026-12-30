#!/usr/bin/env bash
# Start, stop, restart, or check status of the zero-cron VM background scheduler (scripts/vm_daemon.py).
# Usage: scripts/manage_vm_daemon.sh start|stop|restart|status

set -euo pipefail

ACTION="${1:-status}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="${REPO_DIR}/logs"
mkdir -p "${LOG_DIR}"
PID_FILE="${LOG_DIR}/vm_daemon.pid"
LOG_FILE="${LOG_DIR}/vm_daemon.log"

if [[ -f "${REPO_DIR}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_DIR}/.env"
  set +a
fi

if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x "${REPO_DIR}/.venv/bin/python" ]]; then
    PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
  else
    PYTHON_BIN="$(command -v python3)"
  fi
fi

is_running() {
  if [[ -f "${PID_FILE}" ]]; then
    local pid
    pid="$(cat "${PID_FILE}" 2>/dev/null || true)"
    if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

start_daemon() {
  if is_running; then
    echo "vm_daemon is already running (PID $(cat "${PID_FILE}"))."
    return 0
  fi
  nohup "${PYTHON_BIN}" "${REPO_DIR}/scripts/vm_daemon.py" </dev/null >> "${LOG_FILE}" 2>&1 &
  local pid=$!
  echo "${pid}" > "${PID_FILE}"
  sleep 1
  if kill -0 "${pid}" 2>/dev/null; then
    echo "Started vm_daemon (PID ${pid}). Log: ${LOG_FILE}"
  else
    echo "Failed to start vm_daemon. Check ${LOG_FILE}" >&2
    rm -f "${PID_FILE}"
    return 1
  fi
}

stop_daemon() {
  if ! is_running; then
    echo "vm_daemon is not running."
    rm -f "${PID_FILE}"
    return 0
  fi
  local pid
  pid="$(cat "${PID_FILE}")"
  kill "${pid}" 2>/dev/null || true
  for _ in 1 2 3 4 5; do
    if ! kill -0 "${pid}" 2>/dev/null; then
      break
    fi
    sleep 1
  done
  if kill -0 "${pid}" 2>/dev/null; then
    kill -9 "${pid}" 2>/dev/null || true
  fi
  rm -f "${PID_FILE}"
  echo "Stopped vm_daemon (PID ${pid})."
}

status_daemon() {
  if is_running; then
    local pid
    pid="$(cat "${PID_FILE}")"
    echo "vm_daemon is RUNNING (PID ${pid})."
    ps -p "${pid}" -o pid,etime,cmd 2>/dev/null || true
  else
    echo "vm_daemon is STOPPED."
  fi
  if [[ -f "${LOG_FILE}" ]]; then
    echo "--- Recent ${LOG_FILE} ---"
    tail -n 10 "${LOG_FILE}"
  fi
}

case "${ACTION}" in
  start)   start_daemon ;;
  stop)    stop_daemon ;;
  restart) stop_daemon; start_daemon ;;
  status)  status_daemon ;;
  *)
    echo "Usage: $0 {start|stop|restart|status}" >&2
    exit 1
    ;;
esac
