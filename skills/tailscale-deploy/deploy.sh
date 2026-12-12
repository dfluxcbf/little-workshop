#!/usr/bin/env bash
# Build-before-stop deploy of a local web server, exposed with `tailscale serve`.
# Usage (inside the project's git checkout):
#   APP=myapp PORT=8765 COMMAND="myapp serve --port 8765" INSTALL="pip install ." ./deploy.sh deploy [commit]
#   APP=myapp PORT=8765 ./deploy.sh status|stop
# Optional: HTTPS_PORT (443), MATCH (pkill -f pattern, default COMMAND), READY_TIMEOUT (120),
#           HEALTH_URL (GET must answer < 400), KEEP_WORKTREES (2), NO_TAILSCALE=1.
set -euo pipefail

: "${APP:?set APP (unit name)}"; : "${PORT:?set PORT}"
HTTPS_PORT="${HTTPS_PORT:-443}"; READY_TIMEOUT="${READY_TIMEOUT:-120}"; MATCH="${MATCH:-${COMMAND:-}}"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/deploy-$APP"; mkdir -p "$STATE"
KEEP="${KEEP_WORKTREES:-2}"

listening() { (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; }
wait_for() { # wait_for <up|down> <timeout>
  local want=$1 end=$((SECONDS + $2))
  while :; do
    if listening; then [[ $want == up ]] && return 0; else [[ $want == down ]] && return 0; fi
    (( SECONDS >= end )) && return 1; sleep 1
  done
}
healthy() {
  if [[ -n "${HEALTH_URL:-}" ]]; then
    local code; code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$HEALTH_URL" || echo 000)
    [[ $code -ge 200 && $code -lt 400 ]]
  else listening; fi
}

stop_server() { # stop_server  (leaves the tailscale mapping alone)
  systemctl --user stop "$APP" 2>/dev/null || true
  systemctl --user reset-failed "$APP" 2>/dev/null || true
  if [[ -n "$MATCH" ]] && pgrep -f -- "$MATCH" >/dev/null 2>&1; then
    pkill -TERM -f -- "$MATCH" || true
    for _ in $(seq 30); do pgrep -f -- "$MATCH" >/dev/null 2>&1 || break; sleep 1; done
    pkill -KILL -f -- "$MATCH" 2>/dev/null || true
  fi
  wait_for down 30 || { echo "port $PORT still in use after stop" >&2; return 1; }
}

launch() { # launch <dir>
  systemd-run --user --collect --unit="$APP" \
    --property=Restart=on-failure --property=RestartSec=1 \
    --working-directory="$1" --setenv=PATH="$HOME/.local/bin:$PATH" \
    -- bash -c "$COMMAND"
  wait_for up "$READY_TIMEOUT" || { echo "$APP did not listen on $PORT within ${READY_TIMEOUT}s (journalctl --user -u $APP)" >&2; return 1; }
}

expose() {
  [[ "${NO_TAILSCALE:-}" == 1 ]] && return 0
  command -v tailscale >/dev/null || { echo "tailscale not installed: not exposed"; return 0; }
  tailscale serve --bg --https="$HTTPS_PORT" "http://127.0.0.1:$PORT" \
    || echo "WARNING: tailscale serve failed (MagicDNS + HTTPS certs enabled in the admin console?)" >&2
}

deploy() {
  : "${COMMAND:?set COMMAND}"; : "${INSTALL:?set INSTALL}"
  local commit sha dir last
  commit=$(git rev-parse "${1:-HEAD}"); sha=${commit:0:12}
  dir="${TMPDIR:-/tmp}/deploy-$APP-$sha"
  rm -rf "$dir"; git worktree prune
  git worktree add --detach "$dir" "$commit" >/dev/null
  echo "building $sha in $dir"
  if ! (cd "$dir" && bash -c "$INSTALL"); then
    echo "install failed; the running version was left untouched" >&2
    git worktree remove --force "$dir"; return 1
  fi
  last=$(cat "$STATE/confirmed" 2>/dev/null || true)
  stop_server; launch "$dir"
  if healthy || { sleep 2; healthy; }; then
    echo "$sha" > "$STATE/confirmed"; echo "$dir" > "$STATE/dir-$sha"; expose; echo "deployed $sha"
  else
    echo "health check failed for $sha" >&2
    if [[ -n "$last" && -d "$(cat "$STATE/dir-$last" 2>/dev/null)" ]]; then
      echo "rolling back to $last" >&2; stop_server; launch "$(cat "$STATE/dir-$last")"; return 1
    fi
    echo "no confirmed version to roll back to; leaving $sha running" >&2; return 1
  fi
  # keep the newest $KEEP worktrees (the older one serves a rollback)
  ls -dt "${TMPDIR:-/tmp}"/deploy-"$APP"-* 2>/dev/null | tail -n +$((KEEP + 1)) | while read -r old; do
    git worktree remove --force "$old" 2>/dev/null || rm -rf "$old"
  done
}

status() {
  echo "unit:       $(systemctl --user is-active "$APP" 2>/dev/null || true)"
  echo "listening:  $(listening && echo yes || echo no)"
  echo "confirmed:  $(cat "$STATE/confirmed" 2>/dev/null || echo none)"
  if command -v tailscale >/dev/null; then
    tailscale serve status 2>/dev/null | grep -q "127.0.0.1:$PORT" && echo "tailscale:  mapped" || echo "tailscale:  not mapped"
  else echo "tailscale:  not installed"; fi
}

case "${1:-}" in
  deploy) shift; deploy "${1:-HEAD}" ;;
  stop) stop_server; command -v tailscale >/dev/null && [[ "${NO_TAILSCALE:-}" != 1 ]] && tailscale serve --https="$HTTPS_PORT" off || true ;;
  status) status ;;
  *) echo "usage: APP=... PORT=... COMMAND=... INSTALL=... $0 deploy [commit] | status | stop" >&2; exit 2 ;;
esac
