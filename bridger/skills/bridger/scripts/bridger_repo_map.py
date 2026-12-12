#!/usr/bin/env python3
"""Zero-dependency Repo Map generator & .bridger/ state initializer.

Generates a token-budgeted (~1,500 tokens / <12 KB) structural map of any
project workspace using Python's stdlib ast (for .py) and lightweight regex
extractors (for JS/TS, Kotlin, Java, Dart, Go, Rust, Bash), plus git status,
recent commits, and detected test/build commands.
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

IGNORE_DIRS = {
    ".git",
    ".bridger",
    "node_modules",
    "build",
    ".gradle",
    "dist",
    "out",
    "target",
    "venv",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".idea",
    ".vscode",
    ".cxx",
    ".dart_tool",
    "Pods",
    ".next",
    ".nuxt",
    "coverage",
}

CODE_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".kt",
    ".kts",
    ".java",
    ".dart",
    ".sh",
    ".bash",
    ".go",
    ".rs",
}

PRIORITY_FILENAMES = {
    "readme.md",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "cargo.toml",
    "go.mod",
    "pubspec.yaml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle.kts",
    "makefile",
    "dockerfile",
}

MAX_FILE_BYTES = 256 * 1024
DEFAULT_MAX_CHARS = 9000

REGEX_EXTRACTORS: dict[str, list[re.Pattern[str]]] = {
    "js": [
        re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z0-9_$]+\s*\([^)]*\))"),
        re.compile(r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+([A-Za-z0-9_$]+)"),
        re.compile(r"^\s*(?:export\s+)?(?:interface|type)\s+([A-Za-z0-9_$]+)"),
        re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z0-9_$]+)\s*=\s*(?:async\s*)?\([^)]*\)\s*=>"),
    ],
    "kt": [
        re.compile(r"^\s*(?:(?:public|private|internal|protected|open|abstract|data|sealed|enum)\s+)*(?:class|object|interface)\s+([A-Za-z0-9_]+)"),
        re.compile(r"^\s*(?:(?:public|private|internal|protected|override|suspend|inline)\s+)*fun\s+([A-Za-z0-9_<>]+\s*\([^)]*\))"),
    ],
    "dart": [
        re.compile(r"^\s*(?:abstract\s+)?(?:class|mixin|enum)\s+([A-Za-z0-9_]+)"),
        re.compile(r"^(?:Future<[^>]+>|void|int|double|bool|String|Widget|dynamic)\s+([A-Za-z0-9_]+\s*\([^)]*\))"),
    ],
    "sh": [
        re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_-]*)\s*\(\)\s*\{"),
        re.compile(r"^\s*function\s+([A-Za-z_][A-Za-z0-9_-]*)"),
    ],
    "go": [
        re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z0-9_]+\s*\([^)]*\))"),
        re.compile(r"^\s*type\s+([A-Za-z0-9_]+\s+(?:struct|interface))"),
    ],
    "rs": [
        re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z0-9_]+\s*\([^)]*\))"),
        re.compile(r"^\s*(?:pub\s+)?(?:struct|enum|trait)\s+([A-Za-z0-9_]+)"),
    ],
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_cmd(cmd: list[str], cwd: Path, timeout: int = 10) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def is_git_repo(project_dir: Path) -> bool:
    rc, out = run_cmd(["git", "rev-parse", "--is-inside-work-tree"], project_dir)
    return rc == 0 and out.strip().lower() == "true"


def ensure_git_exclude(project_dir: Path, pattern: str = ".bridger/") -> None:
    if not is_git_repo(project_dir):
        return
    rc, git_dir_raw = run_cmd(["git", "rev-parse", "--git-dir"], project_dir)
    if rc != 0 or not git_dir_raw:
        return
    git_dir = Path(git_dir_raw)
    if not git_dir.is_absolute():
        git_dir = (project_dir / git_dir).resolve()
    exclude_file = git_dir / "info" / "exclude"
    try:
        exclude_file.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude_file.read_text(encoding="utf-8", errors="replace") if exclude_file.exists() else ""
        lines = [ln.strip() for ln in existing.splitlines()]
        if pattern not in lines:
            sep = "" if (not existing or existing.endswith("\n")) else "\n"
            with exclude_file.open("a", encoding="utf-8") as f:
                f.write(f"{sep}# Bridger harness state\n{pattern}\n")
    except OSError:
        pass


def init_bridger_dir(project_dir: Path, project_name: str = "") -> Path:
    """Create .bridger/ state directory and seed state.json, progress.jsonl, decisions.md."""
    project_dir = project_dir.resolve()
    bridger_dir = project_dir / ".bridger"
    (bridger_dir / "logs").mkdir(parents=True, exist_ok=True)
    (bridger_dir / "worktrees").mkdir(parents=True, exist_ok=True)
    ensure_git_exclude(project_dir, ".bridger/")

    resolved_name = project_name.strip() or project_dir.name
    state_file = bridger_dir / "state.json"
    if not state_file.exists():
        state_payload = {
            "version": 1,
            "project": resolved_name,
            "updated_at": utc_now_iso(),
            "tasks": [],
        }
        state_file.write_text(json.dumps(state_payload, indent=2) + "\n", encoding="utf-8")

    progress_file = bridger_dir / "progress.jsonl"
    if not progress_file.exists():
        progress_file.write_text("", encoding="utf-8")

    decisions_file = bridger_dir / "decisions.md"
    if not decisions_file.exists():
        decisions_file.write_text(
            f"# Architectural Decisions — {resolved_name}\n\n"
            "Append concise, dated decisions below so fresh cloud and local sessions stay aligned.\n",
            encoding="utf-8",
        )

    return bridger_dir


def _extract_python_symbols(text: str) -> list[str]:
    symbols: list[str] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return symbols

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [
                n.name
                for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("__")
            ]
            suffix = f" ({', '.join(methods[:6])})" if methods else ""
            symbols.append(f"class {node.name}{suffix}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [a.arg for a in node.args.args[:4]]
            arg_str = ", ".join(args) + (", ..." if len(node.args.args) > 4 else "")
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            symbols.append(f"{prefix} {node.name}({arg_str})")
    return symbols


def _extract_regex_symbols(text: str, ext: str) -> list[str]:
    if ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
        group = "js"
    elif ext in (".kt", ".kts", ".java"):
        group = "kt"
    elif ext == ".dart":
        group = "dart"
    elif ext in (".sh", ".bash"):
        group = "sh"
    elif ext == ".go":
        group = "go"
    elif ext == ".rs":
        group = "rs"
    else:
        return []

    patterns = REGEX_EXTRACTORS[group]
    found: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        if len(found) >= 18:
            break
        for pat in patterns:
            m = pat.match(line)
            if m:
                sym = " ".join(m.group(1).split())[:72]
                if sym and sym not in seen:
                    seen.add(sym)
                    found.append(sym)
                break
    return found


def detect_commands(project_dir: Path) -> list[str]:
    cmds: list[str] = []
    if (project_dir / "pytest.ini").exists() or (project_dir / "pyproject.toml").exists() or list(project_dir.glob("test_*.py")):
        cmds.append("pytest -q")
    if (project_dir / "package.json").exists():
        cmds.append("npm test")
    if (project_dir / "gradlew").exists():
        cmds.append("./gradlew assembleDebug --console=plain")
    if (project_dir / "pubspec.yaml").exists():
        cmds.append("flutter test")
    if (project_dir / "Cargo.toml").exists():
        cmds.append("cargo test")
    if (project_dir / "go.mod").exists():
        cmds.append("go test ./...")
    if any(project_dir.rglob("*.sh")):
        cmds.append("bash -n <script.sh>")
    if any(project_dir.rglob("*.py")):
        cmds.append("python3 -m py_compile <file.py>")
    return cmds[:6]


def scan_workspace_files(project_dir: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirs, filenames in os.walk(project_dir):
        dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".git"))
        for fname in sorted(filenames):
            p = Path(root) / fname
            files.append(p)
            if len(files) >= 400:
                return files
    return files


def generate_repo_map(
    project_dir: Path,
    project_name: str = "",
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    project_dir = project_dir.resolve()
    resolved_name = project_name.strip() or project_dir.name
    files = scan_workspace_files(project_dir)

    git_section: list[str] = []
    if is_git_repo(project_dir):
        _, branch = run_cmd(["git", "branch", "--show-current"], project_dir)
        _, status = run_cmd(["git", "status", "--short"], project_dir)
        _, log_out = run_cmd(["git", "log", "-n", "5", "--oneline"], project_dir)
        git_section.append(f"- **Branch:** `{branch or 'detached'}`")
        if status:
            st_lines = status.splitlines()[:20]
            git_section.append("- **Dirty files:**\n" + "\n".join(f"  - `{ln}`" for ln in st_lines))
        else:
            git_section.append("- **Working tree:** clean")
        if log_out:
            git_section.append("- **Recent commits:**\n" + "\n".join(f"  - `{ln}`" for ln in log_out.splitlines()[:5]))
    else:
        git_section.append("- **Git:** not a git repository")

    # Extract symbols and compute lightweight reference centrality
    file_symbols: dict[str, list[str]] = {}
    corpus_tokens: Counter[str] = Counter()
    rel_paths: list[str] = []

    for p in files:
        rel = p.relative_to(project_dir).as_posix()
        rel_paths.append(rel)
        ext = p.suffix.lower()
        if ext not in CODE_EXTENSIONS:
            continue
        try:
            if p.stat().st_size > MAX_FILE_BYTES:
                continue
            raw = p.read_bytes()
            if b"\x00" in raw[:2048]:
                continue
            text = raw.decode("utf-8", errors="replace")
        except OSError:
            continue

        syms = _extract_python_symbols(text) if ext == ".py" else _extract_regex_symbols(text, ext)
        if syms:
            file_symbols[rel] = syms
        # Count identifier mentions for ranking
        for tok in set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", text)):
            corpus_tokens[tok] += 1

    def score_file(rel: str) -> tuple[int, str]:
        score = 0
        lower = rel.lower()
        base = Path(lower).name
        if base in PRIORITY_FILENAMES:
            score += 25
        for kw in ("main", "index", "app", "server", "watcher", "harness", "cli", "core"):
            if kw in base:
                score += 12
        syms = file_symbols.get(rel, [])
        score += min(len(syms) * 2, 20)
        for s in syms[:8]:
            ident = re.sub(r"^(?:async\s+def|def|class)\s+", "", s).split("(")[0].strip()
            score += min(corpus_tokens.get(ident, 0), 10)
        return (-score, rel)

    ranked_code_files = sorted(file_symbols.keys(), key=score_file)
    cmds = detect_commands(project_dir)

    lines: list[str] = [
        f"# Repo Map: {resolved_name}",
        f"- **Generated (UTC):** {utc_now_iso()}",
        f"- **Root:** `{project_dir}`",
        f"- **Files scanned:** {len(rel_paths)}",
        *git_section,
    ]
    if cmds:
        lines.append("- **Detected commands:** " + ", ".join(f"`{c}`" for c in cmds))

    # Active state.json summary if present
    state_file = project_dir / ".bridger" / "state.json"
    if state_file.is_file():
        try:
            st_obj = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
            tasks = st_obj.get("tasks") if isinstance(st_obj, dict) else None
            if isinstance(tasks, list) and tasks:
                lines.append("\n## Active Harness Tasks (`state.json`)")
                for t in tasks[:12]:
                    if isinstance(t, dict):
                        lines.append(
                            f"- `[{t.get('status', 'pending')}]` **{t.get('id', '?')}**: {t.get('desc', '')}"
                        )
        except (OSError, ValueError):
            pass

    lines.append("\n## File Tree (Top Paths)")
    tree_cap = 60
    for rel in rel_paths[:tree_cap]:
        lines.append(f"- `{rel}`")
    if len(rel_paths) > tree_cap:
        lines.append(f"- *(+{len(rel_paths) - tree_cap} more files)*")

    lines.append("\n## Ranked Symbols")
    current = "\n".join(lines) + "\n"
    budget_left = max(0, max_chars - len(current) - 80)

    sym_blocks: list[str] = []
    for rel in ranked_code_files:
        syms = file_symbols[rel][:12]
        block = f"### `{rel}`\n" + "\n".join(f"- `{s}`" for s in syms) + "\n"
        if len(block) > budget_left:
            if budget_left > 120:
                sym_blocks.append("*(truncated to token budget)*\n")
            break
        sym_blocks.append(block)
        budget_left -= len(block)

    result = current + "\n".join(sym_blocks)
    if len(result) > max_chars:
        result = result[: max_chars - 32].rstrip() + "\n\n*(truncated to budget)*\n"
    return result


def sync_context_to_drive(
    project_dir: Path,
    project_name: str,
    remote_name: str = "gdrive",
    bridge_root: str = "AntiGem_Bridge",
) -> bool:
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        return False
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (project_name or project_dir.name).strip()).strip("_") or "default"
    bridger_dir = project_dir / ".bridger"
    ok = True
    clean_root = (bridge_root or "").strip().strip("/")
    prefix = f"{remote_name}:{clean_root}/" if clean_root else f"{remote_name}:"
    for fname in ("repo_map.md", "state.json"):
        local_f = bridger_dir / fname
        if local_f.is_file():
            dest = f"{prefix}context/{slug}/{fname}"
            rc, _ = run_cmd([rclone_bin, "copyto", str(local_f), dest, "--quiet"], project_dir, timeout=25)
            if rc != 0:
                ok = False
    return ok


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate a token-budgeted Repo Map and initialize .bridger/ state.")
    parser.add_argument("--workdir", default=".", help="Project root directory")
    parser.add_argument("--project", default="", help="Project display name")
    parser.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="Hard character ceiling (~1500 tokens)")
    parser.add_argument("--sync-drive", action="store_true", help="Upload repo_map.md and state.json to Drive context/")
    parser.add_argument("--remote", default=os.environ.get("RCLONE_REMOTE", "gdrive"))
    parser.add_argument("--drive-dir", default=os.environ.get("DRIVE_BRIDGE_DIR", "AntiGem_Bridge"))
    parser.add_argument("--print", dest="print_stdout", action="store_true", help="Print generated map to stdout")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    workdir = Path(args.workdir).expanduser().resolve()
    if not workdir.is_dir():
        print(f"[bridger_repo_map] ERROR: workdir does not exist: {workdir}", file=sys.stderr)
        return 1

    bridger_dir = init_bridger_dir(workdir, args.project)
    repo_map = generate_repo_map(workdir, project_name=args.project, max_chars=max(500, args.max_chars))
    out_file = bridger_dir / "repo_map.md"
    out_file.write_text(repo_map, encoding="utf-8")

    if args.sync_drive:
        sync_context_to_drive(workdir, args.project or workdir.name, args.remote, args.drive_dir)

    if args.print_stdout:
        print(repo_map, end="")
    else:
        print(f"[bridger_repo_map] Wrote {out_file} ({len(repo_map)} chars)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
