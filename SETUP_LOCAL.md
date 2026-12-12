# Bridger — Local Self-Setup Entrypoint (`SETUP_LOCAL.md`)

**Paste this file (or `https://github.com/Saleem7x3/bridger`) into your local agentic CLI (`agy` / AntiGem, `claude`, `codex`, or `opencode`), or run `./install.sh` directly.**

---

## Quick Option (Visual Setup Wizard — Best for Humans)

If you cloned the repository and want a visual step-by-step UI in your browser:

```bash
./install.sh
# Then open http://127.0.0.1:8788/setup
```

The Setup Wizard checks prerequisites, connects Google Drive (`rclone`), includes a 1-paste **Personal Google Cloud Client ID / JSON** option if `rclone` hits `Error 403: rate_limit_exceeded`, tests Gmail SMTP login live, and gives you the exact Cloud AI prompt to copy.

---

## Agent Instructions (Automated Local Setup)

Follow these steps in order, pausing only when user input, Google sign-in, or permission to install packages is required:

### 1. Ask Two Quick Preferences
Before configuring `~/.antigem_bridge/.env`, ask the user:
1. **Default local CLI (`AGENT_BIN`):** `agy` (Antigravity / AntiGem UI, default), `claude` (Claude Code), `codex` (Codex), or `opencode` (OpenCode)?
2. **Reply mode (`REPLY_MODE`):** **Recommend `email` (or `both`) with `EMAIL_FORMAT=minimal`** as the primary first-run path for instant, low-latency wake-ups—Bridger sends only a tiny 1-line Gmail ping pointing to the Drive workspace/outbox. (`drive` remains available as a zero-Gmail fallback if they want to skip App Password setup.)

### 2. Check Prerequisites & Run `bridger_setup.py install`
Verify `python3`, `rclone`, and `tmux` exist. **On Termux, never install packages silently**—explain what each missing package does (`rclone` for Google Drive sync, `tmux` for the background watcher) and ask permission before running `pkg install -y rclone tmux`.

Then run the idempotent installer (which copies scripts to `~/.antigem_bridge/`, preserves any existing `.env` secrets with `chmod 600`, adds the `Bridger Cloud Reporting Rule` to `GEMINI.md` / `CLAUDE.md`, registers `gemini_bridge_mcp.py`, and starts the local UI server on `http://127.0.0.1:8788/setup`):

```bash
python3 bridger/skills/bridger/scripts/bridger_setup.py install \
  --source-dir bridger/skills/bridger/scripts \
  --agent agy \
  --reply-mode email
```

*(Replace `agy` / `email` with the user's choices.)*

### 3. Connect Google Drive (`rclone gdrive:`)
> [!IMPORTANT]
> **Do not confuse `agy`'s Marketplace Google Drive plugin with `rclone`:**
> AntiGem/`agy`'s built-in *Google Drive* customization (`antigravity-plugins-official/plugin/gdrive`) is an interactive read/write agent tool, **not** an `rclone` remote—and its `4/0A...` OAuth code cannot be pasted into `rclone`. Bridger's background watcher requires `rclone` remote `gdrive:`.

Check if `gdrive:` already has a valid token using `bridger_setup.py doctor --no-live-drive` (never rely solely on `rclone listremotes`, because an interrupted OAuth leaves an empty token). If `gdrive:` is missing or incomplete, run:

```bash
python3 ~/.antigem_bridge/bridger_setup.py auth-drive
```

This automatically deletes any broken partial `[gdrive]` stanza (avoiding interactive `rclone config reconnect` prompts), prints the `http://127.0.0.1:53682/auth?state=...` link, creates `AntiGem_Bridge/{inbox,running,outbox,chats,workspaces,bundles,context,bridger-setup}`, and mirrors `cloud-skills/` + `SETUP_CLOUD.md` to Drive.

#### Handling Google Consent Screens & `Error 403: rate_limit_exceeded`
- **If Google says *"rclone already has some access"*:** Reassure the user this simply means they authorized `rclone` on that Google account in an earlier session (tapping **Continue** is safe; if they ever want to revoke prior access first, direct them to `https://myaccount.google.com/connections`).
- **If Google shows `Error 403: rate_limit_exceeded`:** `rclone`'s shared `client_id` (`202264815644.apps.googleusercontent.com`) has hit Google's global rate limit. **Do NOT ask the user to retry across different Gmail accounts**—it is global to the shared `client_id`. Switch immediately to creating a personal Google Cloud **Desktop app** OAuth Client ID & Secret:
  - **Browser MCP Playbook (when Browser MCP is active):**
    1. Open `https://console.cloud.google.com/` in **mobile** view first so the user signs in once (never ask for passwords).
    2. Once signed in, lock the tab and switch to `mode="desktop"` for Google Cloud Console:
       - Enable Drive API: `https://console.cloud.google.com/apis/library/drive.googleapis.com` → click **Enable**.
       - Set up OAuth consent screen (`https://console.cloud.google.com/auth/overview/create`): App name `Bridger`, Audience **External**, add the user's Gmail as a **Test user** under **Audience** (confirm email chip with `Enter` + **Save**; dismiss any Free Trial banner if it covers buttons).
       - Create OAuth Client (`https://console.cloud.google.com/auth/clients/create`): select **Desktop app** (`rclone-bridger`) → **Create** → read **Client ID** and **Client Secret** from the dialog.
    3. Run `python3 ~/.antigem_bridge/bridger_setup.py auth-drive --client-id "<ID>" --client-secret "<SECRET>"`.
    4. Switch the browser tab back to `mode="mobile"`, release `browser_lock`, open the `127.0.0.1:53682` OAuth URL, and let the user tap their account and **Continue** (noting *"Google hasn't verified this app"* is expected for personal testing apps).
  - **Without Browser MCP:** Point the user to `http://127.0.0.1:8788/setup` → **Step 2 → "Got `Error 403: rate_limit_exceeded`?"** where they can paste their Client ID & Secret or downloaded `client_secret_*.json`.

### 4. Configure & Verify Gmail (`REPLY_MODE=email` or `both`)
If the user chose `email`, `both`, or wants automatic `[AntiGem-Alert]` error emails (`ALERT_ON_ERROR=1`):
1. Ensure **2-Step Verification** is enabled on their Google Account and open `https://myaccount.google.com/apppasswords` (or let them enter it on `http://127.0.0.1:8788/setup` → **Step 3**).
2. Create a 16-character App Password named `Bridger` and save + verify SMTP login without sending spam:

```bash
python3 ~/.antigem_bridge/bridger_setup.py set-gmail \
  --email "you@gmail.com" \
  --app-password "xxxx xxxx xxxx xxxx" \
  --reply-mode email
```

*(Multi-account setups can still add `GMAIL_ADDRESS_2` / `GMAIL_APP_PASSWORD_2` or `GMAIL_ACCOUNTS` in `~/.antigem_bridge/.env`.)*

### 5. Run Full Doctor Verification
Run the 8-layer check (including live Drive folder check and Gmail SMTP verification) before finishing:

```bash
python3 ~/.antigem_bridge/bridger_setup.py doctor --verify-smtp
```

Confirm all checks pass (`Status: READY FOR CLOUD AI`), then tell the user:
> *"Local Bridger setup is complete! Now open Gemini, Claude, or ChatGPT (signed into the same Google account) and paste `https://github.com/Saleem7x3/bridger/blob/main/SETUP_CLOUD.md` (or say: `Read AntiGem_Bridge/bridger-setup/SETUP_CLOUD.md from my Google Drive and set up Bridger`)."*

### 6. Optional: Cut AntiGem Token Burn (`bridger_mcp_profile.py`)
If AntiGem has many MCP servers enabled simultaneously, inspect and optionally switch to the `lean` profile:

```bash
python3 ~/.antigem_bridge/bridger_mcp_profile.py audit
python3 ~/.antigem_bridge/bridger_mcp_profile.py set lean
# Restore all servers anytime:
# python3 ~/.antigem_bridge/bridger_mcp_profile.py set full
```
