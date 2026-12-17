#!/usr/bin/env bash
# Bridger v2.6 — Idempotent Zero-Touch Auto-Start & Self-Healing Guard
# Safely ensures the `antigem-bridge` watcher and local UI server (127.0.0.1:8788)
# are running whenever an AntiGem session, MCP server, or shell opens.
#
# - Honors BRIDGER_AUTOSTART=0 in ~/.antigem_bridge/.env as an instant kill-switch.
# - Uses non-blocking flock so concurrent shells/MCP boots never spawn duplicates.
# - Verifies actual watcher PID + fresh heartbeat (not just an empty tmux session).
# - Falls back to detached setsid/nohup if tmux is unavailable or fails.
# - Emits zero stdout/stderr unless --verbose is passed (safe for MCP & shell RC),
#   while logging diagnostics to ~/.antigem_bridge/autostart.log.

set -euo pipefail

# Ensure Termux / AntiGem / standard bin paths are available in non-interactive shells & MCP boots
for _bin_dir in \
  "/data/user/0/ai.antigem/files/usr/bin" \
  "/data/data/com.termux/files/usr/bin" \
  "$HOME/.local/bin" \
  "/usr/local/bin" \
  "/usr/bin" \
  "/bin"; do
  if [[ -d "$_bin_dir" && ":$PATH:" != *":$_bin_dir:"* ]]; then
    export PATH="$_bin_dir:$PATH"
  fi
done

LOCAL_DIR="${LOCAL_BRIDGE_DIR:-$HOME/.antigem_bridge}"
ENV_FILE="${BRIDGE_ENV_FILE:-$LOCAL_DIR/.env}"
mkdir -p "$LOCAL_DIR"
AUTOSTART_LOG="$LOCAL_DIR/autostart.log"

VERBOSE=0
FORCE_RESTART=0
ON_APP_OPEN=0
for _arg in "$@"; do
  case "$_arg" in
    --verbose|-v) VERBOSE=1 ;;
    --restart|-r) FORCE_RESTART=1 ;;
    --on-app-open) ON_APP_OPEN=1 ;;
  esac
done

_log() {
  local stamp
  stamp="$(date -u +"%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || echo "now")"
  printf '[%s] [bridger_autostart] %s\n' "$stamp" "$*" >>"$AUTOSTART_LOG" 2>/dev/null || true
  if [[ "$VERBOSE" -eq 1 ]]; then
    printf '[bridger_autostart] %s\n' "$*" >&2
  fi
}

# Pure-bash .env reader (safe under set -euo pipefail; never uses grep)
_read_env_var() {
  local key="$1"
  local default_val="$2"
  if [[ -n "${!key:-}" ]]; then
    printf '%s' "${!key}"
    return 0
  fi
  if [[ -f "$ENV_FILE" ]]; then
    local line="" val="" found=0 last_val=""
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
        last_val="$val"
        found=1
      fi
    done < "$ENV_FILE"
    if [[ "$found" -eq 1 ]]; then
      printf '%s' "$last_val"
      return 0
    fi
  fi
  printf '%s' "$default_val"
}

AUTOSTART="$(_read_env_var BRIDGER_AUTOSTART 1)"
if [[ "$AUTOSTART" == "0" || "${AUTOSTART,,}" == "false" || "${AUTOSTART,,}" == "off" ]]; then
  _log "Disabled via BRIDGER_AUTOSTART=$AUTOSTART"
  exit 0
fi

if [[ "$ON_APP_OPEN" -eq 1 ]]; then
  AUTO_RESTART_OPEN="$(_read_env_var BRIDGER_AUTO_RESTART_ON_OPEN 1)"
  if [[ "$AUTO_RESTART_OPEN" == "0" || "${AUTO_RESTART_OPEN,,}" == "false" || "${AUTO_RESTART_OPEN,,}" == "off" ]]; then
    _log "App-open auto-restart disabled via BRIDGER_AUTO_RESTART_ON_OPEN=$AUTO_RESTART_OPEN"
    exit 0
  fi
  COOLDOWN_SECS="$(_read_env_var BRIDGER_OPEN_RESTART_COOLDOWN 10)"
  STAMP_FILE="$LOCAL_DIR/.last_open_restart"
  NOW_EPOCH="$(date +%s 2>/dev/null || echo 0)"
  if [[ -f "$STAMP_FILE" ]]; then
    LAST_EPOCH="$(cat "$STAMP_FILE" 2>/dev/null || echo 0)"
    if [[ "$NOW_EPOCH" =~ ^[0-9]+$ && "$LAST_EPOCH" =~ ^[0-9]+$ && "$COOLDOWN_SECS" =~ ^[0-9]+$ ]]; then
      if (( NOW_EPOCH - LAST_EPOCH < COOLDOWN_SECS )); then
        _log "App-open restart skipped (cooldown ${COOLDOWN_SECS}s)"
        exit 0
      fi
    fi
  fi
  printf '%s
' "$NOW_EPOCH" > "$STAMP_FILE" 2>/dev/null || true
  FORCE_RESTART=1
  _log "AntiGem opened/reopened -> triggering Bridger auto-restart"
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

_watcher_heartbeat_fresh() {
  local hb="$LOCAL_DIR/watcher_heartbeat.json"
  [[ -f "$hb" ]] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  python3 - "$hb" <<'PY' >/dev/null 2>&1
import json, sys, time
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    ep = int(data.get("last_poll_epoch") or 0)
    sys.exit(0 if (time.time() - ep) <= 180 else 1)
except Exception:
    sys.exit(0)
PY
}

_watcher_pid_alive() {
  local pid_file="$LOCAL_DIR/watcher.pid"
  if [[ -f "$pid_file" ]]; then
    local pid=""
    pid="$(tr -dc '0-9' < "$pid_file" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
    return 1
  fi
  # Legacy fallback if watcher.pid doesn't exist yet
  if command -v tmux >/dev/null 2>&1 && tmux has-session -t antigem-bridge 2>/dev/null; then
    if command -v pgrep >/dev/null 2>&1; then
      pgrep -f "antigem_watcher\.sh" >/dev/null 2>&1 && return 0 || return 1
    fi
    return 0
  fi
  return 1
}

_watcher_alive() {
  _watcher_pid_alive || return 1
  _watcher_heartbeat_fresh || return 1
  return 0
}

_ui_alive() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsS --max-time 1 "http://127.0.0.1:${UI_PORT}/api/health" >/dev/null 2>&1
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c "import socket,sys; s=socket.socket(); s.settimeout(0.5); sys.exit(0 if s.connect_ex(('127.0.0.1', ${UI_PORT}))==0 else 1)" 2>/dev/null
  else
    return 1
  fi
}

if [[ "$FORCE_RESTART" -eq 0 ]] && _watcher_alive && _ui_alive; then
  _log "Already running (watcher PID alive + fresh heartbeat + UI port $UI_PORT)."
  exit 0
fi

LOCK_FILE="$LOCAL_DIR/autostart.lock"

_rclone_remote_ready() {
  command -v rclone >/dev/null 2>&1 || return 1
  local remote=""
  remote="$(_read_env_var RCLONE_REMOTE gdrive)"
  [[ -n "$remote" ]] || remote="gdrive"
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

_stop_watcher() {
  if command -v tmux >/dev/null 2>&1; then
    tmux kill-session -t antigem-bridge 2>/dev/null || true
  fi
  if [[ -f "$LOCAL_DIR/watcher.pid" ]]; then
    local old_pid=""
    old_pid="$(tr -dc '0-9' < "$LOCAL_DIR/watcher.pid" 2>/dev/null || true)"
    if [[ -n "$old_pid" ]] && kill -0 "$old_pid" 2>/dev/null; then
      kill "$old_pid" 2>/dev/null || true
      sleep 0.5
    fi
    rm -f "$LOCAL_DIR/watcher.pid"
  fi
}

_start_watcher() {
  chmod +x "$WATCHER" 2>/dev/null || true
  _stop_watcher

  local started=0
  if command -v tmux >/dev/null 2>&1; then
    local tmux_err=""
    if tmux_err="$(tmux new-session -d -s antigem-bridge "WORKSPACE_DIR=\"$HOME\" LOCAL_BRIDGE_DIR=\"$LOCAL_DIR\" bash \"$WATCHER\" 2>&1 | tee -a \"$LOCAL_DIR/watcher.log\"" 2>&1 9>&-)"; then
      sleep 1
      if tmux has-session -t antigem-bridge 2>/dev/null; then
        started=1
        _log "Started watcher in tmux session 'antigem-bridge'."
      else
        _log "tmux session 'antigem-bridge' exited immediately; falling back to detached background process."
      fi
    else
      _log "tmux new-session failed (${tmux_err:-unknown}); falling back to detached background process."
    fi
  fi

  if [[ "$started" -eq 0 ]]; then
    if command -v setsid >/dev/null 2>&1; then
      WORKSPACE_DIR="$HOME" LOCAL_BRIDGE_DIR="$LOCAL_DIR" setsid bash "$WATCHER" >>"$LOCAL_DIR/watcher.log" 2>&1 </dev/null 9>&- &
    else
      WORKSPACE_DIR="$HOME" LOCAL_BRIDGE_DIR="$LOCAL_DIR" nohup bash "$WATCHER" >>"$LOCAL_DIR/watcher.log" 2>&1 </dev/null 9>&- &
    fi
    _log "Started watcher as detached background process (pid $!)."
  fi
}

_start_services() {
  # Trim autostart.log so it stays compact
  if [[ -f "$AUTOSTART_LOG" ]] && [[ "$(wc -l < "$AUTOSTART_LOG" 2>/dev/null || echo 0)" -gt 300 ]]; then
    tail -n 150 "$AUTOSTART_LOG" > "${AUTOSTART_LOG}.tmp" 2>/dev/null && mv "${AUTOSTART_LOG}.tmp" "$AUTOSTART_LOG" 2>/dev/null || true
  fi

  if [[ "$FORCE_RESTART" -eq 1 ]] || ! _watcher_alive; then
    if ! command -v rclone >/dev/null 2>&1; then
      _log "rclone not found on PATH ($PATH); cannot start watcher."
    elif _rclone_remote_ready; then
      _start_watcher
    else
      local rem
      rem="$(_read_env_var RCLONE_REMOTE gdrive)"
      _log "rclone remote '${rem:-gdrive}:' missing or has empty OAuth token; skipping watcher start (visit http://127.0.0.1:$UI_PORT/setup)."
    fi
  fi

  if ([[ "$FORCE_RESTART" -eq 1 ]] || ! _ui_alive) && [[ -f "$UI_SERVER" ]] && command -v python3 >/dev/null 2>&1; then
    if command -v tmux >/dev/null 2>&1; then
      tmux kill-session -t bridger-ui 2>/dev/null || true
      tmux new-session -d -s bridger-ui "LOCAL_BRIDGE_DIR=\"$LOCAL_DIR\" python3 \"$UI_SERVER\" --port \"$UI_PORT\" >>\"$LOCAL_DIR/ui_server.log\" 2>&1" </dev/null >/dev/null 2>&1 9>&- || true
      _log "Started bridger_ui_server.py in tmux session 'bridger-ui' on 127.0.0.1:$UI_PORT."
    else
      nohup python3 "$UI_SERVER" --port "$UI_PORT" </dev/null >>"$LOCAL_DIR/ui_server.log" 2>&1 9>&- &
      _log "Started bridger_ui_server.py on 127.0.0.1:$UI_PORT."
    fi
  fi
}

if command -v flock >/dev/null 2>&1; then
  (
    if flock -w 5 9; then
      _start_services
    elif [[ "$FORCE_RESTART" -eq 1 ]]; then
      _log "Lock $LOCK_FILE busy after 5s; forcing --restart anyway."
      _start_services
    else
      _log "Lock $LOCK_FILE busy after 5s; skipping concurrent autostart."
    fi
  ) 9>"$LOCK_FILE"
else
  _start_services
fi

exit 0
