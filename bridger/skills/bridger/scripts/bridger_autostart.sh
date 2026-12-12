#!/usr/bin/env bash
# Bridger v2.3 — Idempotent Zero-Touch Auto-Start Guard
# Safely ensures the `antigem-bridge` tmux watcher and local UI server (127.0.0.1:8788)
# are running whenever an AntiGem session or shell opens.
#
# - Honors BRIDGER_AUTOSTART=0 in ~/.antigem_bridge/.env as an instant kill-switch.
# - Uses non-blocking flock so concurrent shells/MCP boots never spawn duplicates.
# - Emits zero output unless --verbose is passed (safe for MCP & shell RC).

set -euo pipefail

LOCAL_DIR="${LOCAL_BRIDGE_DIR:-$HOME/.antigem_bridge}"
ENV_FILE="${BRIDGE_ENV_FILE:-$LOCAL_DIR/.env}"
VERBOSE=0
FORCE_RESTART=0
for _arg in "$@"; do
  case "$_arg" in
    --verbose|-v) VERBOSE=1 ;;
    --restart|-r) FORCE_RESTART=1 ;;
  esac
done

_log() {
  if [[ "$VERBOSE" -eq 1 ]]; then
    printf '[bridger_autostart] %s\n' "$*" >&2
  fi
}

# Read BRIDGER_AUTOSTART & BRIDGER_UI_PORT from .env if not already set in environment
_read_env_var() {
  local key="$1"
  local default_val="$2"
  if [[ -n "${!key:-}" ]]; then
    printf '%s' "${!key}"
    return 0
  fi
  if [[ -f "$ENV_FILE" ]]; then
    local line="" val=""
    while IFS= read -r line || [[ -n "$line" ]]; do
      line="${line%$'\r'}"
      line="${line#"${line%%[![:space:]]*}"}"
      [[ -z "$line" || "$line" == \#* ]] && continue
      [[ "$line" == export\ * ]] && line="${line#export }"
      if [[ "$line" == "$key="* ]]; then
        val="${line#*=}"
        val="${val#"${val%%[![:space:]]*}"}"
        val="${val%"${val##*[![:space:]]}"}"
        if [[ ${#val} -ge 2 ]]; then
          if [[ ( "${val:0:1}" == '"' && "${val: -1}" == '"' ) || ( "${val:0:1}" == "'" && "${val: -1}" == "'" ) ]]; then
            val="${val:1:${#val}-2}"
          fi
        fi
        printf '%s' "$val"
        return 0
      fi
    done < "$ENV_FILE"
  fi
  printf '%s' "$default_val"
}

AUTOSTART="$(_read_env_var BRIDGER_AUTOSTART 1)"
if [[ "$AUTOSTART" == "0" || "${AUTOSTART,,}" == "false" || "${AUTOSTART,,}" == "off" ]]; then
  _log "Disabled via BRIDGER_AUTOSTART=$AUTOSTART"
  exit 0
fi

WATCHER="$LOCAL_DIR/antigem_watcher.sh"
UI_SERVER="$LOCAL_DIR/bridger_ui_server.py"
UI_PORT="$(_read_env_var BRIDGER_UI_PORT 8788)"
if ! [[ "$UI_PORT" =~ ^[0-9]+$ ]]; then
  UI_PORT=8788
fi

if [[ ! -f "$WATCHER" ]]; then
  _log "Watcher not installed at $WATCHER; skipping."
  exit 0
fi

# Fast-path check before acquiring lock: verify tmux session AND live watcher process + fresh heartbeat
_watcher_heartbeat_fresh() {
  local hb="$LOCAL_DIR/watcher_heartbeat.json"
  [[ -f "$hb" ]] || return 0
  python3 - "$hb" <<'PY' >/dev/null 2>&1
import json, sys, time
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    ep = int(data.get("last_poll_epoch") or 0)
    # Allow up to 180s before treating heartbeat as stale
    sys.exit(0 if (time.time() - ep) <= 180 else 1)
except Exception:
    sys.exit(0)
PY
}

_watcher_alive() {
  command -v tmux >/dev/null 2>&1 && tmux has-session -t antigem-bridge 2>/dev/null || return 1
  if command -v pgrep >/dev/null 2>&1; then
    pgrep -f "antigem_watcher\.sh" >/dev/null 2>&1 || return 1
  fi
  _watcher_heartbeat_fresh || return 1
  return 0
}

_ui_alive() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsS --max-time 1 "http://127.0.0.1:${UI_PORT}/api/health" >/dev/null 2>&1
  else
    python3 -c "import socket,sys; s=socket.socket(); s.settimeout(0.5); sys.exit(0 if s.connect_ex(('127.0.0.1', ${UI_PORT}))==0 else 1)" 2>/dev/null
  fi
}

if [[ "$FORCE_RESTART" -eq 0 ]] && _watcher_alive && _ui_alive; then
  _log "Already running (tmux antigem-bridge + UI port $UI_PORT)."
  exit 0
fi

mkdir -p "$LOCAL_DIR"
LOCK_FILE="$LOCAL_DIR/autostart.lock"

_resolve_rclone_remote() {
  if [[ -n "${RCLONE_REMOTE:-}" ]]; then
    printf '%s' "$RCLONE_REMOTE"
    return 0
  fi
  local env_file="$LOCAL_DIR/.env"
  if [[ -f "$env_file" ]]; then
    local val=""
    val="$(grep -E '^[[:space:]]*(export[[:space:]]+)?RCLONE_REMOTE=' "$env_file" | tail -n 1 | sed -E 's/^[[:space:]]*(export[[:space:]]+)?RCLONE_REMOTE=//' | tr -d '
' | sed -E 's/^[[:space:]]+|[[:space:]]+$//g; s/^"(.*)"$/\1/; s/^'"'"'(.*)'"'"'$/\1/')"
    if [[ -n "$val" ]]; then
      printf '%s' "$val"
      return 0
    fi
  fi
  printf 'gdrive'
}

_rclone_remote_ready() {
  local remote
  remote="$(_resolve_rclone_remote)"
  local base_remote="${remote%%,*}"
  rclone listremotes 2>/dev/null | grep -q "^${base_remote}:" || return 1
  if command -v python3 >/dev/null 2>&1; then
    python3 - "$base_remote" <<'PY' >/dev/null 2>&1
import json, subprocess, sys
remote = sys.argv[1]
try:
    raw = subprocess.check_output(["rclone", "config", "dump"], stderr=subprocess.DEVNULL, text=True, timeout=5)
    cfg = json.loads(raw or "{}")
    sec = cfg.get(remote) or {}
    tok_raw = sec.get("token")
    if not tok_raw:
        sys.exit(1)
    tok = json.loads(tok_raw) if isinstance(tok_raw, str) else tok_raw
    if not isinstance(tok, dict) or not (tok.get("access_token") or tok.get("refresh_token")):
        sys.exit(1)
except Exception:
    sys.exit(1)
PY
    return $?
  fi
  rclone config show "$base_remote" 2>/dev/null | grep -q '"refresh_token"\|"access_token"'
}

_start_services() {
  # Only start watcher if rclone remote has a valid OAuth token (avoid error loops on partial/brand-new installs)
  if [[ "$FORCE_RESTART" -eq 1 ]] || ! _watcher_alive; then
    if command -v tmux >/dev/null 2>&1 && command -v rclone >/dev/null 2>&1; then
      if _rclone_remote_ready; then
        tmux kill-session -t antigem-bridge 2>/dev/null || true
        tmux new-session -d -s antigem-bridge "WORKSPACE_DIR=\"$HOME\" LOCAL_BRIDGE_DIR=\"$LOCAL_DIR\" \"$WATCHER\"" </dev/null >/dev/null 2>&1 || true
        _log "Started tmux session 'antigem-bridge'."
      else
        _log "rclone remote '$(_resolve_rclone_remote):' missing or has empty OAuth token; skipping watcher start (visit http://127.0.0.1:$UI_PORT/setup)."
      fi
    fi
  fi

  if ([[ "$FORCE_RESTART" -eq 1 ]] || ! _ui_alive) && [[ -f "$UI_SERVER" ]] && command -v python3 >/dev/null 2>&1; then
    if command -v tmux >/dev/null 2>&1; then
      tmux kill-session -t bridger-ui 2>/dev/null || true
      tmux new-session -d -s bridger-ui "LOCAL_BRIDGE_DIR=\"$LOCAL_DIR\" python3 \"$UI_SERVER\" --port \"$UI_PORT\" >>\"$LOCAL_DIR/ui_server.log\" 2>&1" </dev/null >/dev/null 2>&1 || true
      _log "Started bridger_ui_server.py in tmux session 'bridger-ui' on 127.0.0.1:$UI_PORT."
    else
      nohup python3 "$UI_SERVER" --port "$UI_PORT" </dev/null >>"$LOCAL_DIR/ui_server.log" 2>&1 &
      _log "Started bridger_ui_server.py on 127.0.0.1:$UI_PORT."
    fi
  fi
}

if command -v flock >/dev/null 2>&1; then
  (
    flock -n 9 || exit 0
    _start_services
  ) 9>"$LOCK_FILE"
else
  _start_services
fi

exit 0
