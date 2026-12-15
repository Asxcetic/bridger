---
name: agent-harness
description: Default structured agent harness for cloud AI assistants connected to Bridger. Enforces a 5-stage inspect-plan-execute-verify-ledger loop, execution modes (plan, default, auto), context-budget pointer demotion, artifact and checkpoint discipline, parallel subagent/swarm context offloading, 2-failure re-plan triggers, 3-strike doom-loop protection, and Cloud-to-Local Bridger delegation. Use by default on multi-step engineering, coding, debugging, automation, or deep research workflows, or whenever the user invokes @agent-harness.
---
# agent-harness

Bring structured IDE/CLI agent harness discipline into any cloud AI session connected to Bridger by layering execution modes, context-budget hygiene, persistent Drive workspace state, subagent context offloading, and Cloud-to-Local delegation on top of the cloud sandbox.

## When to Use

- Use by default on multi-step engineering, coding, debugging, automation, or deep research workflows (alongside `use-harness` for Bridger transport).
- Use whenever the user invokes `@agent-harness` or requests structured planning, verification gates, and compact ledger reporting.
- Do not use for quick single-turn factual lookups, casual chat, or simple text edits.

## Execution Modes

Select a mode from the user's prompt (defaulting to `default` if unspecified):

- `plan`: Read-only inspection only. Draft a concrete Implementation Plan (goal, target files, verification command, re-plan triggers) and pause for approval before making edits or running mutating actions.
- `default`: Run read-only and sandboxed steps directly; pause for confirmation before destructive commands, external side effects, or unapproved architectural pivots.
- `auto`: Execute sandboxed code, file edits, and verification loops autonomously while respecting platform safety gates for external mutations, credentials, and sign-ins.

## Steps

### 1. Inspect, Ground, and Enforce Context Budgets

- Orient on ongoing projects by reading persistent Drive state first (`AntiGem_Bridge/workspaces/<project>/BOARD.json` and `AntiGem_Bridge/context/<project>/repo_map.md`) before scanning raw files or `outbox/`.
- Track multi-step tasks in an active checklist artifact (such as `artifacts/planner/task.md` with `[ ]`, `[/]`, `[x]`) so progress survives long turns.
- **Context Budget and Pointer Demotion**: Treat context like a strict budget (mirroring local CLI caps of ~24 KB/file and ~20k tokens for active rules). Never dump raw logs, full source dumps, or redundant tool outputs into the main thread. Keep large files as path or Drive-link pointers and read targeted slices on demand.

### 2. Plan, Checkpoint, and Route Compute

- Draft a concise plan covering target files, rollback/checkpoint strategy, verification commands, and compute placement before editing:

  - **Cloud Compute Plane (Cloud Sandbox VM)**: Run web research, cloud app orchestration, planning, heavy CPU/RAM builds, data/document generation, and Git repo iteration (shipping 1-shot `git bundle` archives to `AntiGem_Bridge/bundles/`).
  - **Local Control Plane (Bridger / Local CLI)**: Delegate local repo edits, local MCP server calls (Stdio or Streamable HTTP), Git pushes with local credentials, and device/ADB automation via `AntiGem_Bridge/inbox/`. Use `# MODE: bash` (0 tokens) for fast read-only or atomic local checks, and `# MODE: agent` or `# MODE: harness` with `# CHECKPOINT: 1`, `# WORKTREE: <branch>`, and `# VERIFY: <cmd>` for multi-step local engineering. Always include `# TO_EMAIL: <active_gmail>` whenever Gmail reply mode is used.

- If `plan` mode is active (or the task is high-risk or ambiguous), present the plan and wait for approval before executing.

### 3. Offload Context via Subagents and Swarms

- Keep the main conversation lean to prevent $O(N^2)$ context bloat:

  - Offload multi-query external research and cross-app retrieval to dedicated subagents when available.
  - For 2+ independent coding, audit, or local Bridger tracks, fan out parallel subagent workers instead of polling synchronously in the main thread.
  - Ingest only verified summaries and `<thinking>`-stripped Execution Ledgers from workers.

### 4. Execute with Deterministic Verification and Re-Plan Triggers

- Run concrete verification checks after every meaningful change (unit tests, `python3 -m py_compile`, `bash -n`, linter, diff check, or output inspection). Never claim completion until verification passes.
- **Orchestrator Re-Plan Trigger**: If verification fails twice on the same issue or an interface behaves unexpectedly, stop executing and re-plan from root cause instead of retrying blindly.
- **3-Strike Doom-Loop Breaker**: On a third consecutive failure (or Bridger exit code `86`), halt immediately, preserve the exact error block and rollback ref, and report the blocker.

### 5. Emit a Compact Execution Ledger

- Close multi-step engineering or automation runs with a concise Execution Ledger instead of verbose play-by-play narration:

  - **Mode and Plane**: Execution mode used and where work ran (Cloud VM vs. Local Bridger).
  - **Files / Artifacts Changed**: Exact files created, edited, or linked.
  - **Verification Gate**: Command or check run and exact pass/fail outcome.
  - **State / Rollback**: Updated `BOARD.json`, checkpoint/branch ref, or next step if blocked.

## Gotchas

- Never poll `AntiGem_Bridge/outbox/` in a tight loop inside the main thread; delegate polling to a subagent or use email wake-ups (`# REPLY: email` + `# CHAT: <slug>` + `# TO_EMAIL: <active_gmail>`).
- Always upload Bridger task `.md` files with `mime_type: "application/octet-stream"` via `file://` URI so Drive never converts them to Google Docs.
- Keep `SKILL.md` and workspace state files free of secrets, API keys, and raw credentials.
- Respect platform boundaries: cloud skills are prompt-enforced (not binary `hooks.json` interceptors), and local filesystems or local MCP servers are reached only through Bridger.
