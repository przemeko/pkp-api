#!/usr/bin/env bash
# Idempotent LXC deploy for pkp-api. Run as root (or via sudo).
# Never prints /etc/pkp-api.env or PLK_API_KEY.
set -euo pipefail

APP_DIR=/opt/pkp-api
ENV_FILE=/etc/pkp-api.env
UNIT_SRC="${APP_DIR}/deploy/pkp-api.service"
UNIT_DST=/etc/systemd/system/pkp-api.service
WATCH_SERVICE_SRC="${APP_DIR}/deploy/pkp-api-timetable-watch.service"
WATCH_SERVICE_DST=/etc/systemd/system/pkp-api-timetable-watch.service
WATCH_TIMER_SRC="${APP_DIR}/deploy/pkp-api-timetable-watch.timer"
WATCH_TIMER_DST=/etc/systemd/system/pkp-api-timetable-watch.timer
PYTHON_DIR=/opt/uv-python
UV_BIN=/usr/local/bin/uv
SERVICE_USER=pkp-api
HEALTH_URL=http://127.0.0.1:8000/health

if [[ "$(id -u)" -ne 0 ]]; then
  echo "deploy.sh must be run as root" >&2
  exit 1
fi

if [[ ! -d "${APP_DIR}" ]]; then
  echo "missing ${APP_DIR}" >&2
  exit 1
fi

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "missing ${ENV_FILE}" >&2
  exit 1
fi

if [[ ! -d "${APP_DIR}/.git" ]]; then
  echo "${APP_DIR} is not a git checkout" >&2
  exit 1
fi

if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  echo "missing system user ${SERVICE_USER}" >&2
  exit 1
fi

if [[ ! -x "${UV_BIN}" ]]; then
  if command -v uv >/dev/null 2>&1; then
    UV_BIN="$(command -v uv)"
  else
    echo "uv not found at /usr/local/bin/uv or on PATH" >&2
    exit 1
  fi
fi

case "${UV_BIN}" in
  /root/*|/home/*)
    echo "uv resolves to ${UV_BIN}; install uv system-wide at /usr/local/bin/uv" >&2
    exit 1
    ;;
esac

if [[ ! -d "${PYTHON_DIR}" ]]; then
  echo "missing ${PYTHON_DIR}; create it and install Python 3.12 with UV_PYTHON_INSTALL_DIR=${PYTHON_DIR}" >&2
  exit 1
fi

run_as_app() {
  runuser -u "${SERVICE_USER}" -- env \
    HOME="${APP_DIR}" \
    PATH="/usr/local/bin:/usr/bin:/bin" \
    UV_PYTHON_INSTALL_DIR="${PYTHON_DIR}" \
    UV_PYTHON_PREFERENCE=only-managed \
    UV_CACHE_DIR="${APP_DIR}/.cache/uv" \
    GIT_TERMINAL_PROMPT=0 \
    "$@"
}

# Re-exec after pull so this run uses the updated unit file and script.
if [[ "${PKP_API_DEPLOY_AFTER_PULL:-}" != "1" ]]; then
  run_as_app git -C "${APP_DIR}" pull --ff-only
  exec env PKP_API_DEPLOY_AFTER_PULL=1 "${APP_DIR}/deploy/deploy.sh"
fi

if [[ ! -f "${UNIT_SRC}" ]]; then
  echo "missing ${UNIT_SRC}" >&2
  exit 1
fi

if [[ ! -f "${WATCH_SERVICE_SRC}" ]]; then
  echo "missing ${WATCH_SERVICE_SRC}" >&2
  exit 1
fi

if [[ ! -f "${WATCH_TIMER_SRC}" ]]; then
  echo "missing ${WATCH_TIMER_SRC}" >&2
  exit 1
fi

install -d -o "${SERVICE_USER}" -g "${SERVICE_USER}" -m 755 "${APP_DIR}/.cache/uv"
cd "${APP_DIR}"
run_as_app "${UV_BIN}" sync --frozen --no-dev --python-preference only-managed

python_real="$(readlink -f "${APP_DIR}/.venv/bin/python")"
case "${python_real}" in
  "${PYTHON_DIR}"/*) ;;
  *)
    echo "venv python resolves to ${python_real}; expected a managed interpreter under ${PYTHON_DIR}" >&2
    echo "ProtectHome=true hides /root and /home from the service" >&2
    exit 1
    ;;
esac

if [[ ! -x "${APP_DIR}/.venv/bin/uvicorn" ]]; then
  echo "missing ${APP_DIR}/.venv/bin/uvicorn after uv sync" >&2
  exit 1
fi

install -m 644 "${UNIT_SRC}" "${UNIT_DST}"
systemctl daemon-reload

if ! systemctl restart pkp-api; then
  echo "pkp-api failed to restart" >&2
  journalctl -u pkp-api -n 30 --no-pager >&2
  exit 1
fi

health_body=""
healthy=0
for _ in 1 2 3 4 5; do
  if health_body="$(curl -fsS "${HEALTH_URL}")"; then
    healthy=1
    break
  fi
  sleep 1
done

if [[ "${healthy}" -ne 1 ]]; then
  echo "health check failed: ${HEALTH_URL}" >&2
  journalctl -u pkp-api -n 30 --no-pager >&2
  exit 1
fi

install -m 644 "${WATCH_SERVICE_SRC}" "${WATCH_SERVICE_DST}"
install -m 644 "${WATCH_TIMER_SRC}" "${WATCH_TIMER_DST}"
systemctl daemon-reload
systemctl enable --now pkp-api-timetable-watch.timer

printf '%s\n' "${health_body}"
exit 0
