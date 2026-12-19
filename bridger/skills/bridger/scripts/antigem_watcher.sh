#!/usr/bin/env bash
set -euo pipefail

# AntiGem <-> Google Drive Bridge Watcher
# Polls gdrive:AntiGem_Bridge/inbox for .md/.txt prompt files,
# dispatches up to MAX_WORKERS parallel workers (via AntiGem Chat UI or CLI),
# and uploads results to outbox/.

# Ensure Termux / AntiGem / standard bin paths are available in non-interactive boots
for _bin_dir in   "/data/user/0/ai.antigem/files/usr/bin"   "/data/data/com.termux/files/usr/bin"   "$HOME/.local/bin"   "/usr/local/bin"   "/usr/bin"   "/bin"; do
  if [[ -d "$_bin_dir" && ":$PATH:" != *":$_bin_dir:"* ]]; then
    export PATH="$_bin_dir:$PATH"
  fi
done

LOCAL_DIR="${LOCAL_BRIDGE_DIR:-$HOME/.antigem_bridge}"
ENV_FILE="${BRIDGE_ENV_FILE:-$LOCAL_DIR/.env}"

# Termux-safe TMPDIR: Android AntiGem cannot use /tmp
if [[ -z "${TMPDIR:-}" ]]; then
  if [[ -d "/data/user/0/ai.antigem/files/usr/tmp" ]]; then
    export TMPDIR="/data/user/0/ai.antigem/files/usr/tmp"
  elif [[ -d "$LOCAL_DIR/tmp" ]] || mkdir -p "$LOCAL_DIR/tmp" 2>/dev/null; then
    export TMPDIR="$LOCAL_DIR/tmp"
  fi
fi

_DRIVE_BRIDGE_DIR_ENV_SET=0
[[ "${DRIVE_BRIDGE_DIR+x}" == "x" ]] && _DRIVE_BRIDGE_DIR_ENV_SET=1

_load_env_defaults() {
  local env_path="$1"
  [[ -f "$env_path" ]] || return 0
  local raw="" key="" val=""
  while IFS= read -r raw || [[ -n "$raw" ]]; do
    raw="${raw%$'\r'}"
    raw="${raw#"${raw%%[![:space:]]*}"}"
    [[ -z "$raw" || "$raw" == \#* ]] && continue
    [[ "$raw" == export\ * ]] && raw="${raw#export }"
    [[ "$raw" != *=* ]] && continue
    key="${raw%%=*}"
    val="${raw#*=}"
    key="${key%"${key##*[![:space:]]}"}"
    val="${val#"${val%%[![:space:]]*}"}"
    val="${val%"${val##*[![:space:]]}"}"
    if [[ ${#val} -ge 2 ]]; then
      if [[ ( "${val:0:1}" == '"' && "${val: -1}" == '"' ) || ( "${val:0:1}" == "'" && "${val: -1}" == "'" ) ]]; then
        val="${val:1:${#val}-2}"
      fi
    fi
    case "$key" in
      RCLONE_REMOTE)    if [[ -z "${RCLONE_REMOTE:-}" ]]; then RCLONE_REMOTE="$val"; fi ;;
      DRIVE_BRIDGE_DIR) if [[ "$_DRIVE_BRIDGE_DIR_ENV_SET" -eq 0 ]]; then DRIVE_BRIDGE_DIR="$val"; _DRIVE_BRIDGE_DIR_ENV_SET=1; fi ;;
      REPLY_MODE)    if [[ -z "${REPLY_MODE:-}" ]]; then REPLY_MODE="${val,,}"; fi ;;
      AGENT_BIN)     if [[ -z "${AGENT_BIN:-}" ]]; then AGENT_BIN="${val,,}"; fi ;;
      POLL_INTERVAL)    if [[ -z "${POLL_INTERVAL:-}" ]]; then POLL_INTERVAL="$val"; fi ;;
      MAX_WORKERS)      if [[ -z "${MAX_WORKERS:-}" ]]; then MAX_WORKERS="$val"; fi ;;
      ALERT_ON_ERROR)       if [[ -z "${ALERT_ON_ERROR:-}" ]]; then ALERT_ON_ERROR="$val"; fi ;;
      ALERT_USE_DONE_TAG)   if [[ -z "${ALERT_USE_DONE_TAG:-}" ]]; then ALERT_USE_DONE_TAG="$val"; fi ;;
      CHATS_SYNC_EVERY)     if [[ -z "${CHATS_SYNC_EVERY:-}" ]]; then CHATS_SYNC_EVERY="$val"; fi ;;
      EMAIL_FORMAT)         if [[ -z "${EMAIL_FORMAT:-}" ]]; then EMAIL_FORMAT="${val,,}"; fi ;;
      OUTBOX_ARCHIVE_HOURS) if [[ -z "${OUTBOX_ARCHIVE_HOURS:-}" ]]; then OUTBOX_ARCHIVE_HOURS="$val"; fi ;;
      KEEP_JARVIS_UI_CHAT)  if [[ -z "${KEEP_JARVIS_UI_CHAT:-}" ]]; then KEEP_JARVIS_UI_CHAT="$val"; fi ;;
      BRIDGER_ALL_AGENTS_IN_UI) if [[ -z "${BRIDGER_ALL_AGENTS_IN_UI:-}" ]]; then BRIDGER_ALL_AGENTS_IN_UI="$val"; fi ;;
      BRIDGER_MIRROR_ZERO_TOKEN_CHATS) if [[ -z "${BRIDGER_MIRROR_ZERO_TOKEN_CHATS:-}" ]]; then BRIDGER_MIRROR_ZERO_TOKEN_CHATS="$val"; fi ;;
      BRIDGER_REUSE_PROJECT_CHAT) if [[ -z "${BRIDGER_REUSE_PROJECT_CHAT:-}" ]]; then BRIDGER_REUSE_PROJECT_CHAT="$val"; fi ;;
      BASH_TASK_TIMEOUT) if [[ -z "${BASH_TASK_TIMEOUT:-}" ]]; then BASH_TASK_TIMEOUT="$val"; fi ;;
      TASK_HEARTBEAT_SECS) if [[ -z "${TASK_HEARTBEAT_SECS:-}" ]]; then TASK_HEARTBEAT_SECS="$val"; fi ;;
      WATCHER_ERROR_REPORT_SECS) if [[ -z "${WATCHER_ERROR_REPORT_SECS:-}" ]]; then WATCHER_ERROR_REPORT_SECS="$val"; fi ;;
    esac
  done < "$env_path"
}

_load_env_defaults "$ENV_FILE"

REMOTE_NAME="${RCLONE_REMOTE:-gdrive}"
BRIDGE_ROOT="${DRIVE_BRIDGE_DIR-AntiGem_Bridge}"
_bridge_root_clean="${BRIDGE_ROOT#/}"
_bridge_root_clean="${_bridge_root_clean%/}"
if [[ -n "$_bridge_root_clean" ]]; then
  BRIDGER_REMOTE_ROOT="${REMOTE_NAME}:${_bridge_root_clean}/"
else
  BRIDGER_REMOTE_ROOT="${REMOTE_NAME}:"
fi
export RCLONE_REMOTE="$REMOTE_NAME"
export DRIVE_BRIDGE_DIR="$BRIDGE_ROOT"
export BRIDGER_REMOTE_ROOT
export BRIDGER_REMOTE_PREFIX="$BRIDGER_REMOTE_ROOT"
export GIT_TERMINAL_PROMPT="${GIT_TERMINAL_PROMPT:-0}"
export GCM_INTERACTIVE="${GCM_INTERACTIVE:-never}"
BASH_TASK_TIMEOUT="${BASH_TASK_TIMEOUT:-600}"
TASK_HEARTBEAT_SECS="${TASK_HEARTBEAT_SECS:-180}"
WATCHER_ERROR_REPORT_SECS="${WATCHER_ERROR_REPORT_SECS:-1800}"
[[ "$BASH_TASK_TIMEOUT" =~ ^[0-9]+$ ]] || BASH_TASK_TIMEOUT=600
[[ "$TASK_HEARTBEAT_SECS" =~ ^[0-9]+$ ]] || TASK_HEARTBEAT_SECS=180
[[ "$WATCHER_ERROR_REPORT_SECS" =~ ^[0-9]+$ ]] || WATCHER_ERROR_REPORT_SECS=1800
POLL_INTERVAL="${POLL_INTERVAL:-10}"
WORKSPACE_DIR="${WORKSPACE_DIR:-$HOME}"

# Supported reply modes (drive | email | both; default: drive)
REPLY_MODE="${REPLY_MODE:-drive}"
REPLY_MODE="${REPLY_MODE,,}"
case "$REPLY_MODE" in
  drive|email|both) ;;
  *) REPLY_MODE="drive" ;;
esac

# Supported agent commands (override with AGENT_BIN env var or .env):
#   claude   -> claude -p "<prompt>"
#   codex    -> codex exec "<prompt>"
#   agy      -> jarvis_runner.py (UI-only mode; zero headless CLI fallback)
#   opencode -> opencode run "<prompt>"
AGENT_BIN="${AGENT_BIN:-agy}"
MAX_WORKERS="${MAX_WORKERS:-3}"
ALERT_ON_ERROR="${ALERT_ON_ERROR:-1}"
ALERT_USE_DONE_TAG="${ALERT_USE_DONE_TAG:-1}"
EMAIL_FORMAT="${EMAIL_FORMAT:-minimal}"
EMAIL_FORMAT="${EMAIL_FORMAT,,}"
case "$EMAIL_FORMAT" in
  minimal|verbose) ;;
  *) EMAIL_FORMAT="minimal" ;;
esac
OUTBOX_ARCHIVE_HOURS="${OUTBOX_ARCHIVE_HOURS:-24}"
if ! [[ "$OUTBOX_ARCHIVE_HOURS" =~ ^[1-9][0-9]*$ ]]; then
  OUTBOX_ARCHIVE_HOURS=24
fi
CHATS_SYNC_EVERY="${CHATS_SYNC_EVERY:-6}"
SHOW_IN_UI="1"
export KEEP_JARVIS_UI_CHAT="${KEEP_JARVIS_UI_CHAT:-1}"
export BRIDGER_ALL_AGENTS_IN_UI="${BRIDGER_ALL_AGENTS_IN_UI:-1}"
export BRIDGER_MIRROR_ZERO_TOKEN_CHATS="${BRIDGER_MIRROR_ZERO_TOKEN_CHATS:-1}"
export BRIDGER_REUSE_PROJECT_CHAT="${BRIDGER_REUSE_PROJECT_CHAT:-1}"
JARVIS_RUNNER="${JARVIS_RUNNER:-$LOCAL_DIR/jarvis_runner.py}"
DIRECT_MCP_RUNNER="${DIRECT_MCP_RUNNER:-$LOCAL_DIR/direct_mcp_runner.py}"
BRIDGER_HARNESS="${BRIDGER_HARNESS:-$LOCAL_DIR/bridger_harness.py}"
BRIDGER_REPO_MAP="${BRIDGER_REPO_MAP:-$LOCAL_DIR/bridger_repo_map.py}"
BRIDGER_BOARD="${BRIDGER_BOARD:-$LOCAL_DIR/bridger_board.py}"
BRIDGER_LEDGER="${BRIDGER_LEDGER:-$LOCAL_DIR/bridger_ledger.py}"
GMAIL_PUSH="${GMAIL_PUSH:-$LOCAL_DIR/gmail_push.py}"
BRIDGER_UI_SERVER="${BRIDGER_UI_SERVER:-$LOCAL_DIR/bridger_ui_server.py}"
BRIDGER_UI_PORT="${BRIDGER_UI_PORT:-8788}"
BRIDGER_UI_AUTOSTART="${BRIDGER_UI_AUTOSTART:-1}"
DEFAULT_BRIDGE_PROJECT="${DEFAULT_BRIDGE_PROJECT:-Gemini Bridge}"

if ! [[ "$MAX_WORKERS" =~ ^[1-9][0-9]*$ ]]; then
  MAX_WORKERS=3
fi

if ! [[ "$CHATS_SYNC_EVERY" =~ ^[1-9][0-9]*$ ]]; then
  CHATS_SYNC_EVERY=6
fi

mkdir -p "$LOCAL_DIR/inbox" "$LOCAL_DIR/processing" "$LOCAL_DIR/done" "$LOCAL_DIR/outbox" "$LOCAL_DIR/batches" "$LOCAL_DIR/chats" "$LOCAL_DIR/logs/raw"

_trim_ws() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

parse_task_file() {
  local file_path="$1"
  local prompt_out_file="$2"
  local line=""
  local trimmed=""
  local line_num=0
  local in_fence=0
  local emitted_content=0
  local saw_header=0

  local saw_reply=0
  TASK_MODE="agent"
  TASK_AGENT="$AGENT_BIN"
  TASK_AGENT_EXPLICIT=0
  TASK_PROJECT=""
  TASK_REPLY="$REPLY_MODE"
  TASK_NOTIFY="none"
  TASK_CHAT=""
  TASK_TO_EMAIL=""
  TASK_HOP=""
  TASK_BATCH_ID=""
  TASK_BATCH_TOTAL=""
  TASK_PHASE="act"
  TASK_VERIFY=""
  TASK_CHECKPOINT="1"
  TASK_WORKTREE=""
  TASK_ALLOW_DANGEROUS="0"
  TASK_SWARM="0"
  TASK_BUNDLE=""
  TASK_CWD=""
  TASK_ELEVATE="none"
  : > "$prompt_out_file"

  while IFS= read -r line || [[ -n "$line" ]]; do
    line_num=$((line_num + 1))
    line="${line%$'\r'}"

    if [[ "$emitted_content" -eq 0 && "$line_num" -le 15 && "$in_fence" -eq 0 ]]; then
      if [[ "$line" =~ ^[[:space:]]*\`\`\` ]]; then
        in_fence=1
      elif [[ "$line" =~ ^#[[:space:]]*MODE:[[:space:]]*(bash|mcp|agent|harness|BASH|MCP|AGENT|HARNESS)[[:space:]]*$ ]]; then
        TASK_MODE="${BASH_REMATCH[1],,}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*AGENT:[[:space:]]*(none|agy|claude|codex|opencode|NONE|AGY|CLAUDE|CODEX|OPENCODE)[[:space:]]*$ ]]; then
        TASK_AGENT="${BASH_REMATCH[1],,}"
        TASK_AGENT_EXPLICIT=1
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*PHASE:[[:space:]]*(plan|act|PLAN|ACT)[[:space:]]*$ ]]; then
        TASK_PHASE="${BASH_REMATCH[1],,}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*VERIFY:[[:space:]]*(.+)$ ]]; then
        trimmed="$(_trim_ws "${BASH_REMATCH[1]}")"
        if [[ -n "$trimmed" ]]; then
          TASK_VERIFY="$trimmed"
          saw_header=1
          continue
        fi
      elif [[ "$line" =~ ^#[[:space:]]*CHECKPOINT:[[:space:]]*(0|1)[[:space:]]*$ ]]; then
        TASK_CHECKPOINT="${BASH_REMATCH[1]}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*WORKTREE:[[:space:]]*([A-Za-z0-9._/-]+)[[:space:]]*$ ]]; then
        TASK_WORKTREE="${BASH_REMATCH[1]}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*ALLOW_DANGEROUS:[[:space:]]*(0|1)[[:space:]]*$ ]]; then
        TASK_ALLOW_DANGEROUS="${BASH_REMATCH[1]}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*SWARM:[[:space:]]*(0|1)[[:space:]]*$ ]]; then
        TASK_SWARM="${BASH_REMATCH[1]}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*BUNDLE:[[:space:]]*(.+)$ ]]; then
        trimmed="$(_trim_ws "${BASH_REMATCH[1]}")"
        if [[ -n "$trimmed" ]]; then
          TASK_BUNDLE="$trimmed"
          saw_header=1
          continue
        fi
      elif [[ "$line" =~ ^#[[:space:]]*CWD:[[:space:]]*(.+)$ ]]; then
        trimmed="$(_trim_ws "${BASH_REMATCH[1]}")"
        if [[ -n "$trimmed" ]]; then
          TASK_CWD="$trimmed"
          saw_header=1
          continue
        fi
      elif [[ "$line" =~ ^#[[:space:]]*ELEVATE:[[:space:]]*(none|adb|shizuku|root|NONE|ADB|SHIZUKU|ROOT)[[:space:]]*$ ]]; then
        TASK_ELEVATE="${BASH_REMATCH[1],,}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*REPLY:[[:space:]]*(drive|email|both|DRIVE|EMAIL|BOTH)[[:space:]]*$ ]]; then
        TASK_REPLY="${BASH_REMATCH[1],,}"
        saw_reply=1
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*PROJECT:[[:space:]]*(.+)$ ]]; then
        trimmed="$(_trim_ws "${BASH_REMATCH[1]}")"
        if [[ -n "$trimmed" ]]; then
          TASK_PROJECT="$trimmed"
          saw_header=1
          continue
        fi
      elif [[ "$line" =~ ^#[[:space:]]*NOTIFY:[[:space:]]*(none|email|NONE|EMAIL)[[:space:]]*$ ]]; then
        TASK_NOTIFY="${BASH_REMATCH[1],,}"
        if [[ "$saw_reply" -eq 0 ]]; then
          if [[ "$TASK_NOTIFY" == "email" ]]; then
            TASK_REPLY="both"
          else
            TASK_REPLY="drive"
          fi
        fi
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*CHAT:[[:space:]]*([a-zA-Z0-9_-]+)[[:space:]]*$ ]]; then
        TASK_CHAT="${BASH_REMATCH[1]}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*(TO_EMAIL|to_email):[[:space:]]*([^[:space:]]+@[^[:space:]]+\.[^[:space:]]+)[[:space:]]*$ ]]; then
        TASK_TO_EMAIL="${BASH_REMATCH[2]}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*HOP:[[:space:]]*([0-9]+)[[:space:]]*/[[:space:]]*([0-9]+)[[:space:]]*$ ]]; then
        TASK_HOP="${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"
        saw_header=1
        continue
      elif [[ "$line" =~ ^#[[:space:]]*BATCH:[[:space:]]*([A-Za-z0-9._-]+)[[:space:]]+([1-9][0-9]*)[[:space:]]*$ ]]; then
        TASK_BATCH_ID="${BASH_REMATCH[1]}"
        TASK_BATCH_TOTAL="${BASH_REMATCH[2]}"
        saw_header=1
        continue
      fi
    fi

    if [[ "$saw_header" -eq 1 && "$emitted_content" -eq 0 && "$line" =~ ^[[:space:]]*$ ]]; then
      continue
    fi

    emitted_content=1
    printf '%s\n' "$line" >> "$prompt_out_file"
  done < "$file_path"
}

run_agent() {
  local agent_name="$1"
  local prompt_file="$2"
  local task_title="$3"
  local task_project="${4:-$DEFAULT_BRIDGE_PROJECT}"
  local task_workdir="${5:-$WORKSPACE_DIR}"
  local task_run_mode="${6:-agent}"
  local task_elevate="${7:-none}"
  local task_chat="${8:-}"
  local prompt_text=""
  cd "$task_workdir"
  if [[ "$agent_name" == "agy" || ( "$BRIDGER_ALL_AGENTS_IN_UI" == "1" && ( "$agent_name" == "claude" || "$agent_name" == "codex" || "$agent_name" == "opencode" ) ) ]]; then
    if [[ ! -f "$JARVIS_RUNNER" ]]; then
      if [[ "$agent_name" == "agy" ]]; then
        echo "[AntiGem Bridge] ERROR: Jarvis UI runner not found at $JARVIS_RUNNER (UI-only mode; headless fallback disabled)" >&2
        return 1
      fi
    else
      local ui_rc=0
      local tmp_out
      local tmp_err
      tmp_out="$(mktemp)"
      tmp_err="$(mktemp)"
      if python3 "$JARVIS_RUNNER" --agent "$agent_name" --mode "$task_run_mode" --title "$task_title" --project "$task_project" --cwd "$task_workdir" --elevate "$task_elevate" --chat "$task_chat" --prompt-file "$prompt_file" >"$tmp_out" 2>"$tmp_err"; then
        cat "$tmp_out"
        rm -f "$tmp_out" "$tmp_err"
        return 0
      else
        ui_rc=$?
        if [[ -s "$tmp_out" ]]; then
          cat "$tmp_out"
        fi
        if [[ "$agent_name" == "agy" ]]; then
          echo "[AntiGem Bridge] Jarvis UI runner failed (exit_code=$ui_rc); UI-only mode enabled (no headless CLI fallback)." >&2
          if [[ -s "$tmp_err" ]]; then
            echo "[AntiGem Bridge] jarvis_runner.py stderr:" >&2
            cat "$tmp_err" >&2
          fi
          rm -f "$tmp_out" "$tmp_err"
          return "$ui_rc"
        fi
        echo "[AntiGem Bridge] Jarvis UI runner failed for $agent_name (exit_code=$ui_rc); falling back to CLI." >&2
        rm -f "$tmp_out" "$tmp_err"
      fi
    fi
  fi

  case "$agent_name" in
    claude)
      prompt_text="$(cat "$prompt_file")"
      claude -p "$prompt_text"
      ;;
    codex)
      prompt_text="$(cat "$prompt_file")"
      codex exec "$prompt_text"
      ;;
    opencode)
      prompt_text="$(cat "$prompt_file")"
      opencode run "$prompt_text"
      ;;
    *)
      prompt_text="$(cat "$prompt_file")"
      "$agent_name" "$prompt_text"
      ;;
  esac
}

resolve_project_workdir() {
  local requested_project="$1"
  python3 - "$JARVIS_RUNNER" "$requested_project" <<'PY'
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("jarvis_runner", sys.argv[1])
if spec is None or spec.loader is None:
    print(f"Cannot load jarvis_runner from {sys.argv[1]}", file=sys.stderr)
    sys.exit(1)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
try:
    name, path = mod.resolve_project_dir(sys.argv[2])
except Exception as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(1)
print(name)
print(path)
PY
}

run_bash() {
  local script_file="$1"
  local task_workdir="${2:-$WORKSPACE_DIR}"
  local unwrapped_tmp
  unwrapped_tmp="$(mktemp)"

  if ! python3 - "$script_file" "$unwrapped_tmp" <<'PY'
import sys

with open(sys.argv[1], "r", encoding="utf-8") as f:
    raw = f.read()

stripped = raw.strip()
if stripped.startswith("```"):
    lines = stripped.splitlines()
    if len(lines) >= 2 and lines[0].lstrip().startswith("```") and lines[-1].strip() == "```":
        stripped = "\n".join(lines[1:-1]).strip()

if not stripped:
    sys.exit(1)

with open(sys.argv[2], "w", encoding="utf-8") as f:
    f.write(stripped + "\n")
PY
  then
    rm -f "$unwrapped_tmp"
    echo "[AntiGem Bridge] ERROR: Empty bash task body" >&2
    return 1
  fi

  if [[ ! -d "$task_workdir" ]]; then
    rm -f "$unwrapped_tmp"
    echo "[AntiGem Bridge] ERROR: Bash workdir does not exist: $task_workdir" >&2
    return 1
  fi

  local syntax_err=""
  if ! syntax_err="$(bash -n "$unwrapped_tmp" 2>&1)"; then
    rm -f "$unwrapped_tmp"
    echo "[AntiGem Bridge] ERROR: Bash syntax error:" >&2
    printf '%s\n' "$syntax_err" >&2
    return 2
  fi

  local rc=0
  if [[ "${BASH_TASK_TIMEOUT:-0}" -gt 0 ]] && command -v timeout >/dev/null 2>&1; then
    (
      cd "$task_workdir" || exit $?
      timeout --kill-after=10 "${BASH_TASK_TIMEOUT}" bash -euo pipefail "$unwrapped_tmp"
    ) 2>&1 || rc=$?
    if [[ "$rc" -eq 124 || "$rc" -eq 137 ]]; then
      echo "[AntiGem Bridge] ERROR: Bash task timed out after ${BASH_TASK_TIMEOUT}s (workdir: $task_workdir)." >&2
    fi
  else
    (
      cd "$task_workdir" || exit $?
      bash -euo pipefail "$unwrapped_tmp"
    ) 2>&1 || rc=$?
  fi
  rm -f "$unwrapped_tmp"
  return "$rc"
}

_ensure_nonzero_output() {
  local rc="$1"
  local current_out="$2"
  local base_name="$3"
  local task_mode="$4"
  local task_workdir="$5"
  if [[ "$rc" -ne 0 && -z "${current_out//[[:space:]]/}" ]]; then
    local diag_log=""
    local log_candidate=""
    local log_name=""
    for log_candidate in "$LOCAL_DIR/watcher.log" "$LOCAL_DIR/antigem_watcher.log"; do
      if [[ -f "$log_candidate" ]]; then
        diag_log="$(tail -n 30 "$log_candidate" 2>/dev/null || true)"
        log_name="$(basename "$log_candidate")"
        break
      fi
    done
    printf '[AntiGem Bridge] Diagnostic: Task %s (mode: %s, workdir: %s) exited with code %s and produced no stdout/stderr.\n'       "$base_name" "$task_mode" "$task_workdir" "$rc"
    printf 'Likely cause: a silent non-zero command (e.g. grep/test under set -euo pipefail) or an early shell setup error.\n'
    if [[ -n "$diag_log" ]]; then
      printf '\n--- Tail of %s ---\n%s\n' "$log_name" "$diag_log"
    fi
  else
    printf '%s' "$current_out"
  fi
}

run_mcp() {
  local payload_file="$1"
  local task_workdir="${2:-$WORKSPACE_DIR}"
  if [[ ! -f "$DIRECT_MCP_RUNNER" ]]; then
    echo "[AntiGem Bridge] ERROR: Direct MCP runner not found at $DIRECT_MCP_RUNNER" >&2
    return 1
  fi
  (
    cd "$task_workdir"
    python3 "$DIRECT_MCP_RUNNER" --payload-file "$payload_file"
  )
}

run_harness() {
  local body_file="$1"
  local task_workdir="${2:-$WORKSPACE_DIR}"
  local task_project="$3"
  local base_name="$4"
  local task_phase="$5"
  local task_agent="$6"
  local task_verify="$7"
  local task_checkpoint="$8"
  local task_worktree="$9"
  local allow_dangerous="${10:-0}"
  local task_swarm="${11:-0}"
  local task_elevate="${12:-none}"
  local task_chat="${13:-}"
  if [[ ! -f "$BRIDGER_HARNESS" ]]; then
    echo "[AntiGem Bridge] ERROR: Harness runner not found at $BRIDGER_HARNESS" >&2
    return 1
  fi
  local h_args=(
    run
    --workdir "$task_workdir"
    --project "$task_project"
    --task "$base_name"
    --body-file "$body_file"
    --phase "$task_phase"
    --agent "$task_agent"
    --checkpoint "$task_checkpoint"
    --jarvis-runner "$JARVIS_RUNNER"
    --sync-drive
  )
  if [[ -n "$task_verify" ]]; then
    h_args+=(--verify "$task_verify")
  fi
  if [[ -n "$task_worktree" ]]; then
    h_args+=(--worktree "$task_worktree")
  fi
  if [[ "$allow_dangerous" == "1" ]]; then
    h_args+=(--allow-dangerous)
  fi
  if [[ "$task_swarm" == "1" ]]; then
    h_args+=(--swarm)
  fi
  if [[ -n "$task_elevate" && "$task_elevate" != "none" ]]; then
    h_args+=(--elevate "$task_elevate")
  fi
  if [[ -n "$task_chat" ]]; then
    h_args+=(--chat "$task_chat")
  fi
  python3 "$BRIDGER_HARNESS" "${h_args[@]}"
}

_has_agent_output() {
  local text="$1"
  local line=""
  while IFS= read -r line; do
    line="$(_trim_ws "$line")"
    [[ -z "$line" ]] && continue
    if [[ "$line" == "[AntiGem Bridge]"* || "$line" == "[jarvis_runner]"* ]]; then
      continue
    fi
    return 0
  done <<< "$text"
  return 1
}

_notify_watcher_error() {
  local summary_text="$1"
  [[ "$ALERT_ON_ERROR" == "1" ]] || return 0
  [[ -f "$GMAIL_PUSH" ]] || return 0
  local body_tmp
  body_tmp="$(mktemp)"
  {
    echo "status=WATCHER_ERROR | remote=${BRIDGER_REMOTE_ROOT} | host=$(hostname 2>/dev/null || echo device)"
    echo ""
    printf '%s\n' "$summary_text"
    if [[ -f "$LOCAL_DIR/watcher_heartbeat.json" ]]; then
      echo ""
      echo "Heartbeat:"
      cat "$LOCAL_DIR/watcher_heartbeat.json" 2>/dev/null || true
    fi
  } > "$body_tmp"
  python3 "$GMAIL_PUSH"     --tag "AntiGem-Alert"     --subject-suffix "watcher-health-alert"     --body-file "$body_tmp"     --env-file "$ENV_FILE" >/dev/null 2>&1 || true
  rm -f "$body_tmp"
}

_start_task_watchdog() {
  local base_name="$1"
  local task_mode="$2"
  local task_project="$3"
  local task_workdir="$4"
  local task_chat="$5"
  local task_to_email="$6"
  local interval="${TASK_HEARTBEAT_SECS:-180}"
  [[ "$interval" -gt 0 ]] || return 0

  (
    local elapsed=0
    local status_file="${base_name%.*}_status.md"
    local status_tmp=""
    while true; do
      sleep "$interval"
      elapsed=$((elapsed + interval))
      local now_utc
      now_utc="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
      status_tmp="$(mktemp)"
      printf 'status=STILL_RUNNING | elapsed=%ss | task=%s | mode=%s | project=%s | workdir=%s | updated=%s\n'         "$elapsed" "$base_name" "$task_mode" "$task_project" "$task_workdir" "$now_utc" > "$status_tmp"
      rclone copyto "$status_tmp" "${BRIDGER_REMOTE_ROOT}running/$status_file" --quiet 2>/dev/null || true
      if [[ "$ALERT_ON_ERROR" == "1" && -f "$GMAIL_PUSH" ]]; then
        local g_args=(
          --tag "AntiGem-Alert"
          --subject-suffix "$base_name (running ${elapsed}s)"
          --body-file "$status_tmp"
          --env-file "$ENV_FILE"
        )
        [[ -n "$task_chat" ]] && g_args+=(--chat "$task_chat")
        [[ -n "$task_to_email" ]] && g_args+=(--to "$task_to_email")
        python3 "$GMAIL_PUSH" "${g_args[@]}" >/dev/null 2>&1 || true
      fi
      rm -f "$status_tmp"
    done
  ) &
  TASK_WATCHDOG_PID="$!"
}

_stop_task_watchdog() {
  local base_name="$1"
  if [[ -n "${TASK_WATCHDOG_PID:-}" ]]; then
    kill "$TASK_WATCHDOG_PID" 2>/dev/null || true
    wait "$TASK_WATCHDOG_PID" 2>/dev/null || true
    TASK_WATCHDOG_PID=""
  fi
  rclone deletefile "${BRIDGER_REMOTE_ROOT}running/${base_name%.*}_status.md" --quiet 2>/dev/null || true
}

notify_task_email() {
  local push_rc=0
  local base_name="$1"
  local outbox_file="$2"
  local task_project="$3"
  local task_agent="$4"
  local exit_code="$5"
  local task_hop="$6"
  local batch_id="$7"
  local batch_total="$8"
  local output="$9"
  local stamp="${10}"
  local task_mode="${11:-agent}"
  local task_chat="${12:-}"
  local force_tag="${13:-}"
  local task_to_email="${14:-}"

  if [[ ! -f "$GMAIL_PUSH" ]]; then
    echo "[AntiGem Bridge] Warning: gmail_push.py not found at $GMAIL_PUSH; skipping email notification" >&2
    return 1
  fi

  local summary_tmp
  summary_tmp="$(mktemp)"

  if [[ -z "$batch_id" || -n "$force_tag" || ( "$exit_code" -ne 0 && "$ALERT_ON_ERROR" == "1" ) ]]; then
    local tag="AntiGem-Done"
    if [[ -n "$force_tag" ]]; then
      tag="$force_tag"
    elif [[ "$exit_code" -ne 0 && "$ALERT_USE_DONE_TAG" != "1" ]]; then
      tag="AntiGem-Alert"
    elif [[ "$exit_code" -ne 0 && -n "$batch_id" ]]; then
      tag="AntiGem-Alert"
    fi

    local proj_slug task_stem
    proj_slug="$(printf '%s' "$task_project" | tr -cs 'A-Za-z0-9_-' '_' | sed 's/^_//;s/_$//')"
    [[ -n "$proj_slug" ]] || proj_slug="default"
    task_stem="${base_name%.*}"
    if [[ "$EMAIL_FORMAT" == "minimal" ]]; then
      local err_snip=""
      if [[ "$exit_code" -ne 0 ]]; then
        err_snip="$(printf '%s\n' "$output" | grep -m1 -E '(ERROR|error:|fatal:|Traceback|timed out|FAIL|Diagnostic:)' || printf '%s\n' "$output" | grep -m1 -v '^[[:space:]]*$' || true)"
        err_snip="$(printf '%s' "$err_snip" | tr '\r\n' ' ' | sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//')"
        err_snip="${err_snip:0:180}"
      fi
      if [[ -n "$err_snip" ]]; then
        printf 'exit=%s | task=%s | outbox=outbox/%s | board=workspaces/%s/BOARD.json | receipt=workspaces/%s/runs/%s.json | err=%s\n'           "$exit_code" "$base_name" "$outbox_file" "$proj_slug" "$proj_slug" "$task_stem" "$err_snip" > "$summary_tmp"
      else
        printf 'exit=%s | task=%s | outbox=outbox/%s | board=workspaces/%s/BOARD.json | receipt=workspaces/%s/runs/%s.json\n'           "$exit_code" "$base_name" "$outbox_file" "$proj_slug" "$proj_slug" "$task_stem" > "$summary_tmp"
      fi
    else
      local preview
      preview="$(printf '%s\n' "$output" | head -n 25)"
      {
        echo "Task: $base_name"
        echo "Outbox: ${BRIDGER_REMOTE_ROOT}outbox/$outbox_file"
        echo "Board: ${BRIDGER_REMOTE_ROOT}workspaces/$proj_slug/BOARD.json"
        echo "Receipt: ${BRIDGER_REMOTE_ROOT}workspaces/$proj_slug/runs/$task_stem.json"
        echo "Mode: $task_mode"
        echo "Workspace: $task_project"
        echo "Agent: $task_agent"
        echo "Exit Code: $exit_code"
        echo "Chat: ${task_chat:-n/a}"
        echo "Hop: ${task_hop:-n/a}"
        echo ""
        echo "Output Preview (first 25 lines):"
        echo "$preview"
      } > "$summary_tmp"
    fi

    local gmail_args=(
      --tag "$tag"
      --subject-suffix "$( [[ "$exit_code" -ne 0 ]] && echo "FAILED: " )$base_name (exit $exit_code)"
      --body-file "$summary_tmp"
      --env-file "$ENV_FILE"
    )
    if [[ -n "$task_chat" ]]; then
      gmail_args+=(--chat "$task_chat")
    fi
    if [[ -n "$task_to_email" ]]; then
      gmail_args+=(--to "$task_to_email")
    fi
    python3 "$GMAIL_PUSH" "${gmail_args[@]}" || push_rc=$?
    rm -f "$summary_tmp"
    return "$push_rc"
  fi

  local batch_dir="$LOCAL_DIR/batches/$batch_id"
  local items_dir="$batch_dir/items"
  local lock_file="$batch_dir/.lock"
  local notified_marker="$batch_dir/notified"
  mkdir -p "$items_dir"

  local batch_decision="HOLD:0"
  exec 200>"$lock_file"
  flock -x 200
  batch_decision="$(python3 - "$items_dir" "$notified_marker" "$summary_tmp" "$batch_id" "$batch_total" "$base_name" "$outbox_file" "$exit_code" "$task_project" "$task_hop" "$stamp" "${BRIDGER_REMOTE_ROOT}outbox" "$task_mode" "$task_chat" "$task_to_email" <<'PY'
import glob
import json
import os
import sys

(
    items_dir,
    notified_marker,
    summary_path,
    batch_id,
    batch_total_raw,
    task_name,
    outbox_file,
    exit_code_raw,
    workspace,
    hop,
    stamp,
    outbox_prefix,
    task_mode,
    chat,
    to_email,
) = sys.argv[1:]

batch_total = int(batch_total_raw)
exit_code = int(exit_code_raw)

item_path = os.path.join(items_dir, f"{task_name}.json")
tmp_item = f"{item_path}.tmp.{os.getpid()}"
record = {
    "task": task_name,
    "outbox_file": outbox_file,
    "mode": task_mode,
    "exit_code": exit_code,
    "workspace": workspace,
    "chat": chat,
    "to_email": to_email,
    "hop": hop,
    "timestamp": stamp,
}
with open(tmp_item, "w", encoding="utf-8") as f:
    json.dump(record, f, indent=2)
    f.write("\n")
os.replace(tmp_item, item_path)

items = []
for path in sorted(glob.glob(os.path.join(items_dir, "*.json"))):
    with open(path, "r", encoding="utf-8") as f:
        items.append(json.load(f))

completed_count = len(items)
chats = [item.get("chat", "") for item in items if item.get("chat")]
batch_chat = chat or (chats[0] if chats else "")
to_emails = [item.get("to_email", "") for item in items if item.get("to_email")]
batch_to_email = to_email or (to_emails[0] if to_emails else "")

if not os.path.exists(notified_marker) and completed_count >= batch_total:
    with open(notified_marker, "w", encoding="utf-8") as f:
        f.write(
            f"notified_at={stamp}\ncompleted={completed_count}\ntotal={batch_total}\nchat={batch_chat}\n"
        )

    lines = [
        f"Batch ID: {batch_id}",
        f"Completed: {completed_count}/{batch_total}",
        f"Outbox Root: {outbox_prefix}",
    ]
    if batch_chat:
        lines.append(f"Chat: {batch_chat}")
    lines.extend(["", "Tasks:"])
    for item in items:
        hop_str = item.get("hop") or "n/a"
        mode_str = item.get("mode") or "agent"
        chat_str = item.get("chat") or "n/a"
        lines.append(
            f"- {item.get('outbox_file')} | mode={mode_str} | exit_code={item.get('exit_code')} | "
            f"task={item.get('task')} | workspace={item.get('workspace')} | chat={chat_str} | hop={hop_str}"
        )
    with open(summary_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"SEND|{completed_count}|{batch_chat}|{batch_to_email}")
else:
    print(f"HOLD:{completed_count}")
PY
)"
  flock -u 200
  exec 200>&-

  if [[ "$batch_decision" == SEND\|* ]]; then
    local send_payload="${batch_decision#SEND|}"
    local completed_count="${send_payload%%|*}"
    local rest_payload="${send_payload#*|}"
    local resolved_batch_chat="${rest_payload%%|*}"
    local resolved_batch_to_email="${rest_payload#*|}"
    local batch_gmail_args=(
      --tag "AntiGem-Done"
      --subject-suffix "Batch $batch_id ($completed_count/$batch_total)"
      --body-file "$summary_tmp"
      --env-file "$ENV_FILE"
    )
    if [[ -n "$resolved_batch_chat" ]]; then
      batch_gmail_args+=(--chat "$resolved_batch_chat")
    fi
    if [[ -n "$resolved_batch_to_email" ]]; then
      batch_gmail_args+=(--to "$resolved_batch_to_email")
    fi
    python3 "$GMAIL_PUSH" "${batch_gmail_args[@]}" || true
  fi
  rm -f "$summary_tmp"
}

process_task() {
  local slot_dir="$1"
  local slot_file="$2"
  local base_name="$3"
  local stamp
  local out_file
  local outbox_basename
  local prompt_tmp
  local task_mode
  local task_agent
  local display_agent
  local task_project="$DEFAULT_BRIDGE_PROJECT"
  local task_workdir="$WORKSPACE_DIR"
  local task_notify
  local task_chat
  local task_hop
  local task_batch_id
  local task_batch_total
  local ensure_out=""
  local prep_rc=0
  local output=""
  local exit_code=0

  stamp="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
  local safe_base="${base_name// /_}"
  out_file="$LOCAL_DIR/outbox/${safe_base%.*}_result.md"
  outbox_basename="$(basename "$out_file")"
  prompt_tmp="$(mktemp)"
  parse_task_file "$slot_file" "$prompt_tmp"
  task_mode="$TASK_MODE"
  task_agent="$TASK_AGENT"
  task_reply="$TASK_REPLY"
  task_notify="$TASK_NOTIFY"
  task_chat="$TASK_CHAT"
  local task_to_email="$TASK_TO_EMAIL"
  task_hop="$TASK_HOP"
  task_batch_id="$TASK_BATCH_ID"
  task_batch_total="$TASK_BATCH_TOTAL"
  local task_phase="$TASK_PHASE"
  local task_verify="$TASK_VERIFY"
  local task_checkpoint="$TASK_CHECKPOINT"
  local task_worktree="$TASK_WORKTREE"
  local task_allow_dangerous="$TASK_ALLOW_DANGEROUS"
    local task_swarm="$TASK_SWARM"
  local task_bundle="$TASK_BUNDLE"
  local task_cwd="$TASK_CWD"
  local task_elevate="$TASK_ELEVATE"
  if [[ -n "$task_cwd" ]]; then
    task_cwd="${task_cwd/#\~/$HOME}"
    if [[ -d "$task_cwd" ]]; then
      task_workdir="$task_cwd"
    fi
  fi
  if [[ "$task_mode" == "harness" && "$TASK_AGENT_EXPLICIT" -eq 0 ]]; then
    task_agent="none"
  fi
  if [[ "$task_mode" == "agent" || "$task_mode" == "harness" ]]; then
    display_agent="$task_agent"
  else
    display_agent="none"
  fi

  echo "[$stamp] Picked up task: $base_name (mode: $task_mode, agent: $display_agent, project: ${TASK_PROJECT:-$DEFAULT_BRIDGE_PROJECT}, notify: $task_notify, chat: ${task_chat:-none}, hop: ${task_hop:-none}, batch: ${task_batch_id:-none}, slot: $(basename "$slot_dir"))"

  # Mark as running on Drive and start periodic stall/progress watchdog
  rclone copyto "$slot_file" "${BRIDGER_REMOTE_ROOT}running/$base_name" --quiet || true
  TASK_WATCHDOG_PID=""
  _start_task_watchdog "$base_name" "$task_mode" "${TASK_PROJECT:-$DEFAULT_BRIDGE_PROJECT}" "$task_workdir" "$task_chat" "$task_to_email"

  set +e
  case "$task_mode" in
    bash)
      if [[ -n "$TASK_PROJECT" ]]; then
        ensure_out="$(resolve_project_workdir "$TASK_PROJECT" 2>&1)"
        prep_rc=$?
        if [[ "$prep_rc" -eq 0 ]]; then
          task_project="${ensure_out%%$'\n'*}"
          task_workdir="${ensure_out#*$'\n'}"
        else
          output="[AntiGem Bridge] ERROR: Could not resolve project '$TASK_PROJECT': $ensure_out"
          exit_code=1
        fi
      fi
      if [[ "$exit_code" -eq 0 ]]; then
        python3 "$HOME/.antigem_bridge/ui_activity_logger.py" start --task "$base_name" --mode "bash" >/dev/null 2>&1 || true
        output="$(run_bash "$prompt_tmp" "$task_workdir" 2>&1)"
        exit_code=$?
        output="$(_ensure_nonzero_output "$exit_code" "$output" "$base_name" "bash" "$task_workdir")"
        ui_out_tmp="$(mktemp)"
        printf "%s" "$output" > "$ui_out_tmp"
        python3 "$HOME/.antigem_bridge/ui_activity_logger.py" finish --task "$base_name" --mode "bash" --exit-code "$exit_code" --input-file "$prompt_tmp" --output-file "$ui_out_tmp" --project "$task_project" --workdir "$task_workdir" --chat "$task_chat" >/dev/null 2>&1 || true
        rm -f "$ui_out_tmp"
      fi
      ;;
    mcp)
      if [[ -n "$TASK_PROJECT" ]]; then
        ensure_out="$(resolve_project_workdir "$TASK_PROJECT" 2>&1)"
        prep_rc=$?
        if [[ "$prep_rc" -eq 0 ]]; then
          task_project="${ensure_out%%$'\n'*}"
          task_workdir="${ensure_out#*$'\n'}"
        else
          task_project="$TASK_PROJECT"
        fi
      fi
      python3 "$HOME/.antigem_bridge/ui_activity_logger.py" start --task "$base_name" --mode "mcp" >/dev/null 2>&1 || true
      output="$(run_mcp "$prompt_tmp" "$task_workdir" 2>&1)"
      exit_code=$?
      ui_out_tmp="$(mktemp)"
      printf "%s" "$output" > "$ui_out_tmp"
      python3 "$HOME/.antigem_bridge/ui_activity_logger.py" finish --task "$base_name" --mode "mcp" --exit-code "$exit_code" --input-file "$prompt_tmp" --output-file "$ui_out_tmp" --project "$task_project" --workdir "$task_workdir" --chat "$task_chat" >/dev/null 2>&1 || true
      rm -f "$ui_out_tmp"
      ;;
    harness)
      if [[ -n "$TASK_PROJECT" ]]; then
        if [[ -d "$TASK_PROJECT" ]]; then
          task_project="$(basename "$TASK_PROJECT")"
          task_workdir="$TASK_PROJECT"
        elif [[ -d "$HOME/projects/$TASK_PROJECT" ]]; then
          task_project="$TASK_PROJECT"
          task_workdir="$HOME/projects/$TASK_PROJECT"
        else
          ensure_out="$(resolve_project_workdir "$TASK_PROJECT" 2>&1)"
          prep_rc=$?
          if [[ "$prep_rc" -eq 0 ]]; then
            task_project="${ensure_out%%$'\n'*}"
            task_workdir="${ensure_out#*$'\n'}"
          else
            output="[AntiGem Bridge] ERROR: Could not resolve project '$TASK_PROJECT': $ensure_out"
            exit_code=1
          fi
        fi
      fi
      if [[ "$exit_code" -eq 0 ]]; then
        python3 "$HOME/.antigem_bridge/ui_activity_logger.py" start --task "$base_name" --mode "harness" >/dev/null 2>&1 || true
        if [[ -n "$task_bundle" ]]; then
          local bundle_rel="$task_bundle"
          [[ "$bundle_rel" == */* ]] || bundle_rel="bundles/$bundle_rel"
          local bundle_tmp
          bundle_tmp="$(mktemp "${TMPDIR:-/data/user/0/ai.antigem/files/usr/tmp}/bridger_bundle_XXXXXX.bundle")"
          if rclone copyto "${BRIDGER_REMOTE_ROOT}$bundle_rel" "$bundle_tmp" --quiet 2>&1; then
            local ab_args=(apply-bundle --workdir "$task_workdir" --bundle "$bundle_tmp" --project "$task_project" --task "$base_name" --checkpoint "$task_checkpoint" --sync-drive)
            [[ -n "$task_verify" ]] && ab_args+=(--verify "$task_verify")
            [[ -n "$task_worktree" ]] && ab_args+=(--worktree "$task_worktree")
            output="$(python3 "$BRIDGER_HARNESS" "${ab_args[@]}" 2>&1)"
            exit_code=$?
          else
            output="[AntiGem Bridge] ERROR: Could not download bundle ${BRIDGER_REMOTE_ROOT}$bundle_rel"
            exit_code=1
          fi
          rm -f "$bundle_tmp"
        else
          output="$(run_harness "$prompt_tmp" "$task_workdir" "$task_project" "$base_name" "$task_phase" "$task_agent" "$task_verify" "$task_checkpoint" "$task_worktree" "$task_allow_dangerous" "$task_swarm" "$task_elevate" "$task_chat" 2>&1)"
          exit_code=$?
        fi
        ui_out_tmp="$(mktemp)"
        printf "%s" "$output" > "$ui_out_tmp"
        python3 "$HOME/.antigem_bridge/ui_activity_logger.py" finish --task "$base_name" --mode "harness" --agent "$task_agent" --exit-code "$exit_code" --input-file "$prompt_tmp" --output-file "$ui_out_tmp" --project "$task_project" --workdir "$task_workdir" --chat "$task_chat" >/dev/null 2>&1 || true
        rm -f "$ui_out_tmp"
      fi
      ;;
    agent|*)
      if [[ -n "$TASK_PROJECT" ]]; then
        if [[ "$BRIDGER_REUSE_PROJECT_CHAT" == "1" ]]; then
          ensure_out="$(resolve_project_workdir "$TASK_PROJECT" 2>&1)"
          prep_rc=$?
          if [[ "$prep_rc" -eq 0 ]]; then
            task_project="${ensure_out%%$'\n'*}"
            task_workdir="${ensure_out#*$'\n'}"
          else
            task_project="$TASK_PROJECT"
          fi
        else
          task_project="Gemini Bridge - $TASK_PROJECT"
          ensure_out="$(python3 "$JARVIS_RUNNER" --ensure-project "$TASK_PROJECT" 2>&1)"
          prep_rc=$?
          if [[ "$prep_rc" -eq 0 ]]; then
            task_project="${ensure_out%%$'\n'*}"
            task_workdir="${ensure_out#*$'\n'}"
          else
            echo "[$stamp] Warning: --ensure-project failed ($ensure_out); continuing with $task_project for IDE fallback" >&2
          fi
        fi
      fi
      if [[ "$task_swarm" == "1" ]]; then
        local swarm_tmp
        swarm_tmp="$(mktemp)"
        {
          echo "[Bridger Swarm Directive]"
          echo "Decompose independent sub-tasks and spawn parallel internal subagents/workers where supported, verify all changes, and return a concise summary of commands executed, files changed, and final outcome (no verbose thinking dumps)."
          echo ""
          cat "$prompt_tmp"
        } > "$swarm_tmp"
        mv "$swarm_tmp" "$prompt_tmp"
      fi
      local agent_run_mode="agent"
      [[ "$task_swarm" == "1" ]] && agent_run_mode="swarm"
      [[ -n "$task_cwd" && -d "$task_cwd" ]] && task_workdir="$task_cwd"
      output="$(run_agent "$task_agent" "$prompt_tmp" "$base_name" "$task_project" "$task_workdir" "$agent_run_mode" "$task_elevate" "$task_chat" 2>&1)"
      exit_code=$?
      if [[ -f "$BRIDGER_LEDGER" ]]; then
        local ledger_in_tmp
        ledger_in_tmp="$(mktemp)"
        printf '%s' "$output" > "$ledger_in_tmp"
        local ledger_args=(compact --input-file "$ledger_in_tmp" --task "$base_name" --mode "agent" --agent "$task_agent" --exit-code "$exit_code" --raw-logs-dir "$LOCAL_DIR/logs/raw")
        [[ "$task_swarm" == "1" ]] && ledger_args+=(--swarm)
        local compacted=""
        if compacted="$(python3 "$BRIDGER_LEDGER" "${ledger_args[@]}" 2>/dev/null)" && [[ -n "$compacted" ]]; then
          output="$compacted"
        fi
        rm -f "$ledger_in_tmp"
      fi
      ui_out_tmp="$(mktemp)"
      printf "%s" "$output" > "$ui_out_tmp"
      python3 "$HOME/.antigem_bridge/ui_activity_logger.py" finish --task "$base_name" --mode "$agent_run_mode" --agent "$task_agent" --exit-code "$exit_code" --input-file "$prompt_tmp" --output-file "$ui_out_tmp" --project "$task_project" --workdir "$task_workdir" --chat "$task_chat" >/dev/null 2>&1 || true
      rm -f "$ui_out_tmp"
      ;;
  esac
  set -e
  _stop_task_watchdog "$base_name"
  rm -f "$prompt_tmp"
  output="$(_ensure_nonzero_output "$exit_code" "$output" "$base_name" "$task_mode" "$task_workdir")"

  {
    echo "# Result: $base_name"
    echo "- **Timestamp (UTC):** $stamp"
    echo "- **Mode:** \`$task_mode\`"
    echo "- **Agent:** \`$display_agent\`"
    echo "- **Workspace:** \`$task_project\`"
    echo "- **Workdir:** \`$task_workdir\`"
    echo "- **Exit Code:** $exit_code"
    if [[ -n "$task_chat" ]]; then
      echo "- **Chat:** \`$task_chat\`"
    fi
    if [[ -n "$task_hop" ]]; then
      echo "- **Hop:** \`$task_hop\`"
    fi
    if [[ -n "$task_batch_id" ]]; then
      echo "- **Batch:** \`$task_batch_id\` (\`$task_batch_total\`)"
    fi
    echo ""
    echo "## Output"
    echo '```'
    echo "$output"
    echo '```'
  } > "$out_file"

  if [[ "$task_mode" != "harness" && -f "$BRIDGER_BOARD" && -d "$task_workdir" ]]; then
    local err_1l=""
    if [[ "$exit_code" -ne 0 ]]; then
      err_1l="$(printf '%s\n' "$output" | grep -m1 -E '(error:|ERROR|Traceback|fatal:|FAIL)' || printf '%s\n' "$output" | tail -n 1)"
    fi
    python3 "$BRIDGER_BOARD" update       --workdir "$task_workdir"       --project "$task_project"       --task "$base_name"       --exit-code "$exit_code"       --verify-passed "$( [[ "$exit_code" -eq 0 ]] && echo 1 || echo 0 )"       --error-1line "${err_1l:0:200}"       --mode "$task_mode"       --agent "$display_agent"       --sync-drive >/dev/null 2>&1 || true
  fi

  rclone deletefile "${BRIDGER_REMOTE_ROOT}running/$base_name" --quiet || true
  mv "$slot_file" "$LOCAL_DIR/done/$base_name"
  rmdir "$slot_dir" 2>/dev/null || true

  case "$task_reply" in
    drive)
      rclone copyto "$out_file" "${BRIDGER_REMOTE_ROOT}outbox/$outbox_basename" --quiet || true
      if [[ "$exit_code" -ne 0 && "$ALERT_ON_ERROR" == "1" ]]; then
        local err_tag="AntiGem-Alert"
        [[ "$ALERT_USE_DONE_TAG" == "1" ]] && err_tag="AntiGem-Done"
        notify_task_email           "$base_name"           "$outbox_basename"           "$task_project"           "$display_agent"           "$exit_code"           "$task_hop"           "$task_batch_id"           "$task_batch_total"           "$output"           "$stamp"           "$task_mode"           "$task_chat"           "$err_tag"           "$task_to_email" || true
      fi
      ;;
    email)
      if ! notify_task_email \
        "$base_name" \
        "$outbox_basename" \
        "$task_project" \
        "$display_agent" \
        "$exit_code" \
        "$task_hop" \
        "$task_batch_id" \
        "$task_batch_total" \
        "$output" \
        "$stamp" \
        "$task_mode" \
        "$task_chat" \
        "" \
        "$task_to_email"; then
        echo "[AntiGem Bridge] Warning: email reply failed for $base_name; falling back to Drive outbox/" >&2
        rclone copyto "$out_file" "${BRIDGER_REMOTE_ROOT}outbox/$outbox_basename" --quiet || true
      fi
      ;;
    both|*)
      rclone copyto "$out_file" "${BRIDGER_REMOTE_ROOT}outbox/$outbox_basename" --quiet || true
      notify_task_email \
        "$base_name" \
        "$outbox_basename" \
        "$task_project" \
        "$display_agent" \
        "$exit_code" \
        "$task_hop" \
        "$task_batch_id" \
        "$task_batch_total" \
        "$output" \
        "$stamp" \
        "$task_mode" \
        "$task_chat" \
        "" \
        "$task_to_email" || true
      ;;
  esac

  echo "[$stamp] Completed $base_name (mode: $task_mode, agent: $display_agent, reply: $task_reply, exit $exit_code) -> outbox/$outbox_basename"
}

worker_pids=()

prune_workers() {
  local active=()
  local pid
  for pid in "${worker_pids[@]+"${worker_pids[@]}"}"; do
    if kill -0 "$pid" 2>/dev/null; then
      active+=("$pid")
    else
      wait "$pid" 2>/dev/null || true
    fi
  done
  worker_pids=("${active[@]+"${active[@]}"}")
}

ensure_ui_server() {
  [[ "$BRIDGER_UI_AUTOSTART" == "1" ]] || return 0
  [[ -f "$BRIDGER_UI_SERVER" ]] || return 0
  if python3 -c "import socket, sys; s=socket.socket(); s.settimeout(0.5); rc=s.connect_ex(('127.0.0.1', int(sys.argv[1]))); s.close(); sys.exit(0 if rc == 0 else 1)" "$BRIDGER_UI_PORT" 2>/dev/null; then
    return 0
  fi
  nohup python3 "$BRIDGER_UI_SERVER" --port "$BRIDGER_UI_PORT" --bridge-dir "$LOCAL_DIR" >"$LOCAL_DIR/bridger_ui_server.log" 2>&1 &
  echo "$!" > "$LOCAL_DIR/bridger_ui_server.pid"
  echo "[AntiGem Bridge] Started Bridger UI server on http://127.0.0.1:$BRIDGER_UI_PORT (pid $!)"
}

sync_chats_from_drive() {
  mkdir -p "$LOCAL_DIR/chats"
  rclone sync "${BRIDGER_REMOTE_ROOT}chats" "$LOCAL_DIR/chats" \
    --include "*.json" --quiet 2>/dev/null || true
}

archive_old_outbox() {
  local cutoff_hours="${OUTBOX_ARCHIVE_HOURS:-24}"
  local archive_day
  archive_day="$(date -u +"%Y-%m-%d")"
  local local_outbox="$LOCAL_DIR/outbox"
  local local_archive="$local_outbox/archive/$archive_day"

  if [[ -d "$local_outbox" ]]; then
    local old_files=()
    while IFS= read -r -d '' f; do
      old_files+=("$f")
    done < <(find "$local_outbox" -maxdepth 1 -type f -mmin "+$((cutoff_hours * 60))" -print0 2>/dev/null)
    if [[ "${#old_files[@]}" -gt 0 ]]; then
      mkdir -p "$local_archive"
      for f in "${old_files[@]}"; do
        mv "$f" "$local_archive/" 2>/dev/null || true
      done
    fi
  fi

  rclone move "${BRIDGER_REMOTE_ROOT}outbox" "${BRIDGER_REMOTE_ROOT}outbox/archive/$archive_day"     --max-depth 1 --min-age "${cutoff_hours}h" --exclude "archive/**" --quiet 2>/dev/null || true
}

_file_fingerprint() {
  local target="$1"
  if [[ -f "$target" ]]; then
    stat -c '%Y:%s' "$target" 2>/dev/null || stat -f '%m:%z' "$target" 2>/dev/null || echo "present"
  else
    echo "missing"
  fi
}

_write_heartbeat() {
  local cycle="$1"
  local last_err="${2:-}"
  local hb_file="$LOCAL_DIR/watcher_heartbeat.json"
  local now_ep now_utc
  now_ep="$(date +%s)"
  now_utc="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
  python3 - "$hb_file" "$$" "$BRIDGER_REMOTE_ROOT" "$now_ep" "$now_utc" "$cycle" "$last_err" <<'PY' 2>/dev/null || true
import json, os, sys
hb_file, pid, remote_root, ep, utc, cycle, err = sys.argv[1:8]
payload = {
    "pid": int(pid),
    "remote_root": remote_root,
    "last_poll_epoch": int(ep),
    "last_poll_utc": utc,
    "poll_cycle": int(cycle),
    "last_rclone_error": err[:400],
}
tmp = hb_file + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(payload, f)
os.replace(tmp, hb_file)
PY
}

if [[ "${ANTIGEM_WATCHER_SOURCE_ONLY:-0}" != "1" ]]; then
  echo "$$" > "$LOCAL_DIR/watcher.pid"
  ensure_ui_server
  sync_chats_from_drive
  echo "[AntiGem Bridge] Watching ${BRIDGER_REMOTE_ROOT}inbox every ${POLL_INTERVAL}s (pid: $$, agent: $AGENT_BIN, reply_mode: $REPLY_MODE, alert_on_error: $ALERT_ON_ERROR, max_workers: $MAX_WORKERS, chats_sync_every: $CHATS_SYNC_EVERY, show_in_ui: $SHOW_IN_UI, workspace: $WORKSPACE_DIR)"

  _WATCHER_SELF_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
  _START_SELF_FP="$(_file_fingerprint "$_WATCHER_SELF_PATH")"
  _START_ENV_FP="$(_file_fingerprint "$ENV_FILE")"
  _LAST_RCLONE_ERR=""
  _LAST_RCLONE_ERR_LOG_EPOCH=0
  _LAST_WATCHER_ERR_EMAIL_EPOCH=0

  poll_cycle=0
  last_archive_epoch=0
  while true; do
    prune_workers
    # Auto hot-reload in-place when watcher script or .env changes and no workers are active
    if [[ "${#worker_pids[@]}" -eq 0 ]]; then
      _cur_self_fp="$(_file_fingerprint "$_WATCHER_SELF_PATH")"
      _cur_env_fp="$(_file_fingerprint "$ENV_FILE")"
      if [[ "$_cur_self_fp" != "$_START_SELF_FP" || "$_cur_env_fp" != "$_START_ENV_FP" ]]; then
        echo "[AntiGem Bridge] Detected update to watcher script or .env; hot-reloading in place..."
        exec "$_WATCHER_SELF_PATH" "$@"
      fi
    fi

    poll_cycle=$((poll_cycle + 1))
    if (( poll_cycle % CHATS_SYNC_EVERY == 0 )); then
      sync_chats_from_drive
    fi
    now_epoch="$(date +%s)"
    if (( now_epoch - last_archive_epoch >= 21600 )); then
      archive_old_outbox
      last_archive_epoch="$now_epoch"
    fi

    # Move new prompt files from Drive inbox/ to local inbox/ (capture errors instead of swallowing)
    _rclone_err=""
    if _rclone_err="$(rclone move "${BRIDGER_REMOTE_ROOT}inbox" "$LOCAL_DIR/inbox"       --include "*.md" --include "*.txt" 2>&1)"; then
      _LAST_RCLONE_ERR=""
    else
      _LAST_RCLONE_ERR="${_rclone_err:-rclone move failed}"
      if (( now_epoch - _LAST_RCLONE_ERR_LOG_EPOCH >= 60 )); then
        echo "[AntiGem Bridge] Warning: rclone move ${BRIDGER_REMOTE_ROOT}inbox failed: ${_LAST_RCLONE_ERR}" >&2
        _LAST_RCLONE_ERR_LOG_EPOCH="$now_epoch"
      fi
      # Periodically email Gemini on persistent non-403-delete watcher errors
      if [[ "$WATCHER_ERROR_REPORT_SECS" -gt 0 ]] && [[ "$_LAST_RCLONE_ERR" != *"insufficientFilePermissions"* ]]; then
        if (( now_epoch - _LAST_WATCHER_ERR_EMAIL_EPOCH >= WATCHER_ERROR_REPORT_SECS )); then
          _notify_watcher_error "rclone move ${BRIDGER_REMOTE_ROOT}inbox failed: ${_LAST_RCLONE_ERR}"
          _LAST_WATCHER_ERR_EMAIL_EPOCH="$now_epoch"
        fi
      fi
    fi
    _write_heartbeat "$poll_cycle" "$_LAST_RCLONE_ERR"

    INBOX_SEEN_FILE="$LOCAL_DIR/inbox_seen.tsv"
    touch "$INBOX_SEEN_FILE"

    shopt -s nullglob
    for task_file in "$LOCAL_DIR/inbox"/*.md "$LOCAL_DIR/inbox"/*.txt; do
      base_name="$(basename "$task_file")"
      file_sha="$(sha256sum "$task_file" 2>/dev/null | awk '{print $1}' || true)"
      seen_key="${file_sha}|${base_name}"
      if [[ -n "$file_sha" ]] && grep -Fqx "$seen_key" "$INBOX_SEEN_FILE" 2>/dev/null; then
        echo "[AntiGem Bridge] Skipping duplicate stuck inbox file: $base_name (already processed; renaming to .done on Drive)"
        rm -f "$task_file"
        rclone moveto "${BRIDGER_REMOTE_ROOT}inbox/$base_name" "${BRIDGER_REMOTE_ROOT}inbox/${base_name%.*}.done" --quiet 2>/dev/null || true
        continue
      fi
      if [[ -n "$file_sha" ]]; then
        printf '%s\n' "$seen_key" >> "$INBOX_SEEN_FILE"
        # Keep seen log bounded to last 500 entries
        if [[ "$(wc -l < "$INBOX_SEEN_FILE" 2>/dev/null || echo 0)" -gt 500 ]]; then
          tail -n 300 "$INBOX_SEEN_FILE" > "${INBOX_SEEN_FILE}.tmp" && mv "${INBOX_SEEN_FILE}.tmp" "$INBOX_SEEN_FILE"
        fi
      fi
      # If rclone move failed to delete a cross-owner Drive file, rename it to .done immediately
      rclone moveto "${BRIDGER_REMOTE_ROOT}inbox/$base_name" "${BRIDGER_REMOTE_ROOT}inbox/${base_name%.*}.done" --quiet 2>/dev/null || true

      prune_workers
      while [[ "${#worker_pids[@]}" -ge "$MAX_WORKERS" ]]; do
        sleep 1
        prune_workers
      done

      slot_dir="$(mktemp -d "$LOCAL_DIR/processing/slot_XXXXXX")"
      slot_file="$slot_dir/$base_name"
      mv "$task_file" "$slot_file" || { rmdir "$slot_dir" 2>/dev/null || true; continue; }

      process_task "$slot_dir" "$slot_file" "$base_name" &
      worker_pids+=("$!")
    done
    shopt -u nullglob

    prune_workers
    sleep "$POLL_INTERVAL"
  done
fi
