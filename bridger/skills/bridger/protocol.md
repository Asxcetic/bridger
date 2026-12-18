# Bridger Task File Protocol

Drop `.md` or `.txt` files into `gdrive:AntiGem_Bridge/inbox/`. Optional header lines at the top of the file (within the first 15 lines) control routing, CLI selection, harness guardrails, and reply delivery:

| Header | Values | Purpose |
| --- | --- | --- |
| `# MODE:` | `agent` (default), `bash`, `mcp`, `harness` | Choose agentic CLI, zero-token bash, direct MCP JSON payload, or the full local Bridger Harness runtime (`bridger_harness.py`). |
| `# AGENT:` | `none`, `agy`, `claude`, `codex`, `opencode` | Override `AGENT_BIN` for `agent` or `harness` mode (in `harness` mode, omitting `# AGENT:` defaults to `none` for zero-token shell execution). |
| `# PHASE:` | `act` (default), `plan` | In `harness` mode: `plan` enforces read-only planning; `act` enables edits, checkpoints, and verification gates. |
| `# VERIFY:` | `<shell command>` | Deterministic post-run verification command in `harness` mode (overrides `.bridger/hooks.json` `verify`). Overall exit is non-zero if verification fails. |
| `# CHECKPOINT:` | `1` (default in `harness`), `0` | Snapshot a hidden git checkpoint (`refs/bridger/checkpoints/<ts>_<task>`) before mutating files in `act` mode without polluting `git log`. |
| `# WORKTREE:` | `<branch_name>` | Isolate execution inside `.bridger/worktrees/<branch_name>` so parallel workers (`MAX_WORKERS=3`) can edit the same repo concurrently without collisions. |
| `# BUNDLE:` | `<drive_rel_path>` | In `harness` mode: download a 1-shot `git bundle` from `AntiGem_Bridge/bundles/` (or explicit Drive path) and run `bridger_harness.py apply-bundle` with hidden checkpoint + `# VERIFY:`. |
| `# ALLOW_DANGEROUS:` | `0` (default), `1` | Override the static dangerous-command guard in `harness` mode (use only with explicit user approval). |
| `# REPLY:` | `drive`, `email`, `both` | Override global `REPLY_MODE` (default `drive`). If `email` fails, Bridger automatically falls back to Drive `outbox/`. |
| `# NOTIFY:` | `none`, `email` | Legacy alias kept for backward compatibility (`none` → `drive`, `email` → `both` when `# REPLY:` is omitted). |
| `# PROJECT:` | `<project_name>` | Scope execution to `~/projects/<project_name>` (or `Gemini Bridge - <project>`). |
| `# CHAT:` | `<chat_slug>` | **Required on EVERY task** (`bash`, `mcp`, `agent`, `harness`, subagents). Routes email subjects to `[<Tag>:<chat_slug>]` AND strictly groups all On-device logs + reusable agent chats into one single chat named after `chats/<slug>.json`'s `title`. |
| `# TO_EMAIL:` | `<gmail_address>` | **Required whenever Gmail reply mode (`# REPLY: email`/`both` or `# NOTIFY: email`) is used.** Pre-tells AntiGem which Gmail address to send the reply to (supports multi-Gmail `.env` matching via `GMAIL_ADDRESS_<N>` or `GMAIL_ACCOUNTS`). |
| `# HOP:` | `N/M` | Track multi-hop sequential workflows. |
| `# BATCH:` | `<batch_id> <total>` | Fan-in batch execution and combined summary notification. |

## Harness Compact Output & Doom-Loop Breaker (`# MODE: harness`)

- **Raw log offloading:** Full stdout/stderr is written locally to `<project>/.bridger/logs/<ts>_<task>.log`, while `outbox/` receives a compact structured report (`Summary`, `Diff Stat`, `First Error Block`, and a capped 40-line `Compact Output Tail`).
- **3-strike doom-loop breaker:** If the same `(project, error_hash)` fails 3 consecutive times in `.bridger/progress.jsonl`, `bridger_harness.py` halts with exit code `86` (`DOOM LOOP TRIPPED`), prints the rollback command, and triggers `[AntiGem-Alert]` when `ALERT_ON_ERROR=1`.

## Hybrid Shared Workspace & Ultra-Minimal Email Wake-Up (v2.1)

- **Shared Blackboard (`workspaces/<project>/BOARD.json`):** Atomically overwritten after every task (~20 lines: `project`, `branch`, `last_sha`, `last_task`, `last_ok`, `updated_at`, `blockers`, `next_step`, `recent_runs`). Fresh chats orient here in ~200 tokens instead of scanning old `outbox/` logs.
- **6-Field Pass-by-Reference Receipt (`workspaces/<project>/runs/<task>.json`):** Strict 6 keys (`ok`, `exit_code`, `sha`, `files_changed`, `verify_passed`, `error_1line`) passed between cloud subagents/swarms.
- **Ultra-Minimal Email Wake-Up (`EMAIL_FORMAT=minimal`, default):** Gmail notifications send only a single compact wake-up line (`exit=<code> | task=<name> | outbox=outbox/<file> | board=workspaces/<proj>/BOARD.json | receipt=workspaces/<proj>/runs/<stem>.json`). The cloud agent then reads the relevant Drive location (`BOARD.json`, `runs/<stem>.json`, or `outbox/`) just as it would in Drive-only mode. Set `EMAIL_FORMAT=verbose` in `.env` for 25-line inline previews.
- **24h Auto-Archive:** Every 6 hours, `antigem_watcher.sh` moves `outbox/` files older than `OUTBOX_ARCHIVE_HOURS` (default `24`) into `outbox/archive/YYYY-MM-DD/`.

---

## Bridger v2.2 — Agent-First Context Offloading & Execution Ledger

To avoid $O(N^2)$ context bloat in the main cloud session from synchronous $N$-turn harness loops, Bridger v2.2 shifts the default workflow to **Agent-Subagent** and **Agent-Subagents-Swarm** delegation:

1. **Default — Agent-Subagent Delegation:**
   - For multi-step local tasks, delegate to a local agent (`# MODE: agent` or `# MODE: harness` with `# AGENT: agy|claude|codex|opencode`) wrapped in an async cloud subagent (`invoke_subagent`) or woken via `EMAIL_FORMAT=minimal` 1-line email pings.
   - The local agent executes all $N$ commands, retries, and tool calls inside its own temporary context window.
   - Reserve `# MODE: harness` (without `# AGENT:`) strictly for **1-shot atomic operations** (applying a Cloud-First `# BUNDLE:`, refreshing `repo_map.md`, or a single verify/rollback).
2. **Swarm Header (`# SWARM: 1`):**
   - Pass `# SWARM: 1` alongside `# WORKTREE: <branch>` and `# AGENT: agy|claude|opencode|codex` to inject a Swarm Directive instructing the local agent to decompose independent sub-tasks into parallel internal subagents inside that isolated worktree.
3. **`<thinking>`-Stripped Execution Ledger (`bridger_ledger.py`):**
   - Raw output from local agents is archived locally under `~/.antigem_bridge/logs/raw/<ts>_<task>.log`.
   - `outbox/<task>_result.md` receives a compressed **Execution Ledger** with `<thinking>`/`<thought>`/`<reasoning>` blocks and ANSI/spinner noise stripped, containing only:
     - **Commands & Tool Calls** executed
     - **Files Changed** (`git diff --stat`)
     - **Verify Gate** status (`PASS`/`FAIL`)
     - **Final Output (thinking stripped)**

## Bridger v2.5 Runtime Enhancements
- **New Task Headers:**
  - `# CWD: /abs/path` — Explicit target directory injected into headless directives so AntiGem agents never stall on `AskUserQuestion`.
  - `# ELEVATE: none|adb|shizuku|root` — Default `none`; explicitly authorizes `adb shell`, `rish -c`, or `su -c` only when requested.
- **Background Task (`system_notice`) Capture:** `jarvis_runner.py` monitors `~/.gemini/antigravity-cli/brain/<conv_id>/.system_generated/tasks/*.log` and waits for `system_notice` completion before capturing output or running `KEEP_JARVIS_UI_CHAT=0` cleanup.
- **AntiGem Ledger Sanitization:** `bridger_ledger.py` strips `<!-- thought:ID -->`, `<details>Thinking Process</details>`, `<antigem-expansion>`, `
` progress-bar spam, and duplicate background blocks, extracts structured tool calls with exit codes, and recovers truncated `file://` step outputs into `~/.antigem_bridge/logs/raw/`.
- **Sidebar Interop Tagging:** Automated chats are prefixed `[Bridger:Agent]`, `[Bridger:Harness]`, `[Bridger:Subagent]`, or `[Bridger:Swarm]` for clean filtering in AntiGem's sidebar.

## Bridger v2.6 — Strict Single-Chat Routing & On-Device Mirroring
- **Strict `--chat`-Only Reuse (`jarvis_runner.py`):** Persistent agent chats in `project_chats.json` are keyed strictly by `agent:chat:<chat_slug>` — **never** by `agent:project`. Tasks without `# CHAT:` always start an isolated chat and never hijack another conversation.
- **Cross-Project Title Match & Ownership Guard:** When `--chat <chat_slug>` is set, `jarvis_runner.py` searches `jarvis_list_chats` across all projects for the exact Gemini chat title (ignoring any `chat_id` already owned by another `chat_slug`).
- **Ephemeral Overflow Cleanup:** If a parallel agent task arrives while the primary `<chat_slug>` chat is busy (`running == True`), it spawns an ephemeral overflow chat that auto-deletes via `jarvis_delete_chat` right after transcript capture.
- **On-Device Single-Chat Default (`ui_activity_logger.py`):** Defaults to `BRIDGER_CHAT_STORE=local` and `BRIDGER_LOCAL_SUBAGENT_CHATS=0` so every interaction from a Gemini chat appends inside **one** On-device chat (`bridger_chat_<slug>`) named after `chats/<slug>.json`'s `title`.
- **Auto-Restart on App Open:** `bridger_autostart.sh --on-app-open` (`BRIDGER_AUTO_RESTART_ON_OPEN=1`, 10s cooldown) restarts Bridger cleanly when AntiGem opens or reopens, configurable in `/setup`.
