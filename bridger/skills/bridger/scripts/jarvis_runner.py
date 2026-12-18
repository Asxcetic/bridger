#!/usr/bin/env python3
"""Run a prompt via AntiGem's jarvis_mcp HTTP server so it appears in the Chat UI.

Exit codes:
  0  Task completed successfully; final assistant response printed to stdout.
  2  Task was started in the UI, but finished with state failed/stopped or timed out.
  1  Bridge unreachable, auth/config failed, or task could not be started.
"""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

DEFAULT_CONFIG_PATH = os.path.expanduser("~/.gemini/config/mcp_config.json")
DEFAULT_SERVER_URL = "http://127.0.0.1:8767/jarvis"
DEFAULT_PROJECT = "Gemini Bridge"
DEFAULT_PROJECTS_ROOT = os.path.expanduser("~/projects")
DEFAULT_ANTIGEM_PROJECTS_JSON = os.path.expanduser("~/.antigem/projects.json")
BRIDGE_PROJECT_PREFIX = "Gemini Bridge - "
BRIDGE_SUBDIR_PREFIX = "gemini bridge - "
GIT_EXCLUDE_PATTERN = "gemini bridge - */"
STOP_POLLING_BACKOFF_SECONDS = 12.0

EXIT_OK = 0
EXIT_UNAVAILABLE = 1
EXIT_TASK_FAILED = 2

DEFAULT_BRAIN_ROOT = os.path.expanduser("~/.gemini/antigravity-cli/brain")
BG_TASK_MAX_WAIT_SECONDS = float(os.environ.get("JARVIS_BG_TASK_MAX_WAIT", "600"))
BG_TASK_ACTIVE_WINDOW_SECONDS = 15.0
INTERIM_BG_RE = re.compile(
    r"(?:Moved to the background\s*\(task-\d+\)|let you know once it finishes|running in the background|I'll notify you when)",
    re.IGNORECASE,
)
MODE_TITLE_TAGS = {
    "agent": "[Bridger:Agent]",
    "harness": "[Bridger:Harness]",
    "subagent": "[Bridger:Subagent]",
    "swarm": "[Bridger:Swarm]",
}


def is_stop_polling_error(exc: Exception) -> bool:
    """Return True if an MCP error is an anti-polling throttle message."""
    return "stop polling" in str(exc).lower()


class McpUnavailableError(Exception):
    """Raised when the Jarvis MCP server cannot be reached or fails protocol setup."""


class McpToolError(Exception):
    """Raised when a Jarvis MCP tool call returns an error."""


class ProjectWorkspaceError(Exception):
    """Raised when a project-scoped bridge workspace cannot be resolved or prepared."""


def _get_projects_root(projects_root: str | None = None) -> str:
    return os.path.expanduser(projects_root or os.environ.get("ANTIGEM_PROJECTS_ROOT") or DEFAULT_PROJECTS_ROOT)


def _get_projects_json_path(projects_json_path: str | None = None) -> str:
    return os.path.expanduser(
        projects_json_path or os.environ.get("ANTIGEM_PROJECTS_JSON") or DEFAULT_ANTIGEM_PROJECTS_JSON
    )


def _validate_project_name(project_name: str) -> str:
    clean = project_name.strip()
    if not clean or clean in (".", "..") or "/" in clean or "\\" in clean or "\x00" in clean:
        raise ProjectWorkspaceError(f"Invalid project name: {project_name!r}")
    return clean


def _load_projects_json(projects_json_path: str) -> list[dict]:
    if not os.path.exists(projects_json_path):
        return []
    try:
        with open(projects_json_path, "r", encoding="utf-8") as f:
            raw = f.read().strip()
    except OSError as exc:
        raise ProjectWorkspaceError(f"Cannot read {projects_json_path}: {exc}") from exc
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProjectWorkspaceError(f"Invalid JSON in {projects_json_path}: {exc}") from exc
    if not isinstance(data, list):
        raise ProjectWorkspaceError(f"Expected JSON array in {projects_json_path}")
    return [entry for entry in data if isinstance(entry, dict)]


def _save_projects_json_atomic(projects_json_path: str, entries: list[dict]) -> None:
    parent_dir = os.path.dirname(projects_json_path) or "."
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent_dir,
            prefix=".projects.json.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = tmp_file.name
            json.dump(entries, tmp_file, indent=2)
            tmp_file.write("\n")
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, projects_json_path)
    except OSError as exc:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise ProjectWorkspaceError(f"Cannot write {projects_json_path}: {exc}") from exc


def resolve_project_dir(
    project_name: str,
    projects_root: str | None = None,
    projects_json_path: str | None = None,
) -> tuple[str, str]:
    """Resolve `<project_name>` to `(canonical_name, project_dir)`."""
    clean_name = _validate_project_name(project_name)
    root_dir = _get_projects_root(projects_root)
    json_path = _get_projects_json_path(projects_json_path)

    exact_candidate = os.path.join(root_dir, clean_name)
    if os.path.isdir(exact_candidate):
        return clean_name, os.path.abspath(exact_candidate)

    entries = _load_projects_json(json_path)
    needle = clean_name.casefold()
    bridge_prefix_cf = BRIDGE_PROJECT_PREFIX.casefold()
    for entry in entries:
        name = str(entry.get("name") or "").strip()
        path = str(entry.get("path") or "").strip()
        if not name or not path:
            continue
        if name.casefold().startswith(bridge_prefix_cf):
            continue
        if name.casefold() == needle:
            expanded_path = os.path.abspath(os.path.expanduser(path))
            if os.path.isdir(expanded_path):
                return name, expanded_path

    if os.path.isdir(root_dir):
        try:
            for item in sorted(os.listdir(root_dir)):
                item_path = os.path.join(root_dir, item)
                if item.casefold() == needle and os.path.isdir(item_path):
                    return item, os.path.abspath(item_path)
        except OSError:
            pass

    raise ProjectWorkspaceError(
        f"Project {clean_name!r} not found under {root_dir} or in {json_path}"
    )


def ensure_git_exclude(project_dir: str, pattern: str = GIT_EXCLUDE_PATTERN) -> bool:
    """If `project_dir` is a git repo, ensure `pattern` is in `.git/info/exclude`."""
    dot_git = os.path.join(project_dir, ".git")
    if not os.path.exists(dot_git):
        return False

    git_dir: str | None = None
    if os.path.isdir(dot_git):
        git_dir = dot_git
    elif os.path.isfile(dot_git):
        try:
            with open(dot_git, "r", encoding="utf-8", errors="replace") as f:
                first_line = f.readline().strip()
        except OSError:
            return False
        if first_line.lower().startswith("gitdir:"):
            raw_gitdir = first_line.split(":", 1)[1].strip()
            candidate = raw_gitdir if os.path.isabs(raw_gitdir) else os.path.join(project_dir, raw_gitdir)
            if os.path.isdir(candidate):
                git_dir = os.path.abspath(candidate)

    if not git_dir:
        return False

    exclude_path = os.path.join(git_dir, "info", "exclude")
    os.makedirs(os.path.dirname(exclude_path), exist_ok=True)
    existing_text = ""
    if os.path.exists(exclude_path):
        try:
            with open(exclude_path, "r", encoding="utf-8", errors="replace") as f:
                existing_text = f.read()
        except OSError as exc:
            raise ProjectWorkspaceError(f"Cannot read {exclude_path}: {exc}") from exc
        if any(line.strip() == pattern for line in existing_text.splitlines()):
            return True

    prefix = "\n" if existing_text and not existing_text.endswith("\n") else ""
    try:
        with open(exclude_path, "a", encoding="utf-8") as f:
            f.write(f"{prefix}{pattern}\n")
    except OSError as exc:
        raise ProjectWorkspaceError(f"Cannot update {exclude_path}: {exc}") from exc
    return True


def ensure_project_bridge_workspace(
    project_name: str,
    projects_root: str | None = None,
    projects_json_path: str | None = None,
) -> tuple[str, str]:
    """Create and register the dedicated bridge workspace for `<project_name>`."""
    json_path = _get_projects_json_path(projects_json_path)
    lock_dir = os.path.dirname(json_path) or "."
    os.makedirs(lock_dir, exist_ok=True)
    lock_path = f"{json_path}.lock"

    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            resolved_name, project_dir = resolve_project_dir(
                project_name, projects_root=projects_root, projects_json_path=json_path
            )
            bridge_dir = os.path.join(project_dir, f"{BRIDGE_SUBDIR_PREFIX}{resolved_name}")
            try:
                os.makedirs(bridge_dir, exist_ok=True)
            except OSError as exc:
                raise ProjectWorkspaceError(f"Cannot create bridge directory {bridge_dir}: {exc}") from exc

            ensure_git_exclude(project_dir)

            bridge_name = f"{BRIDGE_PROJECT_PREFIX}{resolved_name}"
            entries = _load_projects_json(json_path)
            bridge_name_cf = bridge_name.casefold()
            norm_bridge_dir = os.path.normpath(bridge_dir)

            matched = False
            dirty = False
            for entry in entries:
                entry_name = str(entry.get("name") or "").strip()
                entry_path = str(entry.get("path") or "").strip()
                norm_entry_path = os.path.normpath(os.path.expanduser(entry_path)) if entry_path else ""
                if entry_name.casefold() == bridge_name_cf or norm_entry_path == norm_bridge_dir:
                    matched = True
                    if entry.get("name") != bridge_name or entry.get("path") != bridge_dir:
                        entry["name"] = bridge_name
                        entry["path"] = bridge_dir
                        dirty = True
                    break

            if not matched:
                entries.append({"name": bridge_name, "path": bridge_dir})
                dirty = True

            if dirty:
                _save_projects_json_atomic(json_path, entries)

            return bridge_name, bridge_dir
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


class JarvisMcpClient:
    """Minimal JSON-RPC over HTTP client for AntiGem's jarvis_mcp endpoint."""

    def __init__(self, server_url: str, headers: dict, timeout: float = 15.0) -> None:
        self.server_url = server_url
        self.base_headers = dict(headers)
        self.timeout = timeout
        self.session_id: str | None = None
        self._next_id = 1

    def _parse_body(self, raw: str) -> dict | None:
        raw = raw.strip()
        if not raw:
            return None
        if raw.startswith("data:") or "\ndata:" in raw:
            last_obj = None
            for line in raw.splitlines():
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload and payload != "[DONE]":
                        last_obj = json.loads(payload)
            return last_obj
        return json.loads(raw)

    def _post(self, method: str, params: dict | None = None, notify: bool = False) -> tuple[dict, dict | None]:
        headers = dict(self.base_headers)
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json, text/event-stream"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id

        body: dict = {"jsonrpc": "2.0", "method": method}
        if not notify:
            body["id"] = self._next_id
            self._next_id += 1
        if params is not None:
            body["params"] = params

        req = urllib.request.Request(
            self.server_url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                raw = resp.read().decode("utf-8", errors="replace")
                return resp_headers, self._parse_body(raw)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
            raise McpUnavailableError(f"HTTP {exc.code} from {self.server_url}: {detail[:300]}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise McpUnavailableError(f"Cannot reach {self.server_url}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise McpUnavailableError(f"Invalid JSON from {self.server_url}: {exc}") from exc

    def initialize(self) -> None:
        self.session_id = None
        resp_headers, data = self._post(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "antigem-bridge-jarvis-runner", "version": "1.0"},
            },
        )
        if not data or "error" in data:
            raise McpUnavailableError(f"MCP initialize failed: {data}")
        self.session_id = resp_headers.get("mcp-session-id")
        try:
            self._post("notifications/initialized", {}, notify=True)
        except McpUnavailableError:
            pass

    def call_tool(self, name: str, arguments: dict) -> str:
        if not self.session_id:
            self.initialize()
        _, data = self._post("tools/call", {"name": name, "arguments": arguments})
        if not data:
            raise McpToolError(f"Empty response from tool {name}")
        if "error" in data:
            raise McpToolError(f"JSON-RPC error in {name}: {data['error']}")
        result = data.get("result", {})
        texts = [
            item.get("text", "")
            for item in result.get("content", [])
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        joined = "\n".join(texts).strip()
        if result.get("isError"):
            raise McpToolError(f"Tool {name} returned error: {joined}")
        return joined


def load_jarvis_config(config_path: str) -> tuple[str, dict]:
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except OSError as exc:
        raise McpUnavailableError(f"Cannot read MCP config {config_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise McpUnavailableError(f"Invalid JSON in {config_path}: {exc}") from exc

    jarvis_cfg = cfg.get("mcpServers", {}).get("jarvis_mcp")
    if not isinstance(jarvis_cfg, dict):
        raise McpUnavailableError(f"jarvis_mcp entry missing in {config_path}")

    server_url = jarvis_cfg.get("serverUrl") or DEFAULT_SERVER_URL
    headers = jarvis_cfg.get("headers") or {}
    if not isinstance(headers, dict):
        headers = {}
    return server_url, headers


def derive_title(raw_title: str | None, mode: str = "agent") -> str:
    tag = MODE_TITLE_TAGS.get((mode or "agent").strip().lower(), "[Bridger:Agent]")
    if not raw_title:
        return f"{tag} Bridge Task"
    cleaned = os.path.splitext(os.path.basename(raw_title))[0]
    cleaned = cleaned.replace("_", " ").replace("-", " ").strip()
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return f"{tag} Bridge Task"
    low = cleaned.lower()
    if low.startswith("[bridger") or low.startswith("[gemini]"):
        return cleaned[:64]
    return f"{tag} {cleaned}"[:64]


def wrap_headless_prompt(
    prompt_text: str,
    cwd: str | None = None,
    elevate: str = "none",
    headless_guard: bool = True,
) -> str:
    """Prepend compact runtime directives to prevent AskUserQuestion stalls and clarify elevation."""
    directives: list[str] = []
    if cwd and cwd.strip():
        directives.append(f"- Target CWD: `{cwd.strip()}` (use this exact directory; do not ask where to clone or run).")
    if headless_guard:
        directives.append(
            "- Non-interactive Bridger run: do NOT call AskUserQuestion. Proceed autonomously with the specified paths/constraints, or fail fast with a clear blocker."
        )
    elev = (elevate or "none").strip().lower()
    if elev in ("adb", "shizuku", "root"):
        tool_hint = {"adb": "adb shell", "shizuku": "rish -c", "root": "su -c"}[elev]
        directives.append(
            f"- Explicit user authorization granted for elevated access: `{elev}` (`{tool_hint}`)."
        )
    if not directives:
        return prompt_text
    if "[Bridger Runtime Directives]" in prompt_text:
        return prompt_text
    header = "[Bridger Runtime Directives]\n" + "\n".join(directives) + "\n\n"
    return header + prompt_text


def _get_brain_tasks_dir(task_id: str) -> str:
    brain_root = os.path.expanduser(os.environ.get("ANTIGEM_BRAIN_ROOT") or DEFAULT_BRAIN_ROOT)
    return os.path.join(brain_root, task_id, ".system_generated", "tasks")


def has_active_background_task(task_id: str, assistant_text: str = "") -> bool:
    """Return True if AntiGem has a background task still running for task_id."""
    tasks_dir = _get_brain_tasks_dir(task_id)
    now = time.time()
    saw_recent_log = False
    if os.path.isdir(tasks_dir):
        try:
            for fname in os.listdir(tasks_dir):
                if not fname.endswith(".log"):
                    continue
                fpath = os.path.join(tasks_dir, fname)
                if not os.path.isfile(fpath):
                    continue
                try:
                    st = os.stat(fpath)
                except OSError:
                    continue
                if (now - st.st_mtime) <= BG_TASK_ACTIVE_WINDOW_SECONDS:
                    saw_recent_log = True
                    # Check if log already shows terminal exit
                    try:
                        with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                            f.seek(max(0, st.st_size - 2048))
                            tail = f.read()
                        if "Command exited with code" not in tail:
                            return True
                    except OSError:
                        return True
        except OSError:
            pass
    if assistant_text and INTERIM_BG_RE.search(assistant_text):
        # If the assistant only sent an interim background notice and no completion text followed
        if saw_recent_log or len(assistant_text.strip()) < 400:
            return True
    return False


def send_stall_alert(task_id: str, state: str, detail: str, chat_slug: str = "") -> None:
    """Best-effort [AntiGem-Alert] email when a headless UI task stalls on approval/AskUserQuestion."""
    if os.environ.get("JARVIS_ALERT_ON_STALL", "1").strip().lower() in ("0", "false", "no", "off"):
        return
    local_dir = os.path.expanduser(os.environ.get("LOCAL_BRIDGE_DIR") or "~/.antigem_bridge")
    gmail_push = os.environ.get("GMAIL_PUSH") or os.path.join(local_dir, "gmail_push.py")
    env_file = os.environ.get("BRIDGE_ENV_FILE") or os.path.join(local_dir, ".env")
    if not os.path.isfile(gmail_push):
        return
    tmp_dir = os.environ.get("TMPDIR") or tempfile.gettempdir()
    if not os.path.isdir(tmp_dir):
        tmp_dir = tempfile.gettempdir()
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=tmp_dir, prefix="bridger_stall_", suffix=".txt", delete=False, encoding="utf-8") as tf:
            tmp_path = tf.name
            tf.write(f"Task {task_id} stalled in AntiGem UI ({state}).\n\n{detail[:1500]}\n")
        cmd = [
            sys.executable,
            gmail_push,
            "--tag",
            "AntiGem-Alert",
            "--subject-suffix",
            f"UI stall ({state}) {task_id[:12]}",
            "--body-file",
            tmp_path,
            "--env-file",
            env_file,
        ]
        if chat_slug:
            cmd.extend(["--chat", chat_slug])
        subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
    except Exception:
        pass
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def try_json(text: str) -> dict | None:
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except (ValueError, TypeError):
        return None


def fetch_final_response(client: JarvisMcpClient, task_id: str, fallback_text: str = "") -> str:
    try:
        raw = client.call_tool(
            "jarvis_read_chat",
            {"id": task_id, "role": "assistant", "limit": 1, "max_chars": 30000},
        )
        obj = try_json(raw)
        if obj and obj.get("messages"):
            msg = obj["messages"][0].get("text", "")
            if msg:
                return msg
    except (McpUnavailableError, McpToolError):
        pass

    try:
        raw = client.call_tool("jarvis_get_chat", {"id": task_id})
        obj = try_json(raw)
        if obj:
            for msg in reversed(obj.get("last_messages", [])):
                if msg.get("role") == "assistant" and msg.get("text"):
                    return msg["text"]
    except (McpUnavailableError, McpToolError):
        pass

    return fallback_text


def find_task_in_state(client: JarvisMcpClient, task_id: str) -> tuple[dict | None, dict | None]:
    raw = client.call_tool("jarvis_get_state", {})
    obj = try_json(raw)
    if not obj:
        return None, None
    for task in obj.get("tasks", []):
        if task.get("id") == task_id:
            return task, obj
    return None, obj


def get_task_terminal_info(client: JarvisMcpClient, task_id: str) -> dict | None:
    try:
        raw = client.call_tool(
            "jarvis_task_get",
            {"id": task_id, "messages": 2, "max_chars": 30000},
        )
        return try_json(raw)
    except (McpUnavailableError, McpToolError):
        return None


def sleep_until(seconds: float, deadline: float | None) -> None:
    if deadline is None:
        time.sleep(seconds)
        return
    remaining = deadline - time.monotonic()
    if remaining > 0:
        time.sleep(min(seconds, remaining))


def _slug_name(name: str) -> str:
    """Normalize a project name for loose matching (e.g. 'Gemini Bridge' -> 'gemini bridge')."""
    chars = [ch.lower() if ch.isalnum() else " " for ch in name]
    return " ".join("".join(chars).split())


def list_ide_projects(client: JarvisMcpClient) -> list[dict]:
    """Fetch recognized IDE projects via jarvis_ide_list_projects."""
    projects: list[dict] = []
    offset = 0
    while True:
        raw = client.call_tool("jarvis_ide_list_projects", {"limit": 50, "offset": offset})
        obj = try_json(raw)
        if not obj:
            break
        batch = obj.get("projects")
        if not isinstance(batch, list) or not batch:
            break
        projects.extend(entry for entry in batch if isinstance(entry, dict))
        if not obj.get("has_more"):
            break
        offset += len(batch)
    return projects


def _find_matching_ide_project(
    ide_projects: list[dict],
    candidate_name: str | None = None,
    candidate_path: str | None = None,
    allow_slug: bool = False,
) -> str | None:
    """Return the exact IDE project name matching candidate_name or candidate_path."""
    if candidate_name:
        cf = candidate_name.strip().casefold()
        for entry in ide_projects:
            name = str(entry.get("name") or "").strip()
            if name and name.casefold() == cf:
                return name

    if candidate_path:
        norm_target = os.path.normpath(os.path.abspath(os.path.expanduser(candidate_path)))
        for entry in ide_projects:
            name = str(entry.get("name") or "").strip()
            path = str(entry.get("path") or "").strip()
            if name and path:
                norm_entry = os.path.normpath(os.path.abspath(os.path.expanduser(path)))
                if norm_entry == norm_target:
                    return name

    if allow_slug and candidate_name:
        target_slug = _slug_name(candidate_name)
        if target_slug:
            for entry in ide_projects:
                name = str(entry.get("name") or "").strip()
                if name and _slug_name(name) == target_slug:
                    return name
    return None


def resolve_jarvis_project(
    client: JarvisMcpClient,
    requested_project: str,
    parent_project: str | None = None,
    parent_dir: str | None = None,
    bridge_dir: str | None = None,
    projects_json_path: str | None = None,
) -> str:
    """Resolve requested_project against jarvis_ide_list_projects with safe fallbacks."""
    try:
        ide_projects = list_ide_projects(client)
    except (McpUnavailableError, McpToolError) as exc:
        print(f"[jarvis_runner] Warning: jarvis_ide_list_projects failed: {exc}", file=sys.stderr)
        return requested_project

    if not ide_projects:
        return requested_project

    # 1. Exact/case-insensitive match for requested_project or its bridge_dir.
    matched = _find_matching_ide_project(ide_projects, requested_project, bridge_dir, allow_slug=False)
    if matched:
        return matched

    # 2. Parent project fallback (e.g. 'Gemini Bridge - <name>' -> '<name>').
    if parent_project or parent_dir:
        matched = _find_matching_ide_project(ide_projects, parent_project, parent_dir, allow_slug=True)
        if matched:
            return matched

    # 3. Loose slug / projects.json path match for requested_project (e.g. 'Gemini Bridge' -> 'gemini-bridge').
    json_path = _get_projects_json_path(projects_json_path)
    mapped_path: str | None = None
    try:
        for entry in _load_projects_json(json_path):
            if str(entry.get("name") or "").strip().casefold() == requested_project.strip().casefold():
                mapped_path = str(entry.get("path") or "").strip() or None
                break
    except ProjectWorkspaceError:
        mapped_path = None

    matched = _find_matching_ide_project(ide_projects, requested_project, mapped_path, allow_slug=True)
    if matched:
        return matched

    # 4. Fallback to 'projects'.
    matched = _find_matching_ide_project(ide_projects, "projects", allow_slug=False)
    if matched:
        return matched

    # 5. Final fallback to active project or first listed project.
    for entry in ide_projects:
        if entry.get("active") and entry.get("name"):
            return str(entry["name"])
    for entry in ide_projects:
        if entry.get("name"):
            return str(entry["name"])
    return requested_project



PROJECT_CHATS_REGISTRY = os.path.expanduser("~/.antigem_bridge/project_chats.json")


def _load_project_chats_registry(path: str = PROJECT_CHATS_REGISTRY) -> dict:
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                obj = json.load(f)
            if isinstance(obj, dict):
                return obj
    except Exception:
        pass
    return {}


def _save_project_chats_registry(data: dict, path: str = PROJECT_CHATS_REGISTRY) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except Exception:
        pass


def _chat_registry_key(agent: str, project: str, chat_slug: str = "") -> str:
    """Build stable reuse key: 1 chat per (agent, chat_slug) when --chat is provided."""
    slug = (chat_slug or "").strip().casefold()
    if slug:
        return f"{agent.lower()}:chat:{slug}"
    return f"{agent.lower()}:{project.strip().casefold()}"


def _find_reusable_project_chat(
    client: JarvisMcpClient,
    agent: str,
    project: str,
    title: str,
    chat_slug: str = "",
) -> tuple[str | None, bool]:
    """Return (idle_chat_id, primary_exists_but_busy) for (agent, chat_slug|project)."""
    slug = (chat_slug or "").strip()
    key = _chat_registry_key(agent, project, slug)
    reg = _load_project_chats_registry()
    candidates: list[str] = []
    entry = reg.get(key)
    if isinstance(entry, dict) and entry.get("chat_id"):
        candidates.append(str(entry["chat_id"]))

    # Also check legacy agent:project key only when its saved title matches
    if slug:
        legacy = reg.get(f"{agent.lower()}:{project.strip().casefold()}")
        if (
            isinstance(legacy, dict)
            and legacy.get("chat_id")
            and str(legacy.get("title") or "").strip().casefold() == title.strip().casefold()
            and str(legacy["chat_id"]) not in candidates
        ):
            candidates.append(str(legacy["chat_id"]))

    try:
        # When chat_slug is set, search across all projects for this agent so project
        # drift between tasks from the same Gemini chat never spawns duplicate chats.
        list_args: dict = {"agent": agent, "limit": 50}
        if not slug:
            list_args["project"] = project
        listed_raw = client.call_tool("jarvis_list_chats", list_args)
        listed_obj = try_json(listed_raw) or {}
        chats = listed_obj.get("chats") if isinstance(listed_obj, dict) else []
        if isinstance(chats, list):
            target_title = title.strip().casefold()
            for c in chats:
                if not isinstance(c, dict):
                    continue
                cid = str(c.get("id") or "").strip()
                ctitle = str(c.get("title") or "").strip().casefold()
                matched = (ctitle == target_title) if slug else ctitle.startswith(target_title)
                if cid and matched and cid not in candidates:
                    candidates.append(cid)
    except Exception:
        pass

    primary_busy = False
    for cid in candidates:
        try:
            gc_raw = client.call_tool("jarvis_get_chat", {"id": cid})
            gc_obj = try_json(gc_raw)
            if not (isinstance(gc_obj, dict) and gc_obj.get("id")):
                continue
            if gc_obj.get("running") is True:
                primary_busy = True
                continue
            return cid, False
        except Exception:
            continue
    return None, primary_busy


def run_via_jarvis(args: argparse.Namespace, prompt_text: str) -> int:
    project = args.project or DEFAULT_PROJECT
    parent_project: str | None = None
    parent_dir: str | None = None
    bridge_dir: str | None = None

    reuse_project_chat = os.environ.get("BRIDGER_REUSE_PROJECT_CHAT", "1").strip().lower() not in ("0", "false", "no", "off")
    if project.casefold().startswith(BRIDGE_PROJECT_PREFIX.casefold()):
        target_project = project[len(BRIDGE_PROJECT_PREFIX):].strip()
        if not target_project:
            raise McpUnavailableError("Project name missing after 'Gemini Bridge - '")
        if reuse_project_chat:
            project = target_project
            parent_project = target_project
        else:
            parent_project = target_project
            try:
                project, bridge_dir = ensure_project_bridge_workspace(target_project)
                parent_dir = os.path.dirname(bridge_dir)
            except ProjectWorkspaceError as exc:
                print(
                    f"[jarvis_runner] Warning: {exc}; falling back via jarvis_ide_list_projects",
                    file=sys.stderr,
                )

    server_url, headers = load_jarvis_config(args.config)
    client = JarvisMcpClient(server_url, headers)
    client.initialize()

    resolved_project = resolve_jarvis_project(
        client,
        project,
        parent_project=parent_project,
        parent_dir=parent_dir,
        bridge_dir=bridge_dir,
    )
    if resolved_project != project:
        print(
            f"[jarvis_runner] Project {project!r} not recognized by IDE; falling back to {resolved_project!r}",
            file=sys.stderr,
        )
    project = resolved_project

    effective_prompt = wrap_headless_prompt(
        prompt_text,
        cwd=getattr(args, "cwd", None),
        elevate=getattr(args, "elevate", "none"),
        headless_guard=not getattr(args, "no_headless_guard", False),
    )
    task_mode = getattr(args, "mode", "agent") or "agent"
    chat_slug = (getattr(args, "chat", "") or "").strip()
    gemini_chat_title = ""
    if chat_slug:
        chats_dir = Path(os.environ.get("BRIDGER_CHATS_DIR") or (Path.home() / ".antigem_bridge" / "chats"))
        meta_path = chats_dir / f"{chat_slug}.json"
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(meta, dict):
                    for k in ("title", "chat_title", "name"):
                        v = str(meta.get(k) or "").strip()
                        if v:
                            gemini_chat_title = v
                            break
            except Exception:
                pass
        if not gemini_chat_title:
            words = [w for w in re.split(r"[-_\s]+", chat_slug) if w]
            gemini_chat_title = " ".join(w.capitalize() if w.islower() else w for w in words)
    if gemini_chat_title:
        chat_title = gemini_chat_title
    else:
        chat_title = f"[Bridge] {project}" if reuse_project_chat else derive_title(args.title, mode=task_mode)
    task_id = None
    is_ephemeral_overflow = False

    if reuse_project_chat:
        existing_cid, primary_busy = _find_reusable_project_chat(
            client, args.agent, project, chat_title, chat_slug=chat_slug
        )
        if primary_busy and not existing_cid:
            is_ephemeral_overflow = True
        if existing_cid:
            try:
                client.call_tool(
                    "jarvis_send_to_chat",
                    {
                        "id": existing_cid,
                        "message": effective_prompt,
                        "reason": "continues_that_chats_work",
                    },
                )
                task_id = existing_cid
                print(
                    f"[jarvis_runner] Reused persistent UI chat {task_id} (agent={args.agent}, project={project!r}, title={chat_title!r})",
                    file=sys.stderr,
                )
            except (McpUnavailableError, McpToolError) as exc:
                print(
                    f"[jarvis_runner] Warning: jarvis_send_to_chat failed for {existing_cid} ({exc}); starting fresh chat",
                    file=sys.stderr,
                )

    if not task_id:
        start_args: dict = {
            "agent": args.agent,
            "goal": effective_prompt,
            "title": chat_title,
            "open": not args.no_open,
            "project": project,
        }
        if args.model:
            start_args["model"] = args.model

        try:
            start_raw = client.call_tool("jarvis_task_start", start_args)
        except McpToolError as exc:
            raise McpUnavailableError(str(exc)) from exc

        start_obj = try_json(start_raw)
        if not start_obj:
            raise McpUnavailableError(f"Unexpected jarvis_task_start response: {start_raw[:300]}")

        task_id = start_obj.get("task_id") or start_obj.get("id") or start_obj.get("chat_id")
        if not task_id:
            raise McpUnavailableError(f"No task_id in jarvis_task_start response: {start_raw[:300]}")

        if reuse_project_chat and not is_ephemeral_overflow:
            reg = _load_project_chats_registry()
            reg[_chat_registry_key(args.agent, project, chat_slug)] = {
                "chat_id": task_id,
                "title": chat_title,
                "project": project,
                "agent": args.agent,
                "chat_slug": chat_slug,
            }
            _save_project_chats_registry(reg)

    print(
        f"[jarvis_runner] Active UI task {task_id} (agent={args.agent}, project={project!r}, title={chat_title!r})",
        file=sys.stderr,
    )

    if not args.no_open:
        try:
            client.call_tool("jarvis_open_chat", {"id": task_id})
        except (McpUnavailableError, McpToolError) as exc:
            print(f"[jarvis_runner] Warning: jarvis_open_chat failed for {task_id}: {exc}", file=sys.stderr)

    started_at = time.monotonic()
    deadline = started_at + args.timeout if args.timeout > 0 else None
    consecutive_errors = 0
    last_state = None
    last_notice_state = None
    saw_running = False
    bg_wait_started_at: float | None = None
    stall_alerted = False
    chat_slug = getattr(args, "chat", "") or ""
    next_sleep = args.poll_interval

    while True:
        if deadline is not None and time.monotonic() >= deadline:
            partial = fetch_final_response(client, task_id)
            if partial:
                print(partial)
            print(f"[jarvis_runner] Timed out waiting for task {task_id}", file=sys.stderr)
            return EXIT_TASK_FAILED

        sleep_until(next_sleep, deadline)
        next_sleep = args.poll_interval

        try:
            # Poll via jarvis_get_state / jarvis_get_chat because jarvis_task_list
            # and jarvis_task_get enforce anti-polling errors on repeated calls.
            try:
                task_info, state_obj = find_task_in_state(client, task_id)
            except (McpUnavailableError, McpToolError) as exc:
                if not is_stop_polling_error(exc):
                    raise
                # Anti-polling guard: never fail; back off 12s and fall back to jarvis_get_chat.
                task_info, state_obj = None, None
                next_sleep = STOP_POLLING_BACKOFF_SECONDS

            gc_obj = None
            if task_info is None:
                gc_raw = client.call_tool("jarvis_get_chat", {"id": task_id})
                gc_obj = try_json(gc_raw)
            consecutive_errors = 0
        except (McpUnavailableError, McpToolError) as exc:
            if is_stop_polling_error(exc):
                consecutive_errors = 0
                next_sleep = STOP_POLLING_BACKOFF_SECONDS
                continue
            consecutive_errors += 1
            print(f"[jarvis_runner] Poll error ({consecutive_errors}/5): {exc}", file=sys.stderr)
            if consecutive_errors >= 5:
                partial = fetch_final_response(client, task_id)
                if partial:
                    print(partial)
                return EXIT_TASK_FAILED
            try:
                client.initialize()
            except McpUnavailableError:
                pass
            continue

        if not task_info:
            running_chat_ids = {
                c.get("id") for c in (state_obj or {}).get("running_chats", []) if isinstance(c, dict)
            }
            if task_id in running_chat_ids or (gc_obj and gc_obj.get("running") is True):
                saw_running = True
                if gc_obj and gc_obj.get("waiting_permissions") and last_notice_state != "waiting for approval":
                    print(
                        f"[jarvis_runner] Task {task_id} waiting for UI permission approval",
                        file=sys.stderr,
                    )
                    last_notice_state = "waiting for approval"
                continue

            if gc_obj and gc_obj.get("running") is False:
                has_assistant_reply = any(
                    m.get("role") == "assistant" and m.get("text")
                    for m in gc_obj.get("last_messages", [])
                )
                startup_settled = (time.monotonic() - started_at) >= max(10.0, args.poll_interval * 2)
                if saw_running or (has_assistant_reply and startup_settled):
                    term_info = get_task_terminal_info(client, task_id)
                    term_state = term_info.get("state") if term_info else None
                    if term_state in ("failed", "stopped"):
                        note = term_info.get("note", "")
                        final_text = fetch_final_response(client, task_id, fallback_text=note)
                        if final_text:
                            print(final_text)
                        print(f"[jarvis_runner] Task {task_id} ended with state={term_state}: {note}", file=sys.stderr)
                        return EXIT_TASK_FAILED
                    fallback = term_info.get("result", "") if term_info else ""
                    final_text = fetch_final_response(client, task_id, fallback_text=fallback)
                    if has_active_background_task(task_id, final_text):
                        if bg_wait_started_at is None:
                            bg_wait_started_at = time.monotonic()
                            print(
                                f"[jarvis_runner] Background task active for {task_id}; waiting for system_notice completion...",
                                file=sys.stderr,
                            )
                        if (time.monotonic() - bg_wait_started_at) < BG_TASK_MAX_WAIT_SECONDS:
                            continue
                        print(
                            f"[jarvis_runner] Background task wait cap ({BG_TASK_MAX_WAIT_SECONDS:.0f}s) reached for {task_id}; capturing latest output.",
                            file=sys.stderr,
                        )
                    print(f"[jarvis_runner] Chat {task_id} finished (via jarvis_get_chat)", file=sys.stderr)
                    print(final_text)
                    _maybe_delete_ui_chat(client, task_id, getattr(args, "keep_ui_chat", False), force_delete=is_ephemeral_overflow)
                    return EXIT_OK
            continue

        state = task_info.get("state")
        if state in ("starting", "running", "waiting for approval", "asking a question", "no progress"):
            saw_running = True

        if state != last_state:
            print(f"[jarvis_runner] Task {task_id} state -> {state}", file=sys.stderr)
            last_state = state

        if state in ("waiting for approval", "asking a question") and last_notice_state != state:
            print(f"[jarvis_runner] Task {task_id} {state} in UI", file=sys.stderr)
            last_notice_state = state
            if not stall_alerted:
                stall_alerted = True
                snippet = fetch_final_response(client, task_id, fallback_text=str(task_info.get("note") or ""))
                send_stall_alert(task_id, state, snippet, chat_slug=chat_slug)
        elif state not in ("waiting for approval", "asking a question"):
            last_notice_state = None

        if state == "done":
            fallback = task_info.get("result", "")
            if not fallback:
                term_info = get_task_terminal_info(client, task_id)
                if term_info:
                    fallback = term_info.get("result", "")
            final_text = fetch_final_response(client, task_id, fallback_text=fallback)
            if has_active_background_task(task_id, final_text):
                if bg_wait_started_at is None:
                    bg_wait_started_at = time.monotonic()
                    print(
                        f"[jarvis_runner] Background task active for {task_id}; waiting for system_notice completion...",
                        file=sys.stderr,
                    )
                if (time.monotonic() - bg_wait_started_at) < BG_TASK_MAX_WAIT_SECONDS:
                    continue
                print(
                    f"[jarvis_runner] Background task wait cap ({BG_TASK_MAX_WAIT_SECONDS:.0f}s) reached for {task_id}; capturing latest output.",
                    file=sys.stderr,
                )
            print(final_text)
            _maybe_delete_ui_chat(client, task_id, getattr(args, "keep_ui_chat", False), force_delete=is_ephemeral_overflow)
            return EXIT_OK

        if state in ("failed", "stopped"):
            note = task_info.get("note", "")
            final_text = fetch_final_response(client, task_id, fallback_text=note)
            if final_text:
                print(final_text)
            print(f"[jarvis_runner] Task {task_id} ended with state={state}: {note}", file=sys.stderr)
            _maybe_delete_ui_chat(client, task_id, getattr(args, "keep_ui_chat", False), force_delete=is_ephemeral_overflow)
            return EXIT_TASK_FAILED


def _is_bridge_chat(chat: dict) -> bool:
    proj = str(chat.get("project") or "").strip().casefold()
    title = str(chat.get("title") or "").strip().casefold()
    return (
        ("gemini bridge" in proj)
        or (proj == "bridger")
        or proj.startswith("bridger-")
        or title.startswith("[bridger")
        or title.startswith("[bridge]")
        or title.startswith("[gemini]")
    )


def _maybe_delete_ui_chat(
    client,
    chat_id: str,
    keep_ui_chat: bool = False,
    force_delete: bool = False,
) -> None:
    """Remove temporary Bridger chat from AntiGem main Chat list after transcript capture."""
    if not force_delete:
        env_keep = os.environ.get("KEEP_JARVIS_UI_CHAT", "1").strip().lower()
        if keep_ui_chat or env_keep in ("1", "true", "yes", "on"):
            return
    try:
        client.call_tool("jarvis_delete_chat", {"id": chat_id, "confirm": True})
    except Exception:
        pass


def cleanup_bridge_chats(config_path: str) -> tuple[int, int]:
    """Delete existing Gemini Bridge chats from AntiGem main Chat UI (never touches user chats)."""
    server_url, headers = load_jarvis_config(config_path)
    client = JarvisMcpClient(server_url, headers)
    client.initialize()
    res = client.call_tool("jarvis_list_chats", {"limit": 100})
    chats = res.get("chats", res) if isinstance(res, dict) else (res if isinstance(res, list) else [])
    matched = [c for c in chats if isinstance(c, dict) and _is_bridge_chat(c) and c.get("id")]
    deleted = 0
    for c in matched:
        try:
            client.call_tool("jarvis_delete_chat", {"id": c["id"], "confirm": True})
            deleted += 1
        except Exception:
            pass
    return len(matched), deleted


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a prompt in AntiGem Chat UI via jarvis_mcp.")
    parser.add_argument("--agent", default="agy", choices=["agy", "claude", "opencode", "codex"])
    parser.add_argument("--title", default=None, help="Short title or task filename")
    parser.add_argument(
        "--project",
        default=os.environ.get("JARVIS_PROJECT") or DEFAULT_PROJECT,
        help=f"Workspace/project name or path (default: {DEFAULT_PROJECT})",
    )
    parser.add_argument("--model", default=None)
    parser.add_argument("--prompt", default=None, help="Prompt text")
    parser.add_argument("--prompt-file", default=None, help="Path to file containing prompt text")
    parser.add_argument("--poll-interval", type=float, default=3.0)
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.environ.get("JARVIS_TIMEOUT", "0")),
        help="Timeout in seconds (0 = wait until completion)",
    )
    parser.add_argument("--mode", default="agent", choices=["agent", "harness", "subagent", "swarm"], help="Bridger run mode tag for sidebar filtering")
    parser.add_argument("--cwd", default=None, help="Explicit target working directory for headless directive")
    parser.add_argument("--elevate", default="none", choices=["none", "adb", "shizuku", "root"], help="Explicit user-authorized elevation mode")
    parser.add_argument("--chat", default="", help="Cloud chat slug for stall alert routing")
    parser.add_argument("--no-headless-guard", action="store_true", help="Disable non-interactive AskUserQuestion guard")
    parser.add_argument("--no-open", action="store_true", help="Do not open the chat on screen")
    parser.add_argument("--keep-ui-chat", action="store_true", help="Keep the chat in AntiGem main Chat UI after completion")
    parser.add_argument("--cleanup-bridge-chats", action="store_true", help="Delete existing Gemini Bridge chats from AntiGem main Chat UI and exit")
    parser.add_argument(
        "--ensure-project",
        default=None,
        help="Ensure dedicated bridge workspace for <project_name>, print name and path on two lines, and exit",
    )
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.cleanup_bridge_chats:
        try:
            matched, deleted = cleanup_bridge_chats(args.config)
            print(f"[jarvis_runner] Cleaned up {deleted}/{matched} Gemini Bridge chats from AntiGem main Chat UI.")
            return EXIT_OK
        except Exception as exc:
            print(f"[jarvis_runner] Cleanup failed: {exc}", file=sys.stderr)
            return EXIT_UNAVAILABLE
    if args.ensure_project is not None:
        try:
            bridge_name, bridge_dir = ensure_project_bridge_workspace(args.ensure_project)
        except ProjectWorkspaceError as exc:
            print(f"[jarvis_runner] {exc}", file=sys.stderr)
            return EXIT_UNAVAILABLE
        print(bridge_name)
        print(bridge_dir)
        return EXIT_OK

    if args.prompt is not None:
        prompt_text = args.prompt
    elif args.prompt_file is not None:
        try:
            with open(args.prompt_file, "r", encoding="utf-8") as f:
                prompt_text = f.read()
        except OSError as exc:
            print(f"[jarvis_runner] Cannot read prompt file: {exc}", file=sys.stderr)
            return EXIT_UNAVAILABLE
    else:
        prompt_text = sys.stdin.read()

    if not prompt_text.strip():
        print("[jarvis_runner] Empty prompt", file=sys.stderr)
        return EXIT_UNAVAILABLE

    try:
        return run_via_jarvis(args, prompt_text)
    except McpUnavailableError as exc:
        print(f"[jarvis_runner] {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE


if __name__ == "__main__":
    sys.exit(main())
