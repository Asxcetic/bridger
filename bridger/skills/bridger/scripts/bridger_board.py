#!/usr/bin/env python3
"""Per-project Shared Drive Blackboard (BOARD.json) & 6-field JSON Receipt manager.

Pure Python 3 stdlib CLI:
  - update  : write runs/<task>.json receipt + atomically update BOARD.json (with fcntl.flock)
  - receipt : print a 6-field receipt JSON for a run
  - show    : print current BOARD.json for a project
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    import bridger_repo_map  # noqa: E402
except ImportError:
    bridger_repo_map = None  # type: ignore[assignment]

RECENT_RUNS_LIMIT = 10


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify_project(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "").strip()).strip("_") or "default"


def slugify_task_stem(task_name: str) -> str:
    stem = Path(task_name or "task").stem
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", stem).strip("_")[:80] or "task"


def _run_git(args: list[str], cwd: Path, timeout: int = 10) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def detect_git_meta(workdir: Path) -> tuple[str | None, str | None, list[str]]:
    """Return (branch, short_sha, files_changed) or (None, None, []) for non-Git dirs."""
    rc, inside = _run_git(["rev-parse", "--is-inside-work-tree"], workdir)
    if rc != 0 or inside.lower() != "true":
        return None, None, []

    _, branch = _run_git(["branch", "--show-current"], workdir)
    rc_sha, sha = _run_git(["rev-parse", "--short", "HEAD"], workdir)
    short_sha = sha if rc_sha == 0 and sha else None

    files: list[str] = []
    seen: set[str] = set()
    _, status_out = _run_git(["status", "--porcelain"], workdir)
    for line in status_out.splitlines():
        if len(line) < 4:
            continue
        path_part = line[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        if path_part and not path_part.startswith(".bridger/") and path_part not in seen:
            seen.add(path_part)
            files.append(path_part)

    # If working tree is clean, report files touched in HEAD commit
    if not files and short_sha:
        rc_head, head_files = _run_git(["diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "HEAD"], workdir)
        if rc_head == 0 and head_files:
            for ln in head_files.splitlines():
                p = ln.strip()
                if p and p not in seen:
                    seen.add(p)
                    files.append(p)

    return (branch or None), short_sha, files[:30]


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def build_receipt(
    exit_code: int,
    sha: str | None,
    files_changed: list[str],
    verify_passed: bool,
    error_1line: str = "",
    *,
    commands_count: int | None = None,
    mode: str = "",
    agent: str = "",
) -> dict:
    clean_err = " ".join((error_1line or "").splitlines()).strip()[:200]
    ok = (exit_code == 0) and bool(verify_passed)
    rec: dict = {
        "ok": ok,
        "exit_code": int(exit_code),
        "sha": sha,
        "files_changed": list(files_changed),
        "verify_passed": bool(verify_passed),
        "error_1line": "" if ok else clean_err,
    }
    if commands_count is not None:
        rec["commands_count"] = int(commands_count)
    if mode:
        rec["mode"] = str(mode)
    if agent:
        rec["agent"] = str(agent)
    return rec


def sync_workspace_to_drive(
    bridger_dir: Path,
    project_slug: str,
    receipt_rel: str = "",
    remote_name: str = "gdrive",
    bridge_root: str = "AntiGem_Bridge",
) -> bool:
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        return False
    clean_root = (bridge_root or "").strip().strip("/")
    prefix = f"{remote_name}:{clean_root}/" if clean_root else f"{remote_name}:"
    ok = True
    board_local = bridger_dir / "BOARD.json"
    if board_local.is_file():
        dest = f"{prefix}workspaces/{project_slug}/BOARD.json"
        try:
            proc = subprocess.run(
                [rclone_bin, "copyto", str(board_local), dest, "--quiet"],
                capture_output=True,
                text=True,
                timeout=25,
            )
            if proc.returncode != 0:
                ok = False
        except (OSError, subprocess.SubprocessError):
            ok = False

    if receipt_rel:
        receipt_local = bridger_dir / receipt_rel
        if receipt_local.is_file():
            dest_r = f"{prefix}workspaces/{project_slug}/{receipt_rel}"
            try:
                proc = subprocess.run(
                    [rclone_bin, "copyto", str(receipt_local), dest_r, "--quiet"],
                    capture_output=True,
                    text=True,
                    timeout=25,
                )
                if proc.returncode != 0:
                    ok = False
            except (OSError, subprocess.SubprocessError):
                ok = False
    return ok


def update_board(
    workdir: Path,
    project_name: str,
    task_name: str,
    exit_code: int,
    verify_passed: bool = True,
    error_1line: str = "",
    next_step: str = "",
    sync_drive: bool = False,
    remote_name: str = "gdrive",
    bridge_root: str = "AntiGem_Bridge",
    commands_count: int | None = None,
    mode: str = "",
    agent: str = "",
) -> tuple[dict, dict]:
    """Write runs/<task>.json receipt and atomically update BOARD.json under flock."""
    workdir = workdir.resolve()
    if bridger_repo_map is not None:
        bridger_dir = bridger_repo_map.init_bridger_dir(workdir, project_name)
    else:
        bridger_dir = workdir / ".bridger"
        bridger_dir.mkdir(parents=True, exist_ok=True)

    runs_dir = bridger_dir / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)

    project_display = (project_name or "").strip() or workdir.name
    project_slug = slugify_project(project_display)
    task_stem = slugify_task_stem(task_name)
    receipt_rel = f"runs/{task_stem}.json"

    branch, sha, files_changed = detect_git_meta(workdir)
    receipt = build_receipt(
        exit_code=exit_code,
        sha=sha,
        files_changed=files_changed,
        verify_passed=verify_passed,
        error_1line=error_1line,
        commands_count=commands_count,
        mode=mode,
        agent=agent,
    )
    _atomic_write_json(bridger_dir / receipt_rel, receipt)

    lock_path = bridger_dir / "board.lock"
    board_path = bridger_dir / "BOARD.json"
    with lock_path.open("a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            existing: dict = {}
            if board_path.is_file():
                try:
                    loaded = json.loads(board_path.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except (OSError, ValueError):
                    existing = {}

            recent_runs = [str(x) for x in (existing.get("recent_runs") or []) if isinstance(x, str)]
            if receipt_rel in recent_runs:
                recent_runs.remove(receipt_rel)
            recent_runs.insert(0, receipt_rel)
            recent_runs = recent_runs[:RECENT_RUNS_LIMIT]

            blockers = [str(x) for x in (existing.get("blockers") or []) if isinstance(x, str)]
            if not receipt["ok"]:
                err_msg = receipt["error_1line"] or f"{task_name} failed (exit {exit_code})"
                if err_msg not in blockers:
                    blockers.insert(0, err_msg)
                blockers = blockers[:5]
            else:
                blockers = []

            board = {
                "project": project_display,
                "branch": branch,
                "last_sha": sha,
                "last_task": task_name,
                "last_ok": receipt["ok"],
                "updated_at": utc_now_iso(),
                "blockers": blockers,
                "next_step": next_step.strip() if next_step else str(existing.get("next_step") or ""),
                "recent_runs": recent_runs,
            }
            _atomic_write_json(board_path, board)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    if sync_drive:
        sync_workspace_to_drive(bridger_dir, project_slug, receipt_rel, remote_name, bridge_root)

    return board, receipt


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Manage Bridger per-project BOARD.json and 6-field JSON receipts.")
    sub = parser.add_subparsers(dest="command", required=True)

    for cmd_name in ("update", "receipt"):
        p = sub.add_parser(cmd_name, help=f"Run {cmd_name} for a task")
        p.add_argument("--workdir", required=True)
        p.add_argument("--project", default="")
        p.add_argument("--task", required=True)
        p.add_argument("--exit-code", type=int, default=0)
        p.add_argument("--verify-passed", type=int, default=1)
        p.add_argument("--error-1line", default="")
        p.add_argument("--next-step", default="")
        p.add_argument("--commands-count", type=int, default=None)
        p.add_argument("--mode", default="")
        p.add_argument("--agent", default="")
        p.add_argument("--sync-drive", action="store_true")
        p.add_argument("--remote", default=os.environ.get("RCLONE_REMOTE", "gdrive"))
        p.add_argument("--drive-dir", default=os.environ.get("DRIVE_BRIDGE_DIR", "AntiGem_Bridge"))

    p_show = sub.add_parser("show", help="Print current BOARD.json")
    p_show.add_argument("--workdir", default=".")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command in ("update", "receipt"):
        workdir = Path(args.workdir).expanduser().resolve()
        if not workdir.is_dir():
            print(f"[bridger_board] ERROR: workdir does not exist: {workdir}", file=sys.stderr)
            return 1
        board, receipt = update_board(
            workdir=workdir,
            project_name=args.project,
            task_name=args.task,
            exit_code=args.exit_code,
            verify_passed=bool(args.verify_passed),
            error_1line=args.error_1line,
            next_step=args.next_step,
            sync_drive=args.sync_drive,
            commands_count=args.commands_count,
            mode=args.mode,
            agent=args.agent,
            remote_name=args.remote,
            bridge_root=args.drive_dir,
        )
        print(json.dumps(receipt if args.command == "receipt" else {"board": board, "receipt": receipt}, indent=2))
        return 0

    if args.command == "show":
        board_path = Path(args.workdir).expanduser().resolve() / ".bridger" / "BOARD.json"
        if not board_path.is_file():
            print(json.dumps({"ok": False, "error": f"BOARD.json not found at {board_path}"}))
            return 1
        print(board_path.read_text(encoding="utf-8", errors="replace"), end="")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
