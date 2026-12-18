---
name: spawn-mini-swarm
description: Orchestrate a two-tier Agent -> Subagents -> Local Swarms architecture for large multi-step tasks (4+ subtasks across repos or modules). Parallel cloud subagents each dispatch isolated # WORKTREE: local agent tasks with # SWARM: 1 so agy/claude/opencode/codex spawn internal parallel subagents and return <thinking>-stripped Execution Ledgers.
---
# spawn-mini-swarm

Orchestrate **Agent → Subagents → Local Swarms** for large, complex tasks across multiple modules, services, or repositories.

## Rules

1. **Tier 1 (Cloud Fan-Out):** Spawn 2–4 parallel `invoke_subagent` workers, each owning a clear domain/module boundary with its own `# WORKTREE: <branch>` and `# CHECKPOINT: 1`.
2. **Tier 2 (Local Swarm Delegation):** Each cloud subagent dispatches `# MODE: harness` with `# AGENT: agy|claude|opencode|codex`, `# SWARM: 1`, `# WORKTREE: <branch>`, and `# VERIFY: <cmd>`. `# SWARM: 1` instructs the local agent to spawn internal parallel subagents inside its isolated worktree.
3. **Compressed Return Path:** Local agents return `<thinking>`-stripped Execution Ledgers (executed commands, files changed, verify gate, clean final output) and update `BOARD.json` + `runs/<task>.json`. Raw logs stay on-device in `~/.antigem_bridge/logs/raw/`.
4. **Coordinator Merge:** Once all cloud subagents wake the coordinator, review receipts, merge/verify worktree branches, and run a final integration check.
5. **Inherit Parent `# CHAT: <chat_slug>`:** Every cloud subagent and local swarm task must include the parent Gemini conversation's exact `# CHAT: <chat_slug>` header so all swarm runs stay grouped under one single AntiGem chat (never omit `# CHAT:` or mint per-worker slugs).
