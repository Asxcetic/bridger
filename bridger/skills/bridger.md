---
name: bridger
description: Turn any Drive-connected cloud chatbot (Gemini, Claude, ChatGPT) into a local autonomous agent connected to Antigravity, Claude Code, Codex, OpenCode, and AntiGem tools via Google Drive and optional Gmail notifications.
---

# Bridger — Cloud AI ↔ Local Agentic CLI Bridge

Bridger connects any Drive-connected cloud AI chatbot (Gemini, Claude, ChatGPT) to local agentic CLIs (`agy`, `claude`, `codex`, `opencode`), shell scripts, and AntiGem MCP tools (`127.0.0.1:8767`) with zero VPS, port forwarding, or webhooks.

## Guided Setup Behavior (When a User Asks You to Set Up Bridger)

1. Ask the user two quick questions before configuring `~/.antigem_bridge/.env`:
   - **Default CLI:** Which local CLI should Bridger run by default — **Antigravity (`agy`)**, **Claude Code (`claude`)**, **Codex (`codex`)**, or **OpenCode (`opencode`)**?
   - **Reply mode (recommend Email):** Recommend **`email` (fastest) or `both`** with `EMAIL_FORMAT=minimal` (sends only a tiny 1-line wake-up ping so the cloud AI wakes immediately and checks Drive workspace/outbox). Keep **`drive`** available as a zero-Gmail fallback.
2. Check prerequisites (`rclone`, `tmux`, `python3`) and ask permission before installing any missing packages on Termux.
3. Run `bridger_setup.py install` from this skill's `detail_dir/scripts` (for plugin installs: `~/extensions/bridger/skills/bridger/scripts/bridger_setup.py`, or `bridger/skills/bridger/scripts/bridger_setup.py` in a cloned repo):
   `python3 ~/extensions/bridger/skills/bridger/scripts/bridger_setup.py install --agent <cli> --reply-mode <mode>`
   (copies scripts into `~/.antigem_bridge/` without overwriting `.env`, appends the reporting rule, registers `gemini_bridge_mcp.py`, and starts `http://127.0.0.1:8788/setup`).
4. Connect Google Drive via `python3 ~/.antigem_bridge/bridger_setup.py auth-drive` (or `http://127.0.0.1:8788/setup`). Note: AntiGem's Marketplace `gdrive` plugin (`4/0A...` code) is separate from `rclone`; and if `rclone` hits `Error 403: rate_limit_exceeded`, immediately switch to a personal Google Cloud **Desktop app** OAuth Client ID (`--client-id` / `--client-secret` / `--client-json`) instead of retrying across Gmail accounts.
5. If the user chose `email`, `both`, or `ALERT_ON_ERROR=1`, walk them through creating a 16-character Google App Password (see `bridger/setup-gmail.md`) and run `python3 ~/.antigem_bridge/bridger_setup.py set-gmail --email <addr> --app-password <pass> --reply-mode <mode>`.
6. Verify everything passes with `python3 ~/.antigem_bridge/bridger_setup.py doctor --verify-smtp`.

## Reference Guides

- [Setup & Multi-CLI Config](bridger/setup.md)
- [Task Protocol (`# MODE`, `# AGENT`, `# REPLY`)](bridger/protocol.md)
- [Gmail App Password Setup](bridger/setup-gmail.md)
