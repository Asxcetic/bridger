---
name: bridger-core
description: Delegate lightweight coding, terminal, APK, browser, and local device automation tasks to a local CLI (AntiGem/Antigravity, Claude Code, Codex, OpenCode) via Google Drive (AntiGem_Bridge) using zero-token direct bash/MCP execution or visible agent runs, with Drive-only replies (default) or switchable per-chat Gmail callbacks, while offloading heavy CPU/RAM workloads to the remote cloud VM. Use whenever the user asks to run something on their phone or local machine, check outbox results, queue tasks for local CLIs, handle [To-Gemini]/[AntiGem-Done]/[AntiGem-Alert] callbacks, or automate local repos and Android UI remotely.
---
# bridger-core

Orchestrate asynchronous tasks between your cloud AI (Gemini, Claude, ChatGPT) and a local agentic CLI or AntiGem device using the user's `AntiGem_Bridge` Google Drive queue—supporting zero-token direct execution (`# MODE: bash`, `# MODE: mcp`) and local agent runs (`# MODE: agent`), with Drive-only polling (default) and switchable per-chat Gmail Mode callbacks.

## When to Use

- The user asks to run a shell command, inspect or edit a local repo, build/install an APK, or perform local Android/browser automation.
- The user asks to check `AntiGem_Bridge/outbox/`, inspect task progress, or send follow-up instructions to their device.
- A `[To-Gemini]`, `[AntiGem-Done:<chat_slug>]`, or `[AntiGem-Alert:<chat_slug>]` email-based trigger fires.
- A task requires local filesystem, Termux, ADB, or Android Accessibility access that the cloud sandbox cannot reach.

## Compute Routing: Remote Cloud VM vs. Local Device

Before queuing a build, compilation, or heavy data task to a phone or lightweight device, weigh CPU and RAM requirements (unless the user explicitly specifies where to run it):

- **Use the Remote Cloud VM (Cloud Sandbox)** for **high CPU/RAM workloads**: release APKs/AABs with R8 shrinking, NDK/C++/Rust native compilation, large multi-module builds, heavy data/media/ML processing, or tasks prone to Android OOM kills or slow x86-64 QEMU emulation. If the result belongs on the phone (e.g., an APK), compile it in the cloud VM, upload it to Drive, and queue a lightweight `# MODE: bash` task to pull and install it.
- **Use the Local Device (Bridger)** for **lightweight compute or device-bound tasks**: small/medium incremental debug builds, git/file/shell operations, quick scripts, local repo edits, `adb` commands, local MCP automation, or `agy`/`claude`/`codex`/`opencode` runs on local repos.

## Automatic Google Drive Discovery (No Hardcoded IDs)

Never hardcode another user's Google Drive folder IDs. On the first bridge operation in a chat, discover the user's own `AntiGem_Bridge` folder IDs dynamically:

1. Search Drive for the root folder: `title = 'AntiGem_Bridge' and mimeType = 'application/vnd.google-apps.folder'`.
2. Inside that root folder (`parentId = '<root_id>'`), locate:
   - `inbox/` — queue raw `.md` task prompts here.
   - `running/` — active task markers while executing.
   - `outbox/` — completed `*_result.md` files (and outgoing `to_gemini_*.md` messages).
   - `chats/` — cloud chat registry (`<chat_slug>.json`) synced to the local Bridger Mini App UI.
   - `context/` — synced per-project `.bridger/repo_map.md` and `state.json` snapshots.
   - `bridger-setup/` — optional local-mirrored `cloud-skills/` and `SETUP_CLOUD.md`.
   - `MCP_TOOLS_CATALOG.md` (optional) — catalog of local HTTP MCP tools (`android`, `browser`, `jarvis`, `notes`, `extension_developer`).
3. If `inbox/`, `outbox/`, or `chats/` does not exist yet under `AntiGem_Bridge`, create it as a Drive folder.

## Optional Task Headers (Top of `.md` File)

Headers may appear in any order within the first 15 lines of the file and are stripped before execution:

- `# MODE: bash` (direct `bash -euo pipefail`, 0 tokens), `# MODE: mcp` (direct JSON-RPC via `direct_mcp_runner.py`, 0 tokens), `# MODE: harness` (local harness runtime with hidden git checkpoints, `# VERIFY:` gates, `# WORKTREE:` isolation, log offloading, and 3-strike doom-loop breaker), or `# MODE: agent` (default — runs configured local CLI).
- `# PHASE: plan|act`, `# VERIFY: <cmd>`, `# CHECKPOINT: 0|1`, `# WORKTREE: <branch>` (optional `harness` mode controls).
- `# AGENT: agy`, `# AGENT: claude`, `# AGENT: codex`, or `# AGENT: opencode` (overrides `.env` `AGENT_BIN` for `# MODE: agent`).
- `# REPLY: drive` (default — writes to `outbox/`), `# REPLY: email` (sends Gmail, falls back to Drive if SMTP fails), or `# REPLY: both` (writes `outbox/` + sends Gmail callback).
- `# NOTIFY: none` / `# NOTIFY: email` (legacy alias when `# REPLY:` is omitted: `none` → `drive`, `email` → `both`).
- `# PROJECT: <project_name>` (default `Gemini Bridge`; scopes execution to the resolved project directory).
- `# CHAT: <chat_slug>` (**ALWAYS REQUIRED on EVERY task** — `bash`, `mcp`, `agent`, `harness`, and every subagent — regardless of `# REPLY:` mode; snake_case matching `[a-zA-Z0-9_-]+`, e.g., `movin_apk_build`. Use **ONE** consistent `<chat_slug>` for the entire Gemini conversation so AntiGem groups every bash, harness, and agent interaction into **one single chat** named after this Gemini chat, and never invent a new slug per subtask or subagent).
- `# TO_EMAIL: <gmail_address>` (**REQUIRED whenever `# REPLY: email`/`both` or `# NOTIFY: email` is used** — pre-tells AntiGem which Gmail address to send the reply to, because `~/.antigem_bridge/.env` may store multiple Gmail accounts and App Passwords).
- `# HOP: <current>/<max>` (e.g., `# HOP: 1/3` — caps autonomous Build → Fail → Fix → Verify loops).
- `# BATCH: <batch_id> <total>` (e.g., `# BATCH: batch_01 3` — runs up to `MAX_WORKERS=3` concurrently and holds `[AntiGem-Done:<chat_slug>]` until all `<total>` tasks finish).

Note: When `ALERT_ON_ERROR=1` (default) and Gmail credentials exist in `~/.antigem_bridge/.env`, any non-zero exit code automatically fires `[AntiGem-Alert]` (or `[AntiGem-Alert:<chat_slug>]`) even if `# REPLY: drive` / `# NOTIFY: none` was used.

## Per-Chat Registry & Gmail Mode Auto-Provisioning

To make the current cloud chat selectable in the local Bridger Mini App's **Target Chat** dropdown and route Gmail callbacks cleanly:

1. Choose **ONE** concise, unique `snake_case` `<chat_slug>` for this entire Gemini conversation (e.g., `bridger_upgrade` or `android_release`). Reuse this exact `<chat_slug>` on **every** task (`# MODE: bash`, `mcp`, `agent`, `harness`) and pass it to every spawned subagent so AntiGem keeps all interactions inside one single chat instead of creating a new chat per task.
2. **Register the chat in Drive (`AntiGem_Bridge/chats/<chat_slug>.json`)**: upload a raw JSON file (`mime_type: "application/octet-stream"`, never Google Docs conversion) with:
   ```json
   {
     "slug": "<chat_slug>",
     "title": "<Human-readable chat title>",
     "updated_at": "<ISO-8601 UTC timestamp>",
     "notify_mode": "drive"
   }
   ```
   Set `"title"` to the **exact Gemini chat title** (AntiGem uses this as the chat name for both the On-device log chat and the reusable agent chat), and set `"notify_mode"` to `"email"` or `"both"` when Gmail callbacks are enabled. The local watcher syncs `chats/*.json` to `~/.antigem_bridge/chats/` and exposes them at `GET /api/chats`.
3. **Provision per-chat Gmail schedules (when using Gmail Mode)**:
   - Check existing email-based schedules (e.g., `schedules:list`) for `subject:"[AntiGem-Done:<chat_slug>]"` and `subject:"[AntiGem-Alert:<chat_slug>]"`.
   - If missing, create email-based schedules for `subject:"[AntiGem-Done:<chat_slug>]"` and `subject:"[AntiGem-Alert:<chat_slug>]"` (plus optionally `subject:"[To-Gemini:<chat_slug>]"` if the user wants to push ad-hoc messages from the Mini App UI straight into this chat).
4. Include `# REPLY: email` (or `both`), `# CHAT: <chat_slug>`, **and `# TO_EMAIL: <active_gmail>`** on every Gmail Mode task queued from this chat (in addition to setting `"notify_email"` in `chats/<chat_slug>.json`), so AntiGem always knows which Gmail account in `.env` to send to.

## Choosing the Right Mode

- Prefer `# MODE: bash` for deterministic shell, git, file, build, or log commands (zero local LLM tokens, finishes in seconds).
- Prefer `# MODE: mcp` for direct single/multi-step Android, Browser, Notes, or Jarvis MCP tool calls (pass a JSON object or array `[{"server": "android|browser|jarvis|notes|extension_developer", "tool": "...", "args": {...}}]`; read `MCP_TOOLS_CATALOG.md` from `AntiGem_Bridge` if unsure of parameter names).
- Use `# MODE: agent` when local multi-file reasoning, iterative debugging, or adaptive multi-screen UI loops are needed.

## Steps

1. **Discover `AntiGem_Bridge` folder IDs** (if not already resolved in this chat).
2. **Write a crisp, self-contained task file** (`task_<nnn>_<short_slug>.md`) with the appropriate headers.
3. **Upload as a raw `.md` file (never auto-convert to Google Docs)**:
   - Write the file locally in your sandbox and upload to `AntiGem_Bridge/inbox/` using raw binary upload (`mime_type: "application/octet-stream"`).
4. **Wait or Return Based on Reply Mode**:
   - **Drive / Timer Mode (`# REPLY: drive` or `# NOTIFY: none`)**: The local watcher polls every ~10 seconds. Wait in short bursts (~15s for `bash`/`mcp`; ~25–40s for `agent`), checking `outbox/` and `running/` until `<filename_stem>_result.md` appears.
   - **Gmail Mode (`# REPLY: both`/`email` + `# CHAT: <chat_slug>`)**: End your turn after uploading and let `[AntiGem-Done:<chat_slug>]` or `[AntiGem-Alert:<chat_slug>]` wake this chat when done.
5. **Read results thoroughly**:
   - Read the full `*_result.md` file(s) from `outbox/`.
   - In a `# HOP: current/max` loop, if Exit Code != 0 and `current < max`, queue a targeted fix with `# HOP: (current+1)/max`; otherwise report the complete outcome to the user.

## Gotchas

- Never upload task files or `chats/<chat_slug>.json` as `text/markdown` or Google Docs—`rclone` ignores Google Docs native files. Always upload raw bytes (`application/octet-stream`).
- Never kill the `antigem-bridge` `tmux` session mid-task without a detached delay (e.g., `(sleep 15; ...) &`), or the watcher will terminate before uploading `outbox/`.

## Hybrid Shared Workspace & Ultra-Minimal Email Wake-Ups (v2.1)

- **Orient via `workspaces/<project>/BOARD.json` first (~200 tokens):** Check `AntiGem_Bridge/workspaces/<project>/BOARD.json` and `runs/<task>.json` (strict 6-field receipt: `ok`, `exit_code`, `sha`, `files_changed`, `verify_passed`, `error_1line`) before opening full `outbox/*_result.md` logs (open full `outbox/` only when `ok: false` or deeper detail is needed).
- **Email wake-ups are minimal pointers only:** Under default `EMAIL_FORMAT=minimal`, `[AntiGem-Done]` / `[AntiGem-Alert]` emails contain only a 1-line wake-up ping (`exit=`, `task=`, `outbox=`, `board=`, `receipt=`). When woken by email, immediately read the referenced Drive file (`BOARD.json`, `runs/<task>.json`, or `outbox/`) just as you would in Drive-only mode.
- **1-Shot Git Bundle Shipping (`# BUNDLE:`):** Upload a lossless `git bundle` to `AntiGem_Bridge/bundles/<name>.bundle` and queue `# MODE: harness` with `# BUNDLE: bundles/<name>.bundle` + `# VERIFY: <cmd>` to apply, checkpoint, verify, and update `BOARD.json` in one round-trip.

## Bridger v2.2 Context-Offloading Defaults
- Prefer **Agent-Subagent** delegation (`# MODE: agent` or `# MODE: harness` + `# AGENT: agy|claude|codex|opencode`) wrapped in `invoke_subagent` for multi-step local tasks instead of synchronous $N$-turn bash/harness loops.
- Pass `# SWARM: 1` with `# WORKTREE: <branch>` when delegating multi-subtask work to local agent swarms.
- All agent/harness outputs pass through `bridger_ledger.py`, stripping `<thinking>`/`<thought>` blocks and ANSI noise while archiving full raw logs under `~/.antigem_bridge/logs/raw/`.

## Email-First Wake-Up & Cloud Account Registration (v2.4)
- **Fastest Experience:** During first-time setup, **heavily recommend Email Integration (`REPLY_MODE=email` or `both` + `EMAIL_FORMAT=minimal`)** — the email carries only the smallest 1-line wake-up ping (`exit=`, `task=`, `outbox=`, `board=`, `receipt=`) and when woken you check the relevant Drive workspace/outbox directly. Keep the Drive timer trick as a zero-setup fallback.
- **Mandatory Recipient Email (`# TO_EMAIL:` + `notify_email`):** Whenever Gmail reply mode (`# REPLY: email`/`both` or `# NOTIFY: email`) is used, **always pre-tell AntiGem the exact Gmail address to send to** via `# TO_EMAIL: <active_gmail>` in the task header AND `"notify_email": "<active_gmail>"` in `AntiGem_Bridge/chats/<slug>.json`. Because `~/.antigem_bridge/.env` may hold multiple Gmail accounts and App Passwords (`GMAIL_ADDRESS_<N>` / `GMAIL_ACCOUNTS`), `gmail_push.py` matches the target address to the right account automatically.
- **AntiGem Token Conservation:** Prefer Cloud VM + 1-shot `# BUNDLE:` and zero-token modes for deterministic work; keep AntiGem's MCP config in `lean` profile (`bridger_mcp_profile.py set lean`) when heavy extensions aren't needed.

## Bridger v2.5 Runtime Enhancements
- **New Task Headers:**
  - `# CWD: /abs/path` — Explicit target directory injected into headless directives so AntiGem agents never stall on `AskUserQuestion`.
  - `# ELEVATE: none|adb|shizuku|root` — Default `none`; explicitly authorizes `adb shell`, `rish -c`, or `su -c` only when requested.
- **Strict Single-Chat Routing (`# CHAT:` only, Zero Cross-Chat Hijacking):** `jarvis_runner.py` keys persistent agent chats strictly by `agent:chat:<chat_slug>` (never by `project` alone). Omitting `# CHAT:` never reuses or hijacks another conversation—it starts an isolated chat. If a parallel task arrives while the primary `<chat_slug>` agent chat is busy, it runs in an ephemeral overflow chat that auto-deletes after transcript capture. On-device logs default to `BRIDGER_CHAT_STORE=local` and `BRIDGER_LOCAL_SUBAGENT_CHATS=0` (1 On-device chat per Gemini chat named after `chats/<slug>.json`'s `title`).
- **Background Task (`system_notice`) Capture:** `jarvis_runner.py` monitors `~/.gemini/antigravity-cli/brain/<conv_id>/.system_generated/tasks/*.log` and waits for `system_notice` completion before capturing output or running `KEEP_JARVIS_UI_CHAT=0` cleanup.
- **AntiGem Ledger Sanitization:** `bridger_ledger.py` strips `<!-- thought:ID -->`, `<details>Thinking Process</details>`, `<antigem-expansion>`, `
` progress-bar spam, and duplicate background blocks, extracts structured tool calls with exit codes, and recovers truncated `file://` step outputs into `~/.antigem_bridge/logs/raw/`.
- **Sidebar Interop Tagging:** Automated chats are prefixed `[Bridger:Agent]`, `[Bridger:Harness]`, `[Bridger:Subagent]`, or `[Bridger:Swarm]` for clean filtering in AntiGem's sidebar.
