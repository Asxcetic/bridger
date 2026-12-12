# Bridger Setup Guide

## 1. Prerequisites (AntiGem / Termux)

Ensure `rclone`, `tmux`, and `python3` are available, and connect Google Drive as `gdrive`:

```bash
rclone config
```

Sign in with the **same Google account** connected to your cloud AI (Gemini, Claude, or ChatGPT).

> **Browser MCP & 403 Tip:** The `rclone` OAuth sign-in (and optional Gmail App Password creation in `setup-gmail.md`) are the only browser steps. Use `python3 ~/.antigem_bridge/bridger_setup.py auth-drive` (or `http://127.0.0.1:8788/setup`) instead of interactive `rclone config`. If Google shows `Error 403: rate_limit_exceeded`, do not retry across other Gmail accounts—pass your own Google Cloud Desktop app Client ID (`--client-id ... --client-secret ...` or `--client-json ...`). Note that AntiGem's Marketplace `gdrive` plugin is separate from `rclone`.

Create the Drive folder structure:

```bash
rclone mkdir gdrive:AntiGem_Bridge/inbox
rclone mkdir gdrive:AntiGem_Bridge/running
rclone mkdir gdrive:AntiGem_Bridge/outbox
rclone mkdir gdrive:AntiGem_Bridge/chats
rclone mkdir gdrive:AntiGem_Bridge/workspaces
rclone mkdir gdrive:AntiGem_Bridge/bundles
rclone mkdir gdrive:AntiGem_Bridge/context
rclone mkdir gdrive:AntiGem_Bridge/bridger-setup
```

## 2. Install Scripts & Configure `.env`

```bash
mkdir -p ~/.antigem_bridge ~/.antigem_bridge/chats
cp scripts/*.sh scripts/*.py scripts/.env.example ~/.antigem_bridge/
chmod +x ~/.antigem_bridge/antigem_watcher.sh
cp -n ~/.antigem_bridge/.env.example ~/.antigem_bridge/.env
chmod 600 ~/.antigem_bridge/.env
```

### Toggle Reply Mode (`REPLY_MODE`) & Error Alerts (`ALERT_ON_ERROR`)
Edit `~/.antigem_bridge/.env`:
- `REPLY_MODE=drive` *(default)* — Writes results to `AntiGem_Bridge/outbox/` only (no Gmail App Password needed).
- `REPLY_MODE=email` — Sends results via Gmail (falls back to Drive `outbox/` if SMTP fails).
- `REPLY_MODE=both` — Writes to `outbox/` and sends a Gmail notification.
- `EMAIL_FORMAT=minimal` *(default)* — Sends only a tiny 1-line wake-up ping with Drive pointers (`outbox=`, `board=`, `receipt=`) so the cloud AI reads the relevant Drive file directly instead of receiving noisy email dumps. Set `EMAIL_FORMAT=verbose` for 25-line previews.
- `OUTBOX_ARCHIVE_HOURS=24` *(default)* — Auto-archives `outbox/` files older than 24h into `outbox/archive/YYYY-MM-DD/`.
- `ALERT_ON_ERROR=1` *(default)* — Whenever Gmail credentials are configured in `.env`, any non-zero task exit code automatically fires an `[AntiGem-Alert]` (or `[AntiGem-Alert:<chat_slug>]`) email even when `REPLY_MODE=drive` or `# NOTIFY: none`. Set `ALERT_ON_ERROR=0` to suppress error-alert emails.

If using `email`, `both`, or `ALERT_ON_ERROR=1`, set `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, and optionally `GMAIL_TO_ADDRESS` (see `setup-gmail.md`). If AntiGem serves multiple cloud Gemini accounts, add extra pairs (`GMAIL_ADDRESS_2`/`GMAIL_APP_PASSWORD_2` or `GMAIL_ACCOUNTS="a@gmail.com:pass1,b@gmail.com:pass2"`) — `gmail_push.py` automatically selects the matching sender account when a task specifies `# TO_EMAIL: <email>` or `chats/<slug>.json` sets `notify_email`.

### Choose Default Agentic CLI (`AGENT_BIN`)
Set `AGENT_BIN` in `~/.antigem_bridge/.env` (or override per task with `# AGENT:`):

| CLI | `AGENT_BIN` | Watcher Command | Optional MCP Config (for mid-task alerts) |
| --- | --- | --- | --- |
| Antigravity | `agy` | `jarvis_runner.py` (AntiGem UI) | `~/.gemini/config/mcp_config.json` |
| Claude Code | `claude` | `claude -p "<prompt>"` | `~/.claude.json` (`claude mcp add bridger -- python3 ~/.antigem_bridge/gemini_bridge_mcp.py`) |
| Codex | `codex` | `codex exec "<prompt>"` | `~/.codex/config.toml` (`[mcp_servers.bridger]`) |
| OpenCode | `opencode` | `opencode run "<prompt>"` | `~/.config/opencode/opencode.json` |

## 3. Global Agent Error & Completion Reporting Rule

Append the following rule to `~/.gemini/config/GEMINI.md` (for Antigravity `agy`) and/or `~/.claude/CLAUDE.md` (for Claude Code) so local agents always notify your cloud AI on both completion and unrecoverable errors:

```markdown
## Bridger Cloud Reporting Rule
- When executing a task triggered via Bridger (or working inside a `Gemini Bridge` workspace), report both **completed deliverables** and **unrecoverable errors/blockers** back to the cloud AI.
- If the `bridger` MCP server (`gemini_bridge_mcp.py`) is available, call `send_to_gemini` on completion (when requested) and `send_gemini_alert` immediately on any blocking error, crash, or failed build.
- If MCP is unavailable and `~/.antigem_bridge/.env` has Gmail configured, run `python3 ~/.antigem_bridge/gmail_push.py --tag AntiGem-Alert --subject-suffix "<short summary>" --body "<error details>"` (adding `--chat <chat_slug>` when known).
```

## 4. Sync Cloud Setup Mirror to Google Drive (`bridger-setup/`)

Mirror the repository's generalized cloud skills and cloud setup entrypoint into Google Drive so any cloud AI (including ones that cannot browse GitHub directly) can self-configure from Drive:

```bash
# Run from the root of the Saleem7x3/bridger repository
rclone copy ./cloud-skills gdrive:AntiGem_Bridge/bridger-setup/cloud-skills --quiet
rclone copyto ./SETUP_CLOUD.md gdrive:AntiGem_Bridge/bridger-setup/SETUP_CLOUD.md --quiet

# Optional: if you have a local MCP_TOOLS_CATALOG.md, mirror it too
if [[ -f ~/.antigem_bridge/MCP_TOOLS_CATALOG.md ]]; then
  rclone copyto ~/.antigem_bridge/MCP_TOOLS_CATALOG.md gdrive:AntiGem_Bridge/MCP_TOOLS_CATALOG.md --quiet
fi
```

## 5. Enable Zero-Touch Auto-Start (One-Time)

Install the auto-start hooks once so Bridger starts automatically every time you open AntiGem (via `gemini_bridge_mcp.py` session boot + shell RC fallback) — no manual commands required on future sessions:

```bash
chmod +x ~/.antigem_bridge/bridger_autostart.sh ~/.antigem_bridge/install_autostart.sh
~/.antigem_bridge/install_autostart.sh --install
~/.antigem_bridge/install_autostart.sh --status
```

To temporarily disable auto-start without uninstalling, set `BRIDGER_AUTOSTART=0` in `~/.antigem_bridge/.env` (or run `~/.antigem_bridge/install_autostart.sh --uninstall`).

Verify the Bridger Mini App UI, Setup Wizard, and full 8-layer health check:

```bash
curl -fsS http://127.0.0.1:8788/api/health
python3 ~/.antigem_bridge/bridger_setup.py doctor --verify-smtp
# Or open the visual Setup & Health Wizard in your browser:
# http://127.0.0.1:8788/setup
```
