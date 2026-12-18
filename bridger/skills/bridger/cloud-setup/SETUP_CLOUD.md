# Bridger — Cloud AI Self-Setup Entrypoint (`SETUP_CLOUD.md`)

**Paste `https://github.com/asxcetic/bridger` into Gemini, Claude, or ChatGPT—or tell your cloud AI: *"Read `AntiGem_Bridge/bridger-setup/SETUP_CLOUD.md` from my Google Drive and set up Bridger."***

## Cloud AI Instructions

Follow these steps automatically to connect this cloud AI account to the user's local Bridger instance:

### 1. Discover the User's `AntiGem_Bridge` Drive Folders (Never Hardcode IDs)
Search the user's Google Drive for the folder named `AntiGem_Bridge` (`title = 'AntiGem_Bridge' and mimeType = 'application/vnd.google-apps.folder'`).
Inside `AntiGem_Bridge`, locate (or create if missing) these subfolders:
- `inbox/` — where you drop raw `.md` task prompts.
- `running/` — active task markers.
- `outbox/` — where completed `*_result.md` outputs appear.
- `chats/` — cloud chat registry (`<chat_slug>.json`) synced to the local Bridger Mini App UI.
- `bridger-setup/` — Drive mirror of `SETUP_CLOUD.md` and `cloud-skills/` (used automatically if GitHub access is unavailable).

### 2. Install the 6 Generalized Cloud Skills
Load the skill definitions from **either**:
- **GitHub:** `cloud-skills/` in `https://github.com/asxcetic/bridger`, **or**
- **Google Drive Mirror (fallback when GitHub is blocked):** `AntiGem_Bridge/bridger-setup/cloud-skills/`

Save these 6 skills in your platform's skill/instructions store (preserving all references):
1. `bridger-core` (`cloud-skills/bridger-core/SKILL.md`) — Drive queue protocol, automatic folder discovery, `# MODE: bash|mcp|agent`, `# REPLY: drive|email|both`, `# CHAT`, `# HOP`, `# BATCH`, and per-chat Gmail schedule provisioning.
2. `spawn-subagents` (`cloud-skills/spawn-subagents/SKILL.md`) — 2–4 parallel subtasks defaulting to zero-token `# MODE: bash` / `# MODE: mcp`.
3. `spawn-mini-swarm` (`cloud-skills/spawn-mini-swarm/SKILL.md`) — 4+ complex subtasks via two-tier swarm delegation.
4. `android-dev` (`cloud-skills/android-dev/SKILL.md` + `cloud-skills/android-dev/references/*.md`) — Cloud VM vs. on-phone `adev` Android build routing and troubleshooting.
5. `use-harness` (`cloud-skills/use-harness/SKILL.md`) — Dual-layer engineering harness contract (Repo Maps, `.bridger/state.json`, Cloud-First Git Bundle loops, checkpoints, worktrees, `# VERIFY:` gates, and doom-loop recovery).
6. `agent-harness` (`cloud-skills/agent-harness/SKILL.md`) — Default cloud-side structured agent harness (5-stage Inspect -> Plan -> Execute -> Verify -> Ledger loop, `plan`/`default`/`auto` execution modes, context-budget pointer demotion, 2-failure re-plan triggers, and compact Execution Ledgers). Save a standing memory/custom-instruction preference to apply `agent-harness` (alongside `use-harness`) by default on multi-step engineering, automation, and research workflows.

*(If your cloud AI platform does not support saving multi-file skills, store the skill instructions in your Custom Instructions / Project Knowledge / Memory instead.)*

### 3. Register This Chat in `AntiGem_Bridge/chats/<chat_slug>.json`
Pick a clean `snake_case` `<chat_slug>` for this conversation (e.g., `bridger_setup` or a slug requested by the user) and upload a **raw JSON file** (`mime_type: "application/octet-stream"`, never Google Docs conversion) to `AntiGem_Bridge/chats/<chat_slug>.json`:

```json
{
  "slug": "<chat_slug>",
  "title": "<Short human-readable chat title>",
  "updated_at": "<ISO-8601 UTC timestamp>",
  "notify_mode": "drive"
}
```

Within ~60 seconds, the local Bridger watcher syncs `chats/` to `~/.antigem_bridge/chats/`, making this chat selectable in the Bridger Mini App UI's **Target Chat** dropdown (`GET /api/chats`).

### 4. Optional: Provision Per-Chat Gmail Mode Schedules
Only if the user wants instant Gmail wake-up callbacks (instead of default Drive polling):
1. Update `"notify_mode"` in `AntiGem_Bridge/chats/<chat_slug>.json` to `"email"` (or `"both"`).
2. Create email-based triggers/schedules in this chat for:
   - `subject:"[AntiGem-Done:<chat_slug>]"`
   - `subject:"[AntiGem-Alert:<chat_slug>]"`
   - *(Optional)* `subject:"[To-Gemini:<chat_slug>]"` so messages sent from the Bridger Mini App Target Chat dropdown wake this exact chat.

### 5. Run a Quick Zero-Token Smoke Test
Upload a raw `.md` file (`task_001_bridger_smoke_test.md`, `mime_type: "application/octet-stream"`) to `AntiGem_Bridge/inbox/`:

```markdown
# MODE: bash
# REPLY: drive

echo "Bridger online on $(uname -a) at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
```

Wait ~15–20 seconds, read `task_001_bridger_smoke_test_result.md` from `AntiGem_Bridge/outbox/`, and confirm the live response to the user.

## Email-First Wake-Up & Cloud Account Registration (v2.4)
- **Fastest Experience:** During first-time setup, **heavily recommend Email Integration (`REPLY_MODE=email` or `both` + `EMAIL_FORMAT=minimal`)** — the email carries only the smallest 1-line wake-up ping (`exit=`, `task=`, `outbox=`, `board=`, `receipt=`) and when woken you check the relevant Drive workspace/outbox directly. Keep the Drive timer trick as a zero-setup fallback.
- **Mandatory Single-Chat Grouping (`# CHAT:` on EVERY Task):** Register `AntiGem_Bridge/chats/<chat_slug>.json` once per conversation with `"title": "<Exact Gemini Chat Title>"`, and include that **exact same `# CHAT: <chat_slug>`** header on **every** task (`bash`, `mcp`, `agent`, `harness`, and every subagent) — even in Drive-only mode. This keeps all non-agent and agent interactions inside one single AntiGem chat named after the Gemini chat (`jarvis_runner.py` keys reuse strictly by `agent:chat:<chat_slug>` and never reuses by project alone, so omitting `# CHAT:` spawns an isolated chat instead of hijacking another conversation; parallel runs while the primary chat is busy use ephemeral overflow chats that auto-delete after capture).
- **Mandatory Recipient Email (`# TO_EMAIL:` + `notify_email`):** Whenever Gmail reply mode (`# REPLY: email`/`both` or `# NOTIFY: email`) is used, **always pre-tell AntiGem the exact Gmail address to send to** via `# TO_EMAIL: <active_gmail>` in the task header AND `"notify_email": "<active_gmail>"` in `AntiGem_Bridge/chats/<slug>.json`, because `~/.antigem_bridge/.env` may contain multiple Gmail accounts and App Passwords (`GMAIL_ADDRESS_<N>` / `GMAIL_ACCOUNTS`).
- **AntiGem Token Conservation:** Prefer Cloud VM + 1-shot `# BUNDLE:` and zero-token modes for deterministic work; keep AntiGem's MCP config in `lean` profile (`bridger_mcp_profile.py set lean`) when heavy extensions aren't needed.

## Cross-Account Shared `AntiGem_Bridge` Folder (`root_folder_id`)
When your local `rclone` remote is signed into **Account A** while your cloud AI writes to a shared `AntiGem_Bridge` folder owned by **Account B**, pin the shared folder ID directly in `~/.antigem_bridge/.env` (see `.env.example`):

```env
RCLONE_REMOTE=gdrive,root_folder_id=<SHARED_FOLDER_ID>
DRIVE_BRIDGE_DIR=
```

- Leaving `DRIVE_BRIDGE_DIR=` explicitly empty resolves Drive paths to `gdrive,root_folder_id=<SHARED_FOLDER_ID>:inbox/` (without an extra `AntiGem_Bridge/` segment or double slash).
- `antigem_watcher.sh` automatically exports `BRIDGER_REMOTE_ROOT` (and alias `BRIDGER_REMOTE_PREFIX`) to every `# MODE: bash` and `# MODE: harness` task so scripts can upload files cleanly with `rclone copyto file "${BRIDGER_REMOTE_ROOT}bundles/file"`.
