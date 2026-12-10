#!/usr/bin/env bash
# Render a systemd --user unit for the CURRENT user and this clone.
#
#   deploy/install-dashboard.sh [--dry-run] [--enable]
#
# Writes ~/.config/systemd/user/ctb-dashboard.service (idempotent: same input,
# same file). --dry-run prints it instead. Nothing is enabled or started unless
# --enable is given. The port comes from CTB_BIND_PORT (default 8420) -- each
# user on a shared server needs a different one.
#
# deploy/ctb-dashboard.service stays as the reference copy of the original
# single-user unit; this script is the source for every other user.

set -euo pipefail

DRY=0; ENABLE=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --enable) ENABLE=1 ;;
    *) echo "usage: $0 [--dry-run] [--enable]" >&2; exit 64 ;;
  esac
done

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
UV="$(command -v uv || true)"
if [ -z "$UV" ]; then
  echo "uv not found in PATH; install it first (https://docs.astral.sh/uv/)." >&2
  exit 1
fi
PORT="${CTB_BIND_PORT:-8420}"
case "$PORT" in ''|*[!0-9]*) echo "CTB_BIND_PORT must be a number: $PORT" >&2; exit 64 ;; esac

UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="$UNIT_DIR/ctb-dashboard.service"

render() {
  cat <<UNIT_EOF
[Unit]
Description=Claude-CTB Dashboard (ctb-dashboard, port ${PORT})
After=network.target

[Service]
Type=simple
WorkingDirectory=${REPO}/ctb-dashboard
Environment=PATH=${HOME}/bin:${HOME}/.local/bin:${HOME}/.npm-global/bin:$(dirname "$UV"):/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin
Environment=CTB_BIND_PORT=${PORT}
# Secret and other settings: this clone's own .env (never share it between users).
# systemd does not strip inline comments: no 'KEY=value  # comment' lines.
EnvironmentFile=-${REPO}/.env
ExecStart=${UV} run ctb-dashboard
Restart=always
RestartSec=5
# 78 = port already taken (see server.py): retrying cannot fix it.
RestartPreventExitStatus=78
KillMode=control-group

[Install]
WantedBy=default.target
UNIT_EOF
}

if [ "$DRY" -eq 1 ]; then
  echo "# would write: $UNIT"
  render
  exit 0
fi

mkdir -p "$UNIT_DIR"
render > "$UNIT.tmp"
mv "$UNIT.tmp" "$UNIT"
echo "wrote $UNIT"

if [ "$ENABLE" -eq 1 ]; then
  systemctl --user daemon-reload
  systemctl --user enable --now ctb-dashboard.service
else
  echo "not enabled. Run: systemctl --user daemon-reload && systemctl --user enable --now ctb-dashboard.service"
  echo "(for the service to survive logout: loginctl enable-linger \$USER)"
fi
