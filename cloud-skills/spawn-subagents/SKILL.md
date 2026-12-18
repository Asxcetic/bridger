---
name: spawn-subagents
description: Fan out medium multi-step tasks (2 to 4 independent subtasks) across parallel cloud subagents that delegate to isolated local agents (# MODE: agent / # AGENT: agy|claude|codex|opencode + # WORKTREE:) so the main model avoids O(N^2) synchronous loop bloat and ingests only <thinking>-stripped Execution Ledgers and BOARD.json receipts.
---
# spawn-subagents

Use this skill to offload multi-step work from the main session into **2–4 parallel subagents** (Agent → Subagent pattern), preventing synchronous loop bloat in the main context window.

## Rules

1. **Delegate Multi-Step Local Work to Agents by Default:** Each cloud subagent (`invoke_subagent`) dispatches a local agent task (`# MODE: agent` or `# MODE: harness` with `# AGENT: agy|claude|codex|opencode`, `# CHECKPOINT: 1`, `# VERIFY: <cmd>`) so the local agent absorbs all $N$ commands/retries in its own disposable context.
2. **Reserve `# MODE: harness` (no agent) / `# MODE: bash` for 1-Shot Atomic Ops:** Only use shell-only modes for single deterministic commands (e.g., applying `# BUNDLE:`, status check, single verify).
3. **Worktree Isolation:** Always assign a distinct `# WORKTREE: <branch>` whenever 2+ parallel workers modify the same Git repository.
4. **Zero Main-Context Polling:** Do not poll in the main session; let `invoke_subagent` wake the coordinator asynchronously. Inspect only the `<thinking>`-stripped Execution Ledger (`outbox/`) and `runs/<task>.json` receipt.
5. **Inherit Parent `# CHAT: <chat_slug>`:** Pass the parent Gemini conversation's exact `# CHAT: <chat_slug>` into every subagent prompt and every queued Bridger task header so all parallel agent/harness runs group into the same single AntiGem chat (never omit `# CHAT:` or invent a per-subagent slug).
