#!/usr/bin/env python3
"""Local Bridger Harness Runtime.

Provides:
  1. Hidden git checkpoints (refs/bridger/checkpoints/<ts>) & safe rollback
  2. Isolated git worktree execution (# WORKTREE: <branch>)
  3. Static dangerous-command guard for unattended runs
  4. Unified multi-CLI context injection (agy, claude, codex, opencode) + bash mode
  5. Deterministic verification gate (# VERIFY: + optional .bridger/hooks.json)
  6. Manus-style raw log offloading (.bridger/logs/) + compact structured diagnostics
  7. OpenCode-style 3-strike doom-loop detector via .bridger/progress.jsonl
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import bridger_repo_map  # noqa: E402
try:
    import bridger_board  # noqa: E402
except ImportError:
    bridger_board = None  # type: ignore[assignment]

try:
    import bridger_ledger  # noqa: E402
except ImportError:
    bridger_ledger = None  # type: ignore[assignment]

DOOM_LOOP_EXIT_CODE = 86
DANGEROUS_CMD_EXIT_CODE = 126
MAX_COMPACT_TAIL_LINES = 40
MAX_COMPACT_CHARS = 3800

DANGEROUS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("rm -rf / or root", re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+(/(\s|$)|/\*|\$HOME(\s|$)|~/?(\s|$))")),
    ("mkfs filesystem format", re.compile(r"\bmkfs\.[a-z0-9]+\b")),
    ("raw dd write to /dev", re.compile(r"\bdd\s+.*\bof=/dev/")),
    ("fork bomb", re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;")),
    ("force push to main/master", re.compile(r"\bgit\s+push\b.*(--force|-f)\b.*\b(main|master)\b")),
]

ERROR_LINE_RE = re.compile(
    r"(Traceback \(most recent call last\)|SyntaxError|AssertionError|What went wrong|\bERROR\b|\berror:|\be:\s|\bFAIL\b|\bfatal:)",
    re.IGNORECASE,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_stamp_slug() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def run_git(args: list[str], cwd: Path, timeout: int = 20) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def check_dangerous_command(text: str) -> str | None:
    for label, pat in DANGEROUS_PATTERNS:
        if pat.search(text):
            return label
    return None


def create_checkpoint(workdir: Path, label: str = "task") -> str:
    """Create a hidden git checkpoint under refs/bridger/checkpoints/<ts>_<label>."""
    if not bridger_repo_map.is_git_repo(workdir):
        return ""
    safe_label = re.sub(r"[^a-zA-Z0-9._-]+", "_", label).strip("_")[:40] or "task"
    ref_name = f"refs/bridger/checkpoints/{utc_stamp_slug()}_{safe_label}"

    # Try git stash create (captures tracked modified/staged files without touching HEAD or working tree)
    rc, oid, _ = run_git(["stash", "create", f"bridger-checkpoint:{safe_label}"], workdir)
    if rc == 0 and oid:
        rc2, _, _ = run_git(["update-ref", ref_name, oid], workdir)
        if rc2 == 0:
            return ref_name

    # Clean working tree: point checkpoint ref directly at HEAD commit
    rc_head, head_oid, _ = run_git(["rev-parse", "HEAD"], workdir)
    if rc_head == 0 and head_oid:
        rc2, _, _ = run_git(["update-ref", ref_name, head_oid], workdir)
        if rc2 == 0:
            return ref_name
    return ""


def list_checkpoints(workdir: Path, limit: int = 20) -> list[dict[str, str]]:
    if not bridger_repo_map.is_git_repo(workdir):
        return []
    rc, out, _ = run_git(
        [
            "for-each-ref",
            "--sort=-creatordate",
            "--format=%(refname)|%(objectname:short)|%(creatordate:iso-strict)",
            "refs/bridger/checkpoints",
        ],
        workdir,
    )
    if rc != 0 or not out:
        return []
    items: list[dict[str, str]] = []
    for line in out.splitlines()[:limit]:
        parts = line.split("|", 2)
        if len(parts) == 3:
            items.append({"ref": parts[0], "sha": parts[1], "created_at": parts[2]})
    return items


def rollback_checkpoint(workdir: Path, ref_name: str) -> tuple[bool, str]:
    if not ref_name.startswith("refs/bridger/checkpoints/"):
        return False, "Ref must start with refs/bridger/checkpoints/"
    if not bridger_repo_map.is_git_repo(workdir):
        return False, "Workspace is not a git repository."
    rc, oid, err = run_git(["rev-parse", "--verify", ref_name], workdir)
    if rc != 0 or not oid:
        return False, f"Checkpoint ref not found: {ref_name} ({err})"

    # Restore tracked working tree files from checkpoint tree without rewriting git history
    rc_tree, _, err_tree = run_git(["checkout", oid, "--", "."], workdir)
    if rc_tree != 0:
        return False, f"Rollback failed: {err_tree}"

    bridger_dir = bridger_repo_map.init_bridger_dir(workdir)
    append_progress(
        bridger_dir,
        {
            "ts": utc_now_iso(),
            "task": "rollback",
            "mode": "rollback",
            "checkpoint_ref": ref_name,
            "exit_code": 0,
            "verify_exit": 0,
            "error_hash": "",
            "diff_stat": f"Restored from {ref_name} ({oid[:8]})",
        },
    )
    return True, f"Restored workspace files from {ref_name} ({oid[:8]})"


def ensure_worktree(workdir: Path, branch_name: str) -> tuple[Path, str]:
    """Create or reuse an isolated git worktree under .bridger/worktrees/<safe_branch>."""
    if not bridger_repo_map.is_git_repo(workdir):
        return workdir, ""
    safe_branch = re.sub(r"[^a-zA-Z0-9._/-]+", "-", branch_name.strip()).strip("-/")
    if not safe_branch:
        return workdir, ""
    dir_slug = safe_branch.replace("/", "__")
    wt_root = workdir / ".bridger" / "worktrees"
    wt_root.mkdir(parents=True, exist_ok=True)
    wt_path = wt_root / dir_slug

    if (wt_path / ".git").exists():
        return wt_path, safe_branch

    rc, _, err = run_git(["worktree", "add", "-B", safe_branch, str(wt_path), "HEAD"], workdir, timeout=30)
    if rc != 0:
        # Fallback: try checking out existing branch directly
        rc2, _, err2 = run_git(["worktree", "add", str(wt_path), safe_branch], workdir, timeout=30)
        if rc2 != 0:
            raise RuntimeError(f"git worktree add failed for {safe_branch}: {err or err2}")
    return wt_path, safe_branch


def unwrap_code_fence(raw: str) -> str:
    stripped = raw.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[0].lstrip().startswith("```") and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return stripped


def extract_first_error_block(output: str, max_lines: int = 20) -> str:
    lines = output.splitlines()
    for idx, line in enumerate(lines):
        if ERROR_LINE_RE.search(line):
            start = max(0, idx - 2)
            end = min(len(lines), idx + max_lines)
            return "\n".join(lines[start:end]).strip()
    return "\n".join(lines[-12:]).strip() if lines else ""


def compute_error_hash(error_block: str) -> str:
    if not error_block.strip():
        return ""
    # Normalize volatile timestamps, hex addresses, tmp paths, and line numbers
    norm = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[^\s]*", "<TS>", error_block)
    norm = re.sub(r"0x[0-9a-fA-F]+", "<HEX>", norm)
    norm = re.sub(r"/data/user/\d+/[^\s:\"']+/tmp/[^\s:\"']+", "<TMP>", norm)
    tmpdir_env = os.environ.get("TMPDIR", "").strip().rstrip("/")
    if tmpdir_env:
        norm = re.sub(re.escape(tmpdir_env) + r"/[^\s:\"']+", "<TMP>", norm)
    norm = re.sub(r"/tmp/[^\s:\"']+", "<TMP>", norm)
    norm = re.sub(r"slot_[A-Za-z0-9]+", "<SLOT>", norm)
    norm = re.sub(r"\bpid\s*=?\s*\d+\b", "pid=<PID>", norm, flags=re.IGNORECASE)
    norm = " ".join(norm.split())[:600]
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]


def read_recent_progress(bridger_dir: Path, limit: int = 20) -> list[dict]:
    pfile = bridger_dir / "progress.jsonl"
    if not pfile.is_file():
        return []
    records: list[dict] = []
    try:
        for line in pfile.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    records.append(obj)
            except ValueError:
                continue
    except OSError:
        return []
    return records[-limit:]


def append_progress(bridger_dir: Path, record: dict) -> None:
    pfile = bridger_dir / "progress.jsonl"
    try:
        with pfile.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def check_doom_loop(bridger_dir: Path, error_hash: str, strike_limit: int = 3) -> int:
    """Return consecutive failure count (including current failure) matching error_hash."""
    if not error_hash:
        return 0
    recent = read_recent_progress(bridger_dir, limit=10)
    streak = 1  # current failure
    for rec in reversed(recent):
        rc = int(rec.get("exit_code") or 0)
        vrc = int(rec.get("verify_exit") or 0)
        if rc == 0 and vrc == 0:
            break
        if str(rec.get("error_hash") or "") == error_hash:
            streak += 1
        else:
            break
    return streak if streak >= strike_limit else streak


def load_hooks(bridger_dir: Path) -> dict[str, str]:
    hfile = bridger_dir / "hooks.json"
    if not hfile.is_file():
        return {}
    try:
        obj = json.loads(hfile.read_text(encoding="utf-8", errors="replace"))
        if isinstance(obj, dict):
            return {str(k): str(v) for k, v in obj.items() if isinstance(v, str) and v.strip()}
    except (OSError, ValueError):
        pass
    return {}


def build_cli_prompt(
    body: str,
    exec_dir: Path,
    phase: str,
    swarm: bool = False,
    elevate: str = "none",
) -> str:
    header_parts = [
        f"[Bridger] Workspace: {exec_dir} | Phase: {phase.upper()} (check .bridger/repo_map.md)",
        "Execute end-to-end autonomously; finish with concise commands run, files changed, and outcome (no thinking dumps).",
        "- Non-interactive Bridger run: do NOT call AskUserQuestion. Use the workspace path above or fail fast with a clear blocker.",
    ]
    elev = (elevate or "none").strip().lower()
    if elev in ("adb", "shizuku", "root"):
        header_parts.append(f"- Explicit user authorization granted for elevated access: `{elev}`.")
    if (exec_dir / "package.json").is_file():
        pm = "npm" if (exec_dir / "package-lock.json").is_file() else "pnpm"
        header_parts.append(f"- Node package manager for this repo: `{pm}`.")
    if swarm:
        header_parts.append(
            "- SWARM MODE ENABLED: Decompose independent sub-tasks and spawn parallel internal subagents/workers inside this isolated workspace, then verify and synthesize their combined result."
        )
    if phase == "plan":
        header_parts.append("- PLAN MODE (READ-ONLY): Do NOT modify tracked files. Produce a concise implementation plan and diff outline.")
    else:
        header_parts.append("- ACT MODE: Make minimal, focused edits and ensure verification passes.")
    return "\n".join(header_parts) + "\n\n" + body


def run_shell(cmd_text: str, cwd: Path, timeout: int = 600) -> tuple[int, str]:
    import shlex
    clean_env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8") as tf:
        tf.write(f"cd {shlex.quote(str(cwd))}\n{cmd_text}\n")
        tmp_path = tf.name
    try:
        proc = subprocess.run(
            ["bash", "-euo", "pipefail", tmp_path],
            cwd=str(cwd),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
        return proc.returncode, combined
    except subprocess.TimeoutExpired:
        return 124, f"[bridger_harness] Command timed out after {timeout}s"
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def run_cli_agent(
    agent: str,
    prompt_text: str,
    exec_dir: Path,
    task_name: str,
    project_name: str,
    jarvis_runner: str,
    *,
    swarm: bool = False,
    elevate: str = "none",
    chat_slug: str = "",
) -> tuple[int, str]:
    all_in_ui = os.environ.get("BRIDGER_ALL_AGENTS_IN_UI", "1").strip().lower() not in ("0", "false", "no", "off")
    if agent in ("agy", "claude", "codex", "opencode") and (agent == "agy" or all_in_ui):
        if jarvis_runner and os.path.isfile(jarvis_runner):
            with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tf:
                tf.write(prompt_text)
                pfile = tf.name
            try:
                proc = subprocess.run(
                    [sys.executable, jarvis_runner, "--agent", agent, "--mode", ("swarm" if swarm else "harness"), "--title", task_name, "--project", project_name, "--cwd", str(exec_dir), "--elevate", elevate, "--chat", chat_slug, "--prompt-file", pfile],
                    cwd=str(exec_dir),
                    capture_output=True,
                    text=True,
                    timeout=900,
                )
                combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
                if proc.returncode == 0 or agent == "agy":
                    return proc.returncode, combined
            finally:
                try:
                    os.unlink(pfile)
                except OSError:
                    pass
        elif agent == "agy":
            return 1, f"[bridger_harness] ERROR: jarvis_runner.py not found at {jarvis_runner}"

    if agent == "claude":
        cmd = ["claude", "-p", prompt_text]
    elif agent == "codex":
        cmd = ["codex", "exec", prompt_text]
    elif agent == "opencode":
        cmd = ["opencode", "run", prompt_text]
    else:
        cmd = [agent, prompt_text]

    try:
        proc = subprocess.run(cmd, cwd=str(exec_dir), capture_output=True, text=True, timeout=900)
        combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
        return proc.returncode, combined
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, f"[bridger_harness] Agent execution error ({agent}): {exc}"


def cmd_run(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    workdir = Path(args.workdir).expanduser().resolve()
    if not workdir.is_dir():
        print(f"[bridger_harness] ERROR: workdir does not exist: {workdir}")
        return 1

    project_name = args.project.strip() or workdir.name
    bridger_dir = bridger_repo_map.init_bridger_dir(workdir, project_name)
    hooks = load_hooks(bridger_dir)

    raw_body = Path(args.body_file).read_text(encoding="utf-8", errors="replace")
    body = unwrap_code_fence(raw_body)
    if not body:
        print("[bridger_harness] ERROR: Empty harness task body.")
        return 1

    phase = (args.phase or "act").strip().lower()
    agent = (args.agent or "none").strip().lower()
    verify_cmd = (args.verify or "").strip() or hooks.get("verify", "")
    regression_cmd = hooks.get("regression", "")

    # Static dangerous-command check
    if not args.allow_dangerous:
        for label_src, snippet in (("body", body), ("verify", verify_cmd), ("regression", regression_cmd)):
            if snippet:
                hit = check_dangerous_command(snippet)
                if hit:
                    print(f"[bridger_harness] BLOCKED dangerous pattern ({hit}) in {label_src}. Pass # ALLOW_DANGEROUS: 1 to override.")
                    return DANGEROUS_CMD_EXIT_CODE

    # Optional worktree isolation
    exec_dir = workdir
    active_worktree = ""
    if args.worktree:
        try:
            exec_dir, active_worktree = ensure_worktree(workdir, args.worktree)
        except RuntimeError as exc:
            print(f"[bridger_harness] ERROR: {exc}")
            return 1

    # Hidden git checkpoint before mutating in act mode
    checkpoint_ref = ""
    if args.checkpoint and phase == "act":
        checkpoint_ref = create_checkpoint(exec_dir, label=Path(args.task).stem)

    # Refresh repo map before agent runs
    repo_map_path = bridger_dir / "repo_map.md"
    if not repo_map_path.is_file():
        repo_map_path.write_text(bridger_repo_map.generate_repo_map(workdir, project_name), encoding="utf-8")

    swarm = bool(getattr(args, "swarm", False))

    # Execute main task
    if agent == "none":
        main_rc, main_out = run_shell(body, exec_dir)
    else:
        elevate = getattr(args, "elevate", "none") or "none"
        chat_slug = getattr(args, "chat", "") or ""
        wrapped_prompt = build_cli_prompt(body, exec_dir, phase, swarm=swarm, elevate=elevate)
        main_rc, main_out = run_cli_agent(
            agent,
            wrapped_prompt,
            exec_dir,
            args.task,
            project_name,
            args.jarvis_runner,
            swarm=swarm,
            elevate=elevate,
            chat_slug=chat_slug,
        )

    # Deterministic verification gate (runs when main task passed and phase == act)
    verify_rc = 0
    verify_out = ""
    if main_rc == 0 and phase == "act" and verify_cmd:
        verify_rc, verify_out = run_shell(verify_cmd, exec_dir)

    reg_rc = 0
    reg_out = ""
    if main_rc == 0 and verify_rc == 0 and phase == "act" and regression_cmd:
        reg_rc, reg_out = run_shell(regression_cmd, exec_dir)

    overall_rc = main_rc if main_rc != 0 else (verify_rc if verify_rc != 0 else reg_rc)

    # Combine & offload full raw log to .bridger/logs/ (Manus pattern)
    log_sections = [f"=== MAIN OUTPUT (exit {main_rc}) ===\n{main_out}"]
    if verify_cmd:
        log_sections.append(f"\n=== VERIFY ({verify_cmd}) (exit {verify_rc}) ===\n{verify_out}")
    if regression_cmd and main_rc == 0 and verify_rc == 0:
        log_sections.append(f"\n=== REGRESSION ({regression_cmd}) (exit {reg_rc}) ===\n{reg_out}")
    full_log = "\n".join(log_sections).strip() + "\n"

    safe_task = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(args.task).stem)[:50] or "task"
    raw_log_file = bridger_dir / "logs" / f"{utc_stamp_slug()}_{safe_task}.log"
    raw_log_file.write_text(full_log, encoding="utf-8")

    # Git diff summary
    diff_stat = ""
    if bridger_repo_map.is_git_repo(exec_dir):
        _, ds, _ = run_git(["diff", "--stat"], exec_dir)
        _, untracked, _ = run_git(["status", "--short"], exec_dir)
        diff_stat = ds or ("(no tracked diff)" if not untracked else "\n".join(untracked.splitlines()[:15]))

    # Error signature & 3-strike doom-loop detection
    error_block = ""
    error_hash = ""
    doom_streak = 0
    doom_tripped = False
    if overall_rc != 0:
        fail_src = verify_out if (main_rc == 0 and verify_rc != 0) else (reg_out if reg_rc != 0 else main_out)
        error_block = extract_first_error_block(fail_src or full_log)
        error_hash = compute_error_hash(error_block)
        doom_streak = check_doom_loop(bridger_dir, error_hash, strike_limit=3)
        if doom_streak >= 3:
            doom_tripped = True
            overall_rc = DOOM_LOOP_EXIT_CODE

    duration_s = round(time.monotonic() - t0, 2)
    append_progress(
        bridger_dir,
        {
            "ts": utc_now_iso(),
            "task": args.task,
            "mode": "harness",
            "agent": agent,
            "phase": phase,
            "worktree": active_worktree,
            "checkpoint_ref": checkpoint_ref,
            "exit_code": main_rc,
            "verify_exit": verify_rc if verify_cmd else 0,
            "regression_exit": reg_rc if regression_cmd else 0,
            "overall_exit": overall_rc,
            "error_hash": error_hash,
            "doom_streak": doom_streak,
            "diff_stat": diff_stat[:300],
            "duration_s": duration_s,
            "raw_log_path": str(raw_log_file),
        },
    )

    # Refresh repo_map.md after successful act runs
    if overall_rc == 0 and phase == "act":
        repo_map_path.write_text(bridger_repo_map.generate_repo_map(workdir, project_name), encoding="utf-8")
        if args.sync_drive:
            bridger_repo_map.sync_context_to_drive(workdir, project_name)

    # Build <thinking>-stripped Execution Ledger & archive raw log under ~/.antigem_bridge/logs/raw/
    ledger_info = None
    commands_count = None
    if bridger_ledger is not None:
        raw_bridge_dir = Path(os.environ.get("LOCAL_BRIDGE_DIR", os.path.expanduser("~/.antigem_bridge")))
        try:
            bridger_ledger.archive_raw_log(full_log, args.task, raw_bridge_dir / "logs" / "raw")
        except OSError:
            pass
        ledger_info = bridger_ledger.build_execution_ledger(
            main_out,
            agent=agent,
            mode="harness",
            exit_code=overall_rc,
            verify_cmd=verify_cmd,
            verify_exit=verify_rc if verify_cmd else 0,
            diff_stat=diff_stat,
            raw_log_path=str(raw_log_file),
            swarm=swarm,
            max_final_chars=MAX_COMPACT_CHARS,
        )
        commands_count = ledger_info.get("commands_count")

    # Write receipt and update BOARD.json
    if bridger_board is not None:
        err_1line = error_block.splitlines()[0].strip()[:200] if error_block else ""
        bridger_board.update_board(
            workdir=exec_dir,
            project_name=project_name,
            task_name=args.task,
            exit_code=overall_rc,
            verify_passed=(verify_rc == 0 and reg_rc == 0),
            error_1line=err_1line,
            sync_drive=args.sync_drive,
            commands_count=commands_count,
            mode="harness",
            agent=agent,
        )

    # Emit compact structured report to stdout (captured into Drive outbox/)
    out_lines = [
        "### Bridger Harness Summary",
        f"- **Phase:** `{phase}` | **Agent:** `{agent}` | **Swarm:** `{'on' if swarm else 'off'}` | **Duration:** `{duration_s}s`",
        f"- **Main Exit:** `{main_rc}` | **Verify Exit:** `{verify_rc if verify_cmd else 'n/a'}` | **Overall Exit:** `{overall_rc}`",
        f"- **Checkpoint:** `{checkpoint_ref or 'none'}` | **Worktree:** `{active_worktree or 'main'}`",
        f"- **Raw Log (on-device):** `{raw_log_file}`",
    ]
    if doom_tripped:
        out_lines.append(
            f"\n### DOOM LOOP TRIPPED ({doom_streak} identical consecutive failures, hash `{error_hash}`)\n"
            "Halting retries to prevent token burn. Inspect the error block below or roll back via:\n"
            f"`python3 ~/.antigem_bridge/bridger_harness.py rollback --workdir {exec_dir} --ref {checkpoint_ref}`"
        )
    if error_block:
        out_lines.append("\n### First Error Block\n```text\n" + error_block[:1200] + "\n```")

    if ledger_info is not None:
        out_lines.append("\n" + ledger_info["markdown"])
        if verify_cmd and verify_out.strip():
            v_tail = verify_out.strip()[-1000:]
            out_lines.append("\n### Verify Output\n```text\n" + v_tail + "\n```")
    else:
        if diff_stat:
            out_lines.append("\n### Diff Stat\n```text\n" + diff_stat[:800] + "\n```")
        tail_lines = full_log.strip().splitlines()[-MAX_COMPACT_TAIL_LINES:]
        tail_text = "\n".join(tail_lines)
        if len(tail_text) > MAX_COMPACT_CHARS:
            tail_text = tail_text[-MAX_COMPACT_CHARS:]
        out_lines.append("\n### Compact Output Tail\n```text\n" + tail_text + "\n```")

    print("\n".join(out_lines))
    return overall_rc


def cmd_apply_bundle(args: argparse.Namespace) -> int:
    """Apply a 1-shot git bundle with hidden checkpoint, optional verify, push, and BOARD.json update."""
    t0 = time.monotonic()
    workdir = Path(args.workdir).expanduser().resolve()
    bundle_path = Path(args.bundle).expanduser().resolve()
    if not workdir.is_dir():
        print(f"[bridger_harness] ERROR: workdir does not exist: {workdir}")
        return 1
    if not bundle_path.is_file():
        print(f"[bridger_harness] ERROR: bundle file not found: {bundle_path}")
        return 1
    if not bridger_repo_map.is_git_repo(workdir):
        print(f"[bridger_harness] ERROR: workdir is not a git repository: {workdir}")
        return 1

    project_name = args.project.strip() or workdir.name
    bridger_dir = bridger_repo_map.init_bridger_dir(workdir, project_name)

    exec_dir = workdir
    active_worktree = ""
    if args.worktree:
        try:
            exec_dir, active_worktree = ensure_worktree(workdir, args.worktree)
        except RuntimeError as exc:
            print(f"[bridger_harness] ERROR: {exc}")
            return 1

    checkpoint_ref = create_checkpoint(exec_dir, label=f"bundle_{Path(args.task).stem}") if args.checkpoint else ""
    tmp_ref = f"refs/tmp/bridger_bundle_{os.getpid()}"

    rc_lh, out_lh, _ = run_git(["bundle", "list-heads", str(bundle_path)], exec_dir, timeout=30)
    bundle_ref = "HEAD"
    if rc_lh == 0 and out_lh.strip():
        refs = [line.split()[1] for line in out_lh.strip().splitlines() if len(line.split()) >= 2]
        if "HEAD" in refs:
            bundle_ref = "HEAD"
        elif "refs/heads/main" in refs:
            bundle_ref = "refs/heads/main"
        elif refs:
            branch_refs = [r for r in refs if r.startswith("refs/heads/")]
            bundle_ref = branch_refs[0] if branch_refs else refs[0]

    rc_fetch, out_fetch, err_fetch = run_git(["fetch", str(bundle_path), f"{bundle_ref}:{tmp_ref}"], exec_dir, timeout=60)
    if rc_fetch != 0:
        err_msg = err_fetch or out_fetch or "git fetch bundle failed"
        if bridger_board is not None:
            bridger_board.update_board(
                workdir=exec_dir, project_name=project_name, task_name=args.task,
                exit_code=rc_fetch, verify_passed=False, error_1line=err_msg, sync_drive=args.sync_drive,
            )
        print(f"[bridger_harness] ERROR: git fetch bundle failed: {err_msg}")
        return rc_fetch

    rc_merge, out_merge, err_merge = run_git(["merge", "--ff-only", tmp_ref], exec_dir, timeout=60)
    if rc_merge != 0:
        # Fallback to cherry-pick range if branches diverged cleanly
        rc_merge, out_merge, err_merge = run_git(["cherry-pick", f"HEAD..{tmp_ref}"], exec_dir, timeout=60)
        if rc_merge != 0:
            run_git(["cherry-pick", "--abort"], exec_dir)
    run_git(["update-ref", "-d", tmp_ref], exec_dir)

    verify_rc = 0
    verify_out = ""
    verify_cmd = (args.verify or "").strip()
    if rc_merge == 0 and verify_cmd:
        verify_rc, verify_out = run_shell(verify_cmd, exec_dir)

    push_rc = 0
    push_out = ""
    if rc_merge == 0 and verify_rc == 0 and args.push:
        _, cur_branch, _ = run_git(["branch", "--show-current"], exec_dir)
        target_branch = args.branch.strip() or cur_branch or "main"
        push_rc, pout, perr = run_git(["push", "origin", target_branch], exec_dir, timeout=60)
        push_out = "\n".join(x for x in (pout, perr) if x)

    overall_rc = rc_merge if rc_merge != 0 else (verify_rc if verify_rc != 0 else push_rc)
    _, head_sha, _ = run_git(["rev-parse", "--short", "HEAD"], exec_dir)
    err_1line = ""
    if overall_rc != 0:
        raw_err = err_merge if rc_merge != 0 else (verify_out if verify_rc != 0 else push_out)
        err_1line = (raw_err.splitlines()[0].strip() if raw_err else f"apply-bundle failed (exit {overall_rc})")[:200]

    if overall_rc == 0:
        (bridger_dir / "repo_map.md").write_text(
            bridger_repo_map.generate_repo_map(workdir, project_name), encoding="utf-8"
        )
        if args.sync_drive:
            bridger_repo_map.sync_context_to_drive(workdir, project_name)

    if bridger_board is not None:
        bridger_board.update_board(
            workdir=exec_dir,
            project_name=project_name,
            task_name=args.task,
            exit_code=overall_rc,
            verify_passed=(verify_rc == 0),
            error_1line=err_1line,
            sync_drive=args.sync_drive,
        )

    duration_s = round(time.monotonic() - t0, 2)
    append_progress(
        bridger_dir,
        {
            "ts": utc_now_iso(),
            "task": args.task,
            "mode": "apply-bundle",
            "worktree": active_worktree,
            "checkpoint_ref": checkpoint_ref,
            "exit_code": rc_merge,
            "verify_exit": verify_rc if verify_cmd else 0,
            "overall_exit": overall_rc,
            "error_hash": compute_error_hash(err_1line) if err_1line else "",
            "duration_s": duration_s,
        },
    )

    lines = [
        "### Bridger Apply-Bundle Summary",
        f"- **HEAD:** `{head_sha or 'unknown'}` | **Duration:** `{duration_s}s` | **Overall Exit:** `{overall_rc}`",
        f"- **Checkpoint:** `{checkpoint_ref or 'none'}` | **Worktree:** `{active_worktree or 'main'}`",
        f"- **Merge Exit:** `{rc_merge}` | **Verify Exit:** `{verify_rc if verify_cmd else 'n/a'}` | **Push Exit:** `{push_rc if args.push else 'skipped'}`",
    ]
    if err_1line:
        lines.append(f"- **Error:** `{err_1line}`")
    if verify_out:
        lines.append("\n### Verify Output\n```text\n" + verify_out[-1200:] + "\n```")
    print("\n".join(lines))
    return overall_rc


def cmd_status(args: argparse.Namespace) -> int:
    workdir = Path(args.workdir).expanduser().resolve()
    bridger_dir = workdir / ".bridger"
    state_obj = {}
    if (bridger_dir / "state.json").is_file():
        try:
            state_obj = json.loads((bridger_dir / "state.json").read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            state_obj = {}
    payload = {
        "ok": True,
        "workdir": str(workdir),
        "initialized": bridger_dir.is_dir(),
        "state": state_obj,
        "recent_progress": read_recent_progress(bridger_dir, limit=15),
        "checkpoints": list_checkpoints(workdir, limit=15),
    }
    print(json.dumps(payload, indent=2))
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Local Bridger Harness Runtime.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Execute a harness task")
    p_run.add_argument("--workdir", required=True)
    p_run.add_argument("--project", default="")
    p_run.add_argument("--task", default="harness_task.md")
    p_run.add_argument("--body-file", required=True)
    p_run.add_argument("--phase", default="act", choices=("plan", "act"))
    p_run.add_argument("--agent", default="none")
    p_run.add_argument("--verify", default="")
    p_run.add_argument("--checkpoint", type=int, default=1)
    p_run.add_argument("--worktree", default="")
    p_run.add_argument("--swarm", action="store_true")
    p_run.add_argument("--allow-dangerous", action="store_true")
    p_run.add_argument("--elevate", default="none", choices=("none", "adb", "shizuku", "root"))
    p_run.add_argument("--chat", default="")
    p_run.add_argument("--jarvis-runner", default=os.path.expanduser("~/.antigem_bridge/jarvis_runner.py"))
    p_run.add_argument("--sync-drive", action="store_true")

    p_cp = sub.add_parser("checkpoint", help="Create a hidden git checkpoint")
    p_cp.add_argument("--workdir", default=".")
    p_cp.add_argument("--label", default="manual")

    p_lcp = sub.add_parser("list-checkpoints", help="List hidden git checkpoints")
    p_lcp.add_argument("--workdir", default=".")

    p_rb = sub.add_parser("rollback", help="Rollback tracked files to a checkpoint ref")
    p_rb.add_argument("--workdir", default=".")
    p_rb.add_argument("--ref", required=True)

    p_st = sub.add_parser("status", help="Output JSON harness status")
    p_st.add_argument("--workdir", default=".")

    p_ab = sub.add_parser("apply-bundle", help="Apply a 1-shot git bundle with checkpoint, verify, and BOARD.json update")
    p_ab.add_argument("--workdir", required=True)
    p_ab.add_argument("--bundle", required=True)
    p_ab.add_argument("--project", default="")
    p_ab.add_argument("--task", default="apply_bundle.md")
    p_ab.add_argument("--branch", default="")
    p_ab.add_argument("--worktree", default="")
    p_ab.add_argument("--verify", default="")
    p_ab.add_argument("--checkpoint", type=int, default=1)
    p_ab.add_argument("--push", action="store_true")
    p_ab.add_argument("--sync-drive", action="store_true")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "checkpoint":
        ref = create_checkpoint(Path(args.workdir).expanduser().resolve(), args.label)
        if not ref:
            print("[bridger_harness] Could not create checkpoint (not a git repo or no HEAD).", file=sys.stderr)
            return 1
        print(ref)
        return 0
    if args.command == "list-checkpoints":
        print(json.dumps({"ok": True, "checkpoints": list_checkpoints(Path(args.workdir).expanduser().resolve())}, indent=2))
        return 0
    if args.command == "rollback":
        ok, msg = rollback_checkpoint(Path(args.workdir).expanduser().resolve(), args.ref)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if args.command == "status":
        return cmd_status(args)
    if args.command == "apply-bundle":
        return cmd_apply_bundle(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
