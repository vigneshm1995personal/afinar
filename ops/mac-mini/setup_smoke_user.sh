#!/usr/bin/env bash
# Idempotent setup for the dedicated macOS `afinar-smoke` user and LaunchDaemon.
#
# Run as an admin with sudo on the Mac mini:
#   sudo bash ops/mac-mini/setup_smoke_user.sh
#
# What this script does:
#   1. Creates the isolated standard macOS user `afinar-smoke` (no admin group).
#   2. Creates restricted directories (config 0700, state 0700, keyed-workspace 0700, logs 0750).
#   3. Copies `scripts/live_smoke_worker.py` into `/Users/afinar-smoke/bin/live_smoke_worker.py`.
#   4. Renders and installs `/Library/LaunchDaemons/com.afinar.live-smoke.plist`.
#   5. Prints the remaining manual sign-in steps (agent CLIs, afinar keys, GitHub token).

set -euo pipefail

SMOKE_USER="${SMOKE_USER:-afinar-smoke}"
SMOKE_FULLNAME="${SMOKE_FULLNAME:-Afinar Live Smoke Worker}"
GITHUB_REPO="${GITHUB_REPO:-vigneshm1995personal/afinar}"
SMOKE_HOME="/Users/${SMOKE_USER}"
BIN_DIR="${SMOKE_HOME}/bin"
CONFIG_DIR="${SMOKE_HOME}/.config/afinar-live-smoke"
STATE_DIR="${SMOKE_HOME}/.local/state/afinar-live-smoke"
KEYED_ROOT="${SMOKE_HOME}/keyed-workspace"
LOG_DIR="${SMOKE_HOME}/logs"
TOKEN_FILE="${CONFIG_DIR}/github_token"
PLIST_DEST="/Library/LaunchDaemons/com.afinar.live-smoke.plist"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
WORKER_SRC="${REPO_ROOT}/scripts/live_smoke_worker.py"
PLIST_TEMPLATE="${SCRIPT_DIR}/com.afinar.live-smoke.plist.template"

# Resolve a Python >= 3.11.4 interpreter (sudo's secure_path omits /opt/homebrew/bin
# and falls back to macOS's system Python 3.9, which cannot run the worker).
resolve_python311() {
  local cand
  for cand in \
    "${PYTHON_BIN:-}" \
    /opt/homebrew/bin/python3.12 \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3.12 \
    /usr/local/bin/python3 \
    "$(command -v python3 2>/dev/null || true)"; do
    if [[ -n "${cand}" && -x "${cand}" ]]; then
      if "${cand}" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11, 4) else 1)' >/dev/null 2>&1; then
        echo "${cand}"
        return 0
      fi
    fi
  done
  return 1
}

if ! PYTHON_BIN="$(resolve_python311)"; then
  echo "error: Python >= 3.11.4 is required (macOS /usr/bin/python3 3.9 is unsupported)." >&2
  echo "Install Homebrew python@3.12 or pass PYTHON_BIN=/path/to/python3.12." >&2
  exit 1
fi
echo "[ok] Using Python interpreter: ${PYTHON_BIN}"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "error: this setup script is for macOS (Darwin) only." >&2
  exit 1
fi

if [[ "${EUID}" -ne 0 ]]; then
  echo "error: run with sudo: sudo bash ops/mac-mini/setup_smoke_user.sh" >&2
  exit 1
fi

if [[ ! -f "${WORKER_SRC}" ]]; then
  echo "error: worker script not found at ${WORKER_SRC}" >&2
  exit 1
fi

# 1. Create dedicated standard macOS user if it does not exist yet.
if id -u "${SMOKE_USER}" >/dev/null 2>&1; then
  echo "[ok] macOS user '${SMOKE_USER}' already exists."
else
  echo "[+] Creating dedicated standard macOS user '${SMOKE_USER}'..."
  # Find the next free UID >= 550 so it never collides with personal accounts.
  NEXT_UID="$(dscl . -list /Users UniqueID | awk '{print $2}' | sort -n | awk 'BEGIN{u=550} $1>=u{u=$1+1} END{print u}')"
  dscl . -create "/Users/${SMOKE_USER}"
  dscl . -create "/Users/${SMOKE_USER}" UserShell /bin/zsh
  dscl . -create "/Users/${SMOKE_USER}" RealName "${SMOKE_FULLNAME}"
  dscl . -create "/Users/${SMOKE_USER}" UniqueID "${NEXT_UID}"
  dscl . -create "/Users/${SMOKE_USER}" PrimaryGroupID 20
  dscl . -create "/Users/${SMOKE_USER}" NFSHomeDirectory "${SMOKE_HOME}"
  dscl . -create "/Users/${SMOKE_USER}" Password "*"
  dscl . -create "/Users/${SMOKE_USER}" IsHidden 1
  createhomedir -c -u "${SMOKE_USER}" >/dev/null 2>&1 || mkdir -p "${SMOKE_HOME}"
  chown -R "${SMOKE_USER}:staff" "${SMOKE_HOME}"
  chmod 700 "${SMOKE_HOME}"
  echo "[ok] Created user '${SMOKE_USER}' (uid=${NEXT_UID}, home=${SMOKE_HOME})."
fi

# 2. Create isolated directories with least-privilege permissions.
install -d -o "${SMOKE_USER}" -g staff -m 700 \
  "${BIN_DIR}" "${CONFIG_DIR}" "${STATE_DIR}" "${KEYED_ROOT}"
install -d -o "${SMOKE_USER}" -g staff -m 750 "${LOG_DIR}"

# 3. Install the worker script into the dedicated user's bin dir.
install -o "${SMOKE_USER}" -g staff -m 755 "${WORKER_SRC}" "${BIN_DIR}/live_smoke_worker.py"
echo "[ok] Installed ${BIN_DIR}/live_smoke_worker.py"

# 4. Render and install the LaunchDaemon plist (owned by root:wheel, mode 0644).
TMP_PLIST="$(mktemp)"
trap 'rm -f "${TMP_PLIST}"' EXIT
sed \
  -e "s|__SMOKE_USER__|${SMOKE_USER}|g" \
  -e "s|__PYTHON_BIN__|${PYTHON_BIN}|g" \
  -e "s|__WORKER_SCRIPT__|${BIN_DIR}/live_smoke_worker.py|g" \
  -e "s|__GITHUB_REPO__|${GITHUB_REPO}|g" \
  -e "s|__KEYED_ROOT__|${KEYED_ROOT}|g" \
  -e "s|__STATE_DIR__|${STATE_DIR}|g" \
  -e "s|__TOKEN_FILE__|${TOKEN_FILE}|g" \
  -e "s|__SMOKE_HOME__|${SMOKE_HOME}|g" \
  -e "s|__LOG_DIR__|${LOG_DIR}|g" \
  "${PLIST_TEMPLATE}" > "${TMP_PLIST}"

plutil -lint "${TMP_PLIST}" >/dev/null
install -o root -g wheel -m 644 "${TMP_PLIST}" "${PLIST_DEST}"
echo "[ok] Installed ${PLIST_DEST}"

cat <<EOF

Next manual steps (run as '${SMOKE_USER}'):

1. Open a shell as ${SMOKE_USER} (isolated from your personal home & repos):
     sudo -u ${SMOKE_USER} -H /bin/zsh -l

2. Install uv + Python 3.12 and the three agent CLIs in ${SMOKE_HOME}/.local/bin,
   then sign into each CLI under ${SMOKE_USER}:
     cursor-agent login
     claude login
     codex login

3. Configure the keyed workspace for judge/agent keys:
     cd ${KEYED_ROOT}
     afinar keys set
     afinar judge provider set

4. Store the least-privilege fine-grained GitHub token (Repository: ${GITHUB_REPO},
   Permission: Commit statuses = Read and write; optionally Pull requests = Read and write
   for summary comments):
     umask 077 && cat > ${TOKEN_FILE} <<'TOKEN'
     <paste fine-grained PAT>
     TOKEN
     chmod 600 ${TOKEN_FILE}
   (Or store in ${SMOKE_USER}'s keychain:
     security add-generic-password -a ${SMOKE_USER} -s afinar-live-smoke-github-token -w '<token>')

5. Verify once manually, then enable (or reload) the LaunchDaemon:
     sudo -u ${SMOKE_USER} -H ${PYTHON_BIN} ${BIN_DIR}/live_smoke_worker.py \\
       --keyed-root ${KEYED_ROOT} --dry-run
     sudo launchctl bootout system ${PLIST_DEST} 2>/dev/null || true
     sudo launchctl bootstrap system ${PLIST_DEST}
     sudo launchctl kickstart -k system/com.afinar.live-smoke
EOF
