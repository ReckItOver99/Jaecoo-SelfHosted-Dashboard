#!/usr/bin/env bash
# Install or upgrade Jaecoo Web as a systemd service on Ubuntu 22.04 / 24.04.
#
#   sudo bash deploy/install.sh
#
# Safe to re-run: code in /opt/jaecoo is replaced, the venv is updated, and
# /var/lib/jaecoo (data) and /etc/jaecoo/jaecoo.env (config) are never overwritten.
set -euo pipefail

APP_USER="jaecoo"
APP_DIR="/opt/jaecoo"
DATA_DIR="/var/lib/jaecoo"
CONF_DIR="/etc/jaecoo"
CONF_FILE="${CONF_DIR}/jaecoo.env"
UNIT_NAME="jaecoo.service"
UNIT_DST="/etc/systemd/system/${UNIT_NAME}"

SRC_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"

log() { printf '==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[[ "${EUID}" -eq 0 ]] || die "run with sudo: sudo bash $0"
[[ -f "${SRC_DIR}/run.py" && -f "${SRC_DIR}/requirements.txt" && -d "${SRC_DIR}/app" ]] \
    || die "${SRC_DIR} doesn't look like the jaecoo project (run.py/app/ missing)"
[[ -f "${SRC_DIR}/deploy/jaecoo.service" ]] || die "missing ${SRC_DIR}/deploy/jaecoo.service"
[[ "${SRC_DIR}" != "${APP_DIR}" ]] || die "run this from the uploaded source copy, not from ${APP_DIR}"

# ── packages ──
need_pkgs=()
command -v python3 >/dev/null 2>&1 || need_pkgs+=(python3)
command -v rsync   >/dev/null 2>&1 || need_pkgs+=(rsync)
# python3 -m venv needs ensurepip, which Ubuntu ships in python3-venv
if ! python3 -c 'import ensurepip, venv' >/dev/null 2>&1; then
    need_pkgs+=(python3-venv)
fi
if [[ "${#need_pkgs[@]}" -gt 0 ]]; then
    log "Installing packages: ${need_pkgs[*]}"
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -q
    apt-get install -y -q "${need_pkgs[@]}"
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
    || die "python3 >= 3.10 required (found $(python3 --version 2>&1))"

# ── system user ──
if ! id -u "${APP_USER}" >/dev/null 2>&1; then
    log "Creating system user ${APP_USER}"
    useradd --system --user-group --home-dir "${DATA_DIR}" --no-create-home \
        --shell /usr/sbin/nologin "${APP_USER}"
fi

# ── stop the running service before replacing code (upgrade) ──
was_active=0
if systemctl is-active --quiet "${UNIT_NAME}"; then
    was_active=1
    log "Stopping ${UNIT_NAME} for upgrade"
    systemctl stop "${UNIT_NAME}"
fi

# ── code → /opt/jaecoo (root-owned, read-only to the service) ──
log "Installing app to ${APP_DIR}"
install -d -m 0755 -o root -g root "${APP_DIR}"
# --delete removes files dropped from the project; excluded paths (.venv, .env, …)
# are neither copied nor deleted.
rsync -a --delete --chown=root:root --chmod=D755,F644 \
    --exclude='/.venv/' \
    --exclude='/.env' \
    --exclude='/.git/' \
    --exclude='/.pytest_cache/' \
    --exclude='__pycache__/' \
    --exclude='*.pyc' \
    --exclude='*.db' \
    --exclude='*.db-wal' \
    --exclude='*.db-shm' \
    --exclude='token.json' \
    "${SRC_DIR}/" "${APP_DIR}/"
if [[ -e "${APP_DIR}/.env" ]]; then
    printf 'warning: %s exists and is read by the app (env vars still win). Config belongs in %s.\n' \
        "${APP_DIR}/.env" "${CONF_FILE}" >&2
fi

# ── venv ──
VENV="${APP_DIR}/.venv"
if [[ -x "${VENV}/bin/python" ]] && ! "${VENV}/bin/python" -c 'import sys' >/dev/null 2>&1; then
    log "Existing venv is broken (python upgraded?); recreating"
    rm -rf -- "${VENV}"
fi
if [[ ! -x "${VENV}/bin/python" ]]; then
    log "Creating venv"
    python3 -m venv "${VENV}"
fi
log "Installing Python requirements (without pytest)"
req_tmp="$(mktemp)"
trap 'rm -f -- "${req_tmp}"' EXIT
grep -viE '^[[:space:]]*pytest([^A-Za-z0-9_-]|$)' "${APP_DIR}/requirements.txt" > "${req_tmp}" || true
"${VENV}/bin/python" -m pip install -q --upgrade pip
"${VENV}/bin/python" -m pip install -q --upgrade -r "${req_tmp}"
# Pre-compile bytecode: the service runs with a read-only /opt.
"${VENV}/bin/python" -m compileall -q "${APP_DIR}/app" "${APP_DIR}/vendor" "${APP_DIR}/run.py" >/dev/null || true
chown -R root:root "${APP_DIR}"

# ── data dir ──
log "Preparing ${DATA_DIR}"
install -d -m 0700 -o "${APP_USER}" -g "${APP_USER}" "${DATA_DIR}"
chown -R "${APP_USER}:${APP_USER}" "${DATA_DIR}"
chmod 0700 "${DATA_DIR}"

# ── config (never overwritten) ──
install -d -m 0700 -o root -g root "${CONF_DIR}"
created_conf=0
if [[ ! -e "${CONF_FILE}" ]]; then
    log "Creating ${CONF_FILE} from .env.example"
    install -m 0600 -o root -g root "${APP_DIR}/.env.example" "${CONF_FILE}"
    created_conf=1
else
    log "Keeping existing ${CONF_FILE}"
fi
# systemd (root) reads it; the app gets the values as env vars.
chown root:root "${CONF_FILE}"
chmod 0600 "${CONF_FILE}"

conf_get() { sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "${CONF_FILE}" | tail -n 1 | tr -d '\r"'"'"; }
pw="$(conf_get WEB_PASSWORD)"
host="$(conf_get WEB_HOST)"
if [[ -n "${host}" && "${host}" != "127.0.0.1" && "${host}" != "localhost" && "${host}" != "::1" ]]; then
    printf 'warning: WEB_HOST=%s in %s. Use 127.0.0.1 and reach it via tailscale serve.\n' \
        "${host}" "${CONF_FILE}" >&2
fi

# ── systemd unit ──
log "Installing ${UNIT_DST}"
install -m 0644 -o root -g root "${SRC_DIR}/deploy/jaecoo.service" "${UNIT_DST}"
systemctl daemon-reload
systemctl enable "${UNIT_NAME}" >/dev/null

started=0
if [[ "${#pw}" -ge 8 ]]; then
    log "Starting ${UNIT_NAME}"
    systemctl reset-failed "${UNIT_NAME}" >/dev/null 2>&1 || true
    systemctl restart "${UNIT_NAME}"
    started=1
elif [[ "${was_active}" -eq 1 ]]; then
    printf 'warning: WEB_PASSWORD is not set (8+ chars) in %s; service left stopped.\n' "${CONF_FILE}" >&2
fi

port="$(conf_get WEB_PORT)"
port="${port:-8765}"

cat <<EOF

Done.
  code:    ${APP_DIR}
  data:    ${DATA_DIR}   (token, DB, certs, session key; back this up)
  config:  ${CONF_FILE}
  service: ${UNIT_NAME} ($( [[ "${started}" -eq 1 ]] && echo started || echo "not started" ))

Next steps:
EOF
if [[ "${created_conf}" -eq 1 || "${started}" -eq 0 ]]; then
    cat <<EOF
  1. Edit the config: sudo nano ${CONF_FILE}
     Set JAECOO_EMAIL, JAECOO_PIN and WEB_PASSWORD (8+ chars). Keep WEB_HOST=127.0.0.1.
     (Migrating from Windows? Copy the old data into ${DATA_DIR} first; see deploy/migrate.md.)
  2. Start it:  sudo systemctl restart ${UNIT_NAME}
EOF
fi
cat <<EOF
  - Publish on your tailnet over HTTPS (once; persists across reboots):
      sudo tailscale serve --bg --https=443 http://127.0.0.1:${port}
      tailscale serve status
  - Logs:    journalctl -u ${UNIT_NAME%.service} -f
  - Upgrade: copy the new source over, then re-run: sudo bash deploy/install.sh
EOF
