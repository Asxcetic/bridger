---
name: use-harness
description: Always use by default on every coding, debugging, refactoring, Bridger, repository, or multi-step software engineering task. Operates inside Bridger v2.5 using Agent-First subagent/swarm context offloading (eliminating O(N^2) synchronous loop bloat), <thinking>-stripped Execution Ledgers, per-project Drive BOARD.json blackboards, 6-field JSON receipts, Cloud-First 1-shot Git Bundle shipping (# BUNDLE:), hidden git checkpoints, git worktree isolation, deterministic # VERIFY: gates, ultra-minimal 1-line email wake-ups, and 3-strike doom-loop protection.
---
# use-harness

Operate every coding and engineering task inside Bridger v2.5's **Agent-First Dual-Layer Harness**, offloading multi-step loops to subagents and local swarms so the main session stays lean and free of $O(N^2)$ context bloat.

## When to Use

- Always trigger by default for any coding, debugging, refactoring, Bridger, repository, or multi-step engineering task.
- Do not trigger for quick casual chat or simple non-engineering questions.

## Core Principles

1. **Agent-Subagent Default (Eliminate $O(N^2)$ Loop Bloat):**
   - **Never** drive a multi-step local edit/debug loop synchronously turn-by-turn from the main model's context (`G -> harness -> poll -> output -> G` × $N$).
   - **Tier 1 (Default — Agent → Subagent):** For multi-step local tasks, spawn a cloud subagent (`invoke_subagent`) or dispatch a single local agent (`# MODE: agent` or `# MODE: harness` with `# AGENT: agy|claude|codex|opencode`, `# CHECKPOINT: 1`, `# VERIFY: <cmd>`). Let the local agent absorb all $N$ commands, retries, and tool calls in its own disposable context window.
   - **Tier 2 (Swarm — Agent → Subagents → Local Swarms):** For multi-module or multi-repo work (3+ independent tracks), fan out parallel `invoke_subagent` workers, each dispatching an isolated `# WORKTREE: <branch>` local agent with `# SWARM: 1` so `agy`/`claude`/`opencode`/`codex` spawns internal parallel subagents inside its worktree.
   - **1-Shot Atomic Fast Path:** Use `# MODE: harness` (without `# AGENT:`) or `# MODE: bash` **only** for single atomic operations: applying a Cloud-First `# BUNDLE:`, regenerating `repo_map.md`, or a single verify/rollback.
   - **No Tight Polling in Main Context:** Never sit in a tight polling loop in the main model. Use `invoke_subagent` (async wakeup) or `EMAIL_FORMAT=minimal` (1-line Gmail ping) so the main session only wakes when work finishes.
2. **Thinking-Stripped Execution Ledgers & Low-Token Orientation:**
   - Start every task by reading `AntiGem_Bridge/workspaces/<project>/BOARD.json` (~200 tokens) and `runs/<task>.json` receipts before opening `outbox/`.
   - Local agent outputs are automatically stripped of `<thinking>`/`<thought>` blocks and ANSI noise by `bridger_ledger.py`, returning only **Commands & Tool Calls**, **Files Changed**, **Verify Gate**, and **Final Output** while archiving raw logs locally in `~/.antigem_bridge/logs/raw/`.
3. **Two-Plane Split (Cloud Compute vs. Local Control):**
   - **Cloud Compute Plane (Cloud Sandbox VM):** For Git-backed repos, clone/pull in the Cloud VM, iterate at local speed, verify with unit tests, and ship a single lossless `git bundle` via `AntiGem_Bridge/bundles/` + 1-shot `# MODE: harness` + `# BUNDLE:`.
   - **Local Control Plane (AntiGem / Bridger):** Holds secrets (`.env`, Git push auth, ADB, local MCP), executes delegated local agents/swarms in `# WORKTREE:` isolation with hidden checkpoints (`refs/bridger/checkpoints/<ts>`), enforces `# VERIFY:` gates, and updates `BOARD.json`.
4. **Ultra-Minimal Email Wake-Ups (`EMAIL_FORMAT=minimal`):**
   - Gmail callbacks send only a 1-line wake-up ping (`exit=`, `task=`, `outbox=`, `board=`, `receipt=`). When woken, immediately read the pointed Drive file (`BOARD.json`, `runs/<task>.json`, or `outbox/`).
5. **Safety & 3-Strike Doom-Loop Breaker:**
   - If Bridger returns exit code `86` (`DOOM LOOP TRIPPED`), stop retrying immediately, inspect the error block, consider rolling back (`bridger_harness.py rollback --ref <ref>`), and report the blocker.

## Steps

1. **Ground First:** Read `workspaces/<project>/BOARD.json` and `context/<project>/repo_map.md` (or clone into the Cloud VM).
2. **Choose Execution Tier:**
   - **Git-backed heavy coding:** Edit & test in Cloud VM → ship 1-shot `# BUNDLE:` via `# MODE: harness`.
   - **Multi-step local / device-bound work:** Delegate to a local agent (`# MODE: agent` or `# MODE: harness` + `# AGENT: agy|claude|codex|opencode` + `# CHECKPOINT: 1` + `# VERIFY:`) wrapped in `invoke_subagent` so main context stays clean.
   - **Multi-module / multi-repo (3+ tracks):** Fan out parallel `invoke_subagent` workers with `# WORKTREE: <branch>` + `# SWARM: 1`.
3. **Verify & Record:** Read the compact Execution Ledger + `runs/<task>.json` receipt. Never claim completion until verification exits `0` and secret/PII leak checks pass.

## Gotchas

- Never pass `# ALLOW_DANGEROUS: 1` unless the user explicitly approved a destructive command.
- Always assign a unique `# WORKTREE: <branch>` per parallel worker editing the same Git repository.

## Email-First Wake-Up & Cloud Account Registration (v2.4)
- **Fastest Experience:** During first-time setup, **heavily recommend Email Integration (`REPLY_MODE=email` or `both` + `EMAIL_FORMAT=minimal`)** — the email carries only the smallest 1-line wake-up ping (`exit=`, `task=`, `outbox=`, `board=`, `receipt=`) and when woken you check the relevant Drive workspace/outbox directly. Keep the Drive timer trick as a zero-setup fallback.
- **Mandatory Single-Chat Grouping (`# CHAT:` on EVERY Task):** Always include the parent Gemini conversation's exact `# CHAT: <chat_slug>` header on **every** Bridger task (`bash`, `mcp`, `agent`, `harness`, and every subagent task) and register `AntiGem_Bridge/chats/<chat_slug>.json` with `"title": "<Exact Gemini Chat Title>"`. Never omit `# CHAT:` or invent a new slug per subtask — omitting or varying `# CHAT:` causes AntiGem to spawn separate chats for each agent/harness run.
- **Mandatory Recipient Email (`# TO_EMAIL:` + `notify_email`):** Whenever Gmail reply mode (`# REPLY: email`/`both` or `# NOTIFY: email`) is used, **always pre-tell AntiGem the exact Gmail address to send to** via `# TO_EMAIL: <active_gmail>` in the task header AND `"notify_email": "<active_gmail>"` in `AntiGem_Bridge/chats/<slug>.json`, because `~/.antigem_bridge/.env` may hold multiple Gmail accounts and App Passwords.
- **AntiGem Token Conservation:** Prefer Cloud VM + 1-shot `# BUNDLE:` and zero-token modes for deterministic work; keep AntiGem's MCP config in `lean` profile (`bridger_mcp_profile.py set lean`) when heavy extensions aren't needed.

## Bridger v2.5 Runtime Enhancements
- **New Task Headers:**
  - `# CWD: /abs/path` — Explicit target directory injected into headless directives so AntiGem agents never stall on `AskUserQuestion`.
  - `# ELEVATE: none|adb|shizuku|root` — Default `none`; explicitly authorizes `adb shell`, `rish -c`, or `su -c` only when requested.
- **Background Task (`system_notice`) Capture:** `jarvis_runner.py` monitors `~/.gemini/antigravity-cli/brain/<conv_id>/.system_generated/tasks/*.log` and waits for `system_notice` completion before capturing output or running `KEEP_JARVIS_UI_CHAT=0` cleanup.
- **AntiGem Ledger Sanitization:** `bridger_ledger.py` strips `<!-- thought:ID -->`, `<details>Thinking Process</details>`, `<antigem-expansion>`, `
` progress-bar spam, and duplicate background blocks, extracts structured tool calls with exit codes, and recovers truncated `file://` step outputs into `~/.antigem_bridge/logs/raw/`.
- **Sidebar Interop Tagging:** Automated chats are prefixed `[Bridger:Agent]`, `[Bridger:Harness]`, `[Bridger:Subagent]`, or `[Bridger:Swarm]` for clean filtering in AntiGem's sidebar.

## Cloud-Side Agent Harness Pairing
- Pair `use-harness` with `agent-harness` (`cloud-skills/agent-harness/SKILL.md`) as the default cloud-side discipline: `agent-harness` governs the 5-stage Inspect -> Plan -> Execute -> Verify -> Ledger loop, execution modes (`plan`, `default`, `auto`), context-budget pointer demotion, and 2-failure re-plan triggers, while `use-harness` governs the Bridger v2.5 dual-layer transport, `# BUNDLE:` shipping, `# WORKTREE:` isolation, and `# VERIFY:` gates.
