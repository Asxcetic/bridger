#!/usr/bin/env python3
"""Local HTTP API server for the Bridger AntiGem Mini App UI.

Binds strictly to 127.0.0.1 (default port 8788, outside AntiGem's reserved
ports) and bridges the sandboxed Mini App WebView to:
  1. Sending messages TO Gemini (gmail_push.py [To-Gemini] / Drive outbox/)
  2. Viewing harness-use-only work (# MODE: bash / mcp + Gemini Harness Log)
  3. Viewing & interacting with Gemini <-> Agent chats (jarvis_mcp + tasks + logs)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import bridge_log  # noqa: E402
try:
    import bridger_harness  # noqa: E402
except ImportError:
    bridger_harness = None  # type: ignore[assignment]
try:
    import bridger_setup  # noqa: E402
except ImportError:
    bridger_setup = None  # type: ignore[assignment]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("BRIDGER_UI_PORT", "8788"))
DEFAULT_MCP_CONFIG = os.path.expanduser("~/.gemini/config/mcp_config.json")
DEFAULT_PROJECTS_ROOT = os.path.expanduser("~/projects")
NOTE_TITLE = "Gemini Harness Log"
CHAT_SLUG_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
TASK_HEADER_LIMIT = 15

HEADER_PATTERNS = {
    "mode": re.compile(r"^#\s*MODE:\s*(bash|mcp|agent|harness)\s*$", re.IGNORECASE),
    "agent": re.compile(r"^#\s*AGENT:\s*(agy|claude|codex|opencode)\s*$", re.IGNORECASE),
    "reply": re.compile(r"^#\s*REPLY:\s*(drive|email|both)\s*$", re.IGNORECASE),
    "project": re.compile(r"^#\s*PROJECT:\s*(.+)$"),
    "notify": re.compile(r"^#\s*NOTIFY:\s*(none|email)\s*$", re.IGNORECASE),
    "chat": re.compile(r"^#\s*CHAT:\s*([a-zA-Z0-9_-]+)\s*$"),
    "hop": re.compile(r"^#\s*HOP:\s*([0-9]+)\s*/\s*([0-9]+)\s*$"),
    "batch": re.compile(r"^#\s*BATCH:\s*([A-Za-z0-9._-]+)\s+([1-9][0-9]*)\s*$"),
}

HARNESS_NOTE_ENTRY_RE = re.compile(
    r"^── \[([^\]]+)\]\s+(\S+)\s+\|\s+mode=(\S+)\s+\|\s+exit=(\S+)\s*$",
    re.MULTILINE,
)


def _utc_iso(epoch_seconds: float | None = None) -> str:
    dt = datetime.fromtimestamp(epoch_seconds if epoch_seconds is not None else time.time(), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_epoch_ms(ts: str) -> int:
    clean = (ts or "").strip()
    if not clean:
        return 0
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            dt = datetime.strptime(clean, fmt).replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    return 0


def parse_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    try:
        raw_lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return values

    for raw_line in raw_lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def unwrap_code_fence(raw_text: str) -> str:
    stripped = raw_text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) >= 2 and lines[0].lstrip().startswith("```") and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return stripped


def parse_task_text(raw_text: str, default_agent: str = "agy", default_reply: str = "drive") -> tuple[dict, str]:
    meta = {
        "mode": "agent",
        "agent": default_agent,
        "reply": default_reply,
        "notify": "none",
        "project": "",
        "chat": "",
        "hop": "",
        "batch_id": "",
        "batch_total": "",
    }
    in_fence = False
    emitted_content = False
    saw_header = False
    saw_reply = False
    body_lines: list[str] = []

    for line_num, raw_line in enumerate(raw_text.splitlines(), start=1):
        line = raw_line.rstrip("\r")
        if not emitted_content and line_num <= TASK_HEADER_LIMIT and not in_fence:
            if re.match(r"^\s*```", line):
                in_fence = True
            else:
                matched = False
                for key, pattern in HEADER_PATTERNS.items():
                    m = pattern.match(line)
                    if not m:
                        continue
                    if key == "mode":
                        meta["mode"] = m.group(1).lower()
                    elif key == "agent":
                        meta["agent"] = m.group(1).lower()
                    elif key == "reply":
                        meta["reply"] = m.group(1).lower()
                        saw_reply = True
                    elif key == "project":
                        val = m.group(1).strip()
                        if val:
                            meta["project"] = val
                        else:
                            continue
                    elif key == "notify":
                        val = m.group(1).lower()
                        meta["notify"] = val
                        if not saw_reply:
                            meta["reply"] = "both" if val == "email" else "drive"
                    elif key == "chat":
                        meta["chat"] = m.group(1)
                    elif key == "hop":
                        meta["hop"] = f"{m.group(1)}/{m.group(2)}"
                    elif key == "batch":
                        meta["batch_id"] = m.group(1)
                        meta["batch_total"] = m.group(2)
                    saw_header = True
                    matched = True
                    break
                if matched:
                    continue

        if saw_header and not emitted_content and not line.strip():
            continue

        emitted_content = True
        body_lines.append(line)

    body = "\n".join(body_lines).strip()
    return meta, body


def parse_outbox_result(raw_text: str) -> dict:
    info: dict[str, object] = {
        "timestamp_utc": "",
        "mode": "",
        "agent": "",
        "workspace": "",
        "workdir": "",
        "exit_code": None,
        "chat": "",
        "hop": "",
        "batch": "",
        "output": "",
    }
    lines = raw_text.splitlines()
    output_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip() == "## Output":
            output_idx = idx
            break
        m = re.match(r"^-\s+\*\*([^*]+):\*\*\s*(.+)$", line.strip())
        if not m:
            continue
        label = m.group(1).strip().lower()
        val = m.group(2).strip()
        if val.startswith("`") and val.endswith("`") and len(val) >= 2:
            val = val[1:-1]
        if "timestamp" in label:
            info["timestamp_utc"] = val
        elif label == "mode":
            info["mode"] = val.lower()
        elif label == "agent":
            info["agent"] = val.lower()
        elif label == "workspace":
            info["workspace"] = val
        elif label == "workdir":
            info["workdir"] = val
        elif label == "exit code":
            try:
                info["exit_code"] = int(val)
            except ValueError:
                info["exit_code"] = None
        elif label == "chat":
            info["chat"] = val
        elif label == "hop":
            info["hop"] = val
        elif label == "batch":
            info["batch"] = val

    if output_idx is not None:
        tail_lines = lines[output_idx + 1 :]
        while tail_lines and not tail_lines[0].strip():
            tail_lines.pop(0)
        if tail_lines and tail_lines[0].strip().startswith("```"):
            tail_lines.pop(0)
        while tail_lines and not tail_lines[-1].strip():
            tail_lines.pop()
        if tail_lines and tail_lines[-1].strip() == "```":
            tail_lines.pop()
        info["output"] = "\n".join(tail_lines).strip()

    return info


def try_parse_mcp_payload(body: str) -> list[dict] | None:
    cleaned = unwrap_code_fence(body)
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        return None
    items = [parsed] if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        return None
    calls = []
    for item in items:
        if isinstance(item, dict) and item.get("server") and item.get("tool"):
            calls.append(
                {
                    "server": str(item["server"]),
                    "tool": str(item["tool"]),
                    "args": item.get("args") if "args" in item else item.get("arguments", {}),
                }
            )
    return calls or None


def try_parse_mcp_output(output: str) -> dict | None:
    cleaned = output.strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict) and parsed.get("mode") == "mcp" and isinstance(parsed.get("results"), list):
            return parsed
    except ValueError:
        pass
    return None


def derive_jarvis_title(filename: str) -> str:
    stem = os.path.splitext(os.path.basename(filename))[0]
    cleaned = " ".join(stem.replace("_", " ").replace("-", " ").split())
    if not cleaned:
        return "[Gemini] Bridge Task"
    if cleaned.lower().startswith("[gemini]"):
        return cleaned[:64]
    return f"[Gemini] {cleaned}"[:64]


def humanize_task_title(filename: str) -> str:
    stem = os.path.splitext(os.path.basename(filename))[0]
    return " ".join(stem.replace("_", " ").replace("-", " ").split()) or filename


def parse_harness_note(note_text: str) -> list[dict]:
    matches = list(HARNESS_NOTE_ENTRY_RE.finditer(note_text or ""))
    entries: list[dict] = []
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(note_text)
        block = note_text[start:end].strip()
        ts_str = m.group(1).strip()
        task_name = m.group(2).strip()
        mode = m.group(3).strip().lower()
        exit_raw = m.group(4).strip()
        try:
            exit_code: int | None = int(exit_raw)
        except ValueError:
            exit_code = None

        inp = ""
        out = ""
        if "Input:\n" in block:
            after_in = block.split("Input:\n", 1)[1]
            if "\nOutput:\n" in after_in:
                inp, out = after_in.split("\nOutput:\n", 1)
            else:
                inp = after_in
        elif "Output:\n" in block:
            out = block.split("Output:\n", 1)[1]
        elif block:
            out = block

        epoch_ms = _parse_iso_epoch_ms(ts_str)
        entries.append(
            {
                "id": f"note:{i}:{task_name}",
                "filename": task_name,
                "title": humanize_task_title(task_name),
                "mode": mode,
                "status": "ok" if exit_code == 0 else "error",
                "exit_code": exit_code,
                "timestamp_utc": ts_str,
                "epoch_ms": epoch_ms,
                "project": "",
                "workdir": "",
                "chat": "",
                "hop": "",
                "batch_id": "",
                "batch_total": "",
                "input_raw": inp.strip(),
                "output_raw": out.strip(),
                "mcp_calls": try_parse_mcp_payload(inp) if mode == "mcp" else None,
                "mcp_results": try_parse_mcp_output(out) if mode == "mcp" else None,
                "source": "notes_log",
            }
        )
    entries.reverse()
    return entries


class McpBridgeClient:
    """Thread-safe Streamable HTTP client with short TTL cache for AntiGem local MCP."""

    def __init__(self, mcp_config_path: Path) -> None:
        self.mcp_config_path = mcp_config_path
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()

    def _load_server(self, server_key: str) -> tuple[str, dict[str, str]]:
        cfg = json.loads(self.mcp_config_path.read_text(encoding="utf-8"))
        servers = cfg.get("mcpServers") or cfg
        entry = servers.get(server_key) or {}
        url = str(entry.get("serverUrl") or entry.get("url") or "")
        if not url:
            short = "jarvis" if "jarvis" in server_key else "notes"
            url = f"http://127.0.0.1:8767/{short}"
        raw_headers = entry.get("headers") or {}
        headers = {str(k): str(v) for k, v in raw_headers.items()} if isinstance(raw_headers, dict) else {}
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json, text/event-stream"
        return url, headers

    @staticmethod
    def _parse_body(raw: str) -> dict:
        text = raw.strip()
        if not text:
            return {}
        if text.startswith("data:") or "\ndata:" in text:
            last_obj = {}
            for line in text.splitlines():
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload and payload != "[DONE]":
                        last_obj = json.loads(payload)
            return last_obj
        return json.loads(text)

    def _post(self, url: str, headers: dict[str, str], payload: dict, timeout: float) -> tuple[dict[str, str], dict]:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw = resp.read().decode("utf-8", errors="replace")
            return resp_headers, self._parse_body(raw)

    def call_tool(
        self,
        server_key: str,
        tool: str,
        arguments: dict,
        *,
        timeout: float = 6.0,
        cache_ttl: float = 0.0,
        fresh: bool = False,
    ) -> dict:
        cache_key = f"{server_key}:{tool}:{json.dumps(arguments, sort_keys=True)}"
        now = time.monotonic()
        if cache_ttl > 0 and not fresh:
            with self._lock:
                hit = self._cache.get(cache_key)
                if hit and (now - hit[0]) < cache_ttl:
                    return hit[1]  # type: ignore[return-value]

        try:
            url, headers = self._load_server(server_key)
            resp_headers, init_data = self._post(
                url,
                headers,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "bridger-ui-server", "version": "1.0"},
                    },
                },
                timeout=timeout,
            )
            if init_data.get("error"):
                raise RuntimeError(str(init_data["error"]))
            sid = resp_headers.get("mcp-session-id")
            if sid:
                headers["Mcp-Session-Id"] = sid
            try:
                self._post(
                    url,
                    headers,
                    {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                    timeout=timeout,
                )
            except Exception:
                pass
            _, res = self._post(
                url,
                headers,
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
                timeout=timeout,
            )
            if "error" in res:
                raise RuntimeError(str(res["error"]))
            result = res.get("result") or {}
            texts = [
                str(item.get("text") or "")
                for item in (result.get("content") or [])
                if isinstance(item, dict) and item.get("type") == "text"
            ]
            joined = "\n".join(texts).strip()
            if result.get("isError"):
                if "stop polling" in joined.lower():
                    with self._lock:
                        hit = self._cache.get(cache_key)
                        if hit:
                            return hit[1]  # type: ignore[return-value]
                raise RuntimeError(joined or f"{tool} returned error")
            parsed = json.loads(joined) if joined.startswith("{") or joined.startswith("[") else {"text": joined}
            if cache_ttl > 0:
                with self._lock:
                    self._cache[cache_key] = (time.monotonic(), parsed)
            return parsed
        except Exception as exc:
            if cache_ttl > 0 and "stop polling" in str(exc).lower():
                with self._lock:
                    hit = self._cache.get(cache_key)
                    if hit:
                        return hit[1]  # type: ignore[return-value]
            raise


class BridgerBackend:
    """Core backend service used by the HTTP request handler."""

    def __init__(
        self,
        bridge_dir: Path,
        mcp_config_path: Path,
        projects_root: Path,
        rclone_remote: str = "gdrive",
        drive_bridge_dir: str = "AntiGem_Bridge",
    ) -> None:
        self.bridge_dir = bridge_dir
        self.mcp_config_path = mcp_config_path
        self.projects_root = projects_root
        env_defaults = parse_env_file(bridge_dir / ".env")
        if rclone_remote == "gdrive" and env_defaults.get("RCLONE_REMOTE"):
            rclone_remote = env_defaults["RCLONE_REMOTE"].strip()
        if drive_bridge_dir == "AntiGem_Bridge" and "DRIVE_BRIDGE_DIR" in env_defaults:
            drive_bridge_dir = env_defaults["DRIVE_BRIDGE_DIR"].strip()
        self.rclone_remote = rclone_remote
        self.drive_bridge_dir = drive_bridge_dir
        self.mcp = McpBridgeClient(mcp_config_path)
        self.drive_auth = (
            bridger_setup.DriveAuthSessionManager(
                bridge_dir=bridge_dir,
                remote=rclone_remote,
                drive_dir=drive_bridge_dir,
            )
            if bridger_setup is not None
            else None
        )

    def env_config(self) -> dict[str, str]:
        return parse_env_file(self.bridge_dir / ".env")

    def resolved_defaults(self) -> dict[str, object]:
        env = self.env_config()
        reply_mode = (env.get("REPLY_MODE") or os.environ.get("REPLY_MODE") or "drive").strip().lower()
        if reply_mode not in ("drive", "email", "both"):
            reply_mode = "drive"
        agent_bin = (env.get("AGENT_BIN") or os.environ.get("AGENT_BIN") or "agy").strip().lower()
        gmail_addr = (env.get("GMAIL_ADDRESS") or "").strip()
        gmail_pass = (env.get("GMAIL_APP_PASSWORD") or "").strip()
        gmail_to = (env.get("GMAIL_TO_ADDRESS") or gmail_addr).strip()
        gmail_ok = bool(gmail_addr and gmail_pass)
        alert_on_error = (env.get("ALERT_ON_ERROR") or os.environ.get("ALERT_ON_ERROR") or "1").strip() == "1"
        email_format = (env.get("EMAIL_FORMAT") or os.environ.get("EMAIL_FORMAT") or "minimal").strip().lower()
        if email_format not in ("minimal", "verbose"):
            email_format = "minimal"
        try:
            archive_hours = int(env.get("OUTBOX_ARCHIVE_HOURS") or os.environ.get("OUTBOX_ARCHIVE_HOURS") or 24)
        except ValueError:
            archive_hours = 24
        return {
            "reply_mode": reply_mode,
            "alert_on_error": alert_on_error,
            "email_format": email_format,
            "outbox_archive_hours": archive_hours,
            "agent_bin": agent_bin,
            "poll_interval": int(env.get("POLL_INTERVAL") or os.environ.get("POLL_INTERVAL") or 10),
            "max_workers": int(env.get("MAX_WORKERS") or os.environ.get("MAX_WORKERS") or 3),
            "gmail_configured": gmail_ok,
            "gmail_to_masked": self._mask_email(gmail_to) if gmail_ok else "",
            "rclone_available": bool(shutil.which("rclone")),
            "remote_name": self.rclone_remote,
            "drive_bridge_dir": self.drive_bridge_dir,
        }

    @staticmethod
    def _mask_email(addr: str) -> str:
        if "@" not in addr:
            return addr
        local, domain = addr.split("@", 1)
        if len(local) <= 2:
            return f"{local[0]}*@{domain}" if local else f"*@{domain}"
        return f"{local[:2]}***@{domain}"

    def _scan_tasks(self) -> list[dict]:
        defaults = self.resolved_defaults()
        default_agent = str(defaults["agent_bin"])
        default_reply = str(defaults["reply_mode"])
        outbox_dir = self.bridge_dir / "outbox"
        done_dir = self.bridge_dir / "done"
        inbox_dir = self.bridge_dir / "inbox"
        proc_dir = self.bridge_dir / "processing"

        outbox_map: dict[str, tuple[Path, dict, float]] = {}
        if outbox_dir.is_dir():
            for p in outbox_dir.iterdir():
                if not p.is_file() or not p.name.endswith("_result.md"):
                    continue
                try:
                    raw = p.read_text(encoding="utf-8", errors="replace")
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                parsed = parse_outbox_result(raw)
                outbox_map[p.name] = (p, parsed, mtime)

        records_by_name: dict[str, dict] = {}

        def ingest_file(task_path: Path, state_hint: str) -> None:
            if not task_path.is_file() or task_path.suffix.lower() not in (".md", ".txt"):
                return
            try:
                raw_task = task_path.read_text(encoding="utf-8", errors="replace")
                stat = task_path.stat()
            except OSError:
                return

            meta, body = parse_task_text(raw_task, default_agent=default_agent, default_reply=default_reply)
            outbox_name = f"{task_path.stem}_result.md"
            out_entry = outbox_map.get(outbox_name)

            # Skip stale leftover processing slots if a newer or long-completed result already exists.
            if state_hint == "running":
                done_match = done_dir / task_path.name
                age_sec = time.time() - stat.st_mtime
                if out_entry and (out_entry[2] >= stat.st_mtime or age_sec > 300):
                    return
                if done_match.is_file() and age_sec > 300:
                    return

            exit_code = None
            output_raw = ""
            timestamp_utc = _utc_iso(stat.st_mtime)
            workdir = ""
            workspace = meta["project"] or "Gemini Bridge"
            if out_entry:
                _, out_parsed, out_mtime = out_entry
                exit_code = out_parsed.get("exit_code")
                output_raw = str(out_parsed.get("output") or "")
                if out_parsed.get("timestamp_utc"):
                    timestamp_utc = str(out_parsed["timestamp_utc"])
                else:
                    timestamp_utc = _utc_iso(out_mtime)
                workdir = str(out_parsed.get("workdir") or "")
                if out_parsed.get("workspace"):
                    workspace = str(out_parsed["workspace"])
                if not meta["chat"] and out_parsed.get("chat"):
                    meta["chat"] = str(out_parsed["chat"])
                if not meta["hop"] and out_parsed.get("hop"):
                    meta["hop"] = str(out_parsed["hop"])

            if state_hint in ("queued", "running"):
                status = state_hint
            elif exit_code is None:
                status = "ok"
            elif exit_code == 0:
                status = "ok"
            else:
                status = "error"

            epoch_ms = _parse_iso_epoch_ms(timestamp_utc) or int(stat.st_mtime * 1000)
            mode = str(meta["mode"])
            rec = {
                "id": task_path.name,
                "filename": task_path.name,
                "title": humanize_task_title(task_path.name),
                "jarvis_title": derive_jarvis_title(task_path.name),
                "mode": mode,
                "agent": str(meta["agent"]) if mode == "agent" else "none",
                "reply": str(meta["reply"]),
                "notify": str(meta["notify"]),
                "status": status,
                "exit_code": exit_code,
                "timestamp_utc": timestamp_utc,
                "epoch_ms": epoch_ms,
                "project": workspace,
                "project_raw": str(meta["project"]),
                "workdir": workdir,
                "chat": str(meta["chat"]),
                "hop": str(meta["hop"]),
                "batch_id": str(meta["batch_id"]),
                "batch_total": str(meta["batch_total"]),
                "input_raw": unwrap_code_fence(body) if mode in ("bash", "mcp") else body,
                "output_raw": output_raw,
                "outbox_file": outbox_name if out_entry else "",
                "mcp_calls": try_parse_mcp_payload(body) if mode == "mcp" else None,
                "mcp_results": try_parse_mcp_output(output_raw) if mode == "mcp" else None,
                "source": "bridge_files",
            }
            records_by_name[task_path.name] = rec

        if done_dir.is_dir():
            for p in done_dir.iterdir():
                ingest_file(p, "done")
        if proc_dir.is_dir():
            for slot in proc_dir.iterdir():
                if slot.is_dir():
                    for p in slot.iterdir():
                        ingest_file(p, "running")
        if inbox_dir.is_dir():
            for p in inbox_dir.iterdir():
                ingest_file(p, "queued")

        # Include orphan outbox results (if original done file was removed)
        for out_name, (out_path, out_parsed, out_mtime) in outbox_map.items():
            stem = out_name[: -len("_result.md")]
            if any(os.path.splitext(name)[0] == stem for name in records_by_name):
                continue
            mode = str(out_parsed.get("mode") or "agent")
            exit_code = out_parsed.get("exit_code")
            ts_utc = str(out_parsed.get("timestamp_utc") or _utc_iso(out_mtime))
            output_raw = str(out_parsed.get("output") or "")
            records_by_name[f"{stem}.md"] = {
                "id": f"{stem}.md",
                "filename": f"{stem}.md",
                "title": humanize_task_title(stem),
                "jarvis_title": derive_jarvis_title(stem),
                "mode": mode,
                "agent": str(out_parsed.get("agent") or "none"),
                "reply": "",
                "notify": "",
                "status": "ok" if exit_code in (None, 0) else "error",
                "exit_code": exit_code,
                "timestamp_utc": ts_utc,
                "epoch_ms": _parse_iso_epoch_ms(ts_utc) or int(out_mtime * 1000),
                "project": str(out_parsed.get("workspace") or "Gemini Bridge"),
                "project_raw": "",
                "workdir": str(out_parsed.get("workdir") or ""),
                "chat": str(out_parsed.get("chat") or ""),
                "hop": str(out_parsed.get("hop") or ""),
                "batch_id": "",
                "batch_total": "",
                "input_raw": "",
                "output_raw": output_raw,
                "outbox_file": out_name,
                "mcp_calls": None,
                "mcp_results": try_parse_mcp_output(output_raw) if mode == "mcp" else None,
                "source": "outbox_only",
            }

        items = list(records_by_name.values())
        items.sort(key=lambda x: (int(x.get("epoch_ms") or 0), str(x.get("filename") or "")), reverse=True)
        return items

    def _watcher_tmux_status(self) -> tuple[bool, list[str]]:
        if not shutil.which("tmux"):
            return False, []
        try:
            chk = subprocess.run(
                ["tmux", "has-session", "-t", "antigem-bridge"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            running = chk.returncode == 0
            lines: list[str] = []
            if running:
                cap = subprocess.run(
                    ["tmux", "capture-pane", "-pt", "antigem-bridge", "-S", "-40"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                if cap.returncode == 0:
                    lines = [ln for ln in cap.stdout.splitlines() if ln.strip()][-35:]
            return running, lines
        except Exception:
            return False, []

    def _get_harness_note_entries(self, fresh: bool = False) -> tuple[bool, list[dict]]:
        try:
            listed = self.mcp.call_tool(
                "notes_mcp",
                "notes_list",
                {"kind": "note", "query": NOTE_TITLE, "limit": 10},
                timeout=5.0,
                cache_ttl=3.0,
                fresh=fresh,
            )
            notes = listed.get("notes") or listed.get("items") or []
            note_id = None
            for n in notes:
                if isinstance(n, dict) and n.get("title") == NOTE_TITLE:
                    note_id = n.get("id")
                    break
            if not note_id:
                return True, []
            full = self.mcp.call_tool(
                "notes_mcp",
                "notes_get",
                {"id": note_id},
                timeout=5.0,
                cache_ttl=3.0,
                fresh=fresh,
            )
            return True, parse_harness_note(str(full.get("text") or ""))
        except Exception:
            return False, []

    def _get_jarvis_chats(self, fresh: bool = False) -> tuple[bool, list[dict], dict | None]:
        try:
            state = self.mcp.call_tool("jarvis_mcp", "jarvis_get_state", {}, timeout=5.0, cache_ttl=2.5, fresh=fresh)
        except Exception:
            state = None
        try:
            res = self.mcp.call_tool(
                "jarvis_mcp",
                "jarvis_list_chats",
                {"limit": 50, "sort": "updated_desc"},
                timeout=5.0,
                cache_ttl=2.5,
                fresh=fresh,
            )
            chats = res.get("chats") if isinstance(res, dict) else []
            return True, [c for c in (chats or []) if isinstance(c, dict)], state
        except Exception:
            return False, [], state

    def get_status(self, fresh: bool = False) -> dict:
        defaults = self.resolved_defaults()
        watcher_running, tmux_tail = self._watcher_tmux_status()
        tasks = self._scan_tasks()
        messages = bridge_log.read_messages(self.bridge_dir, limit=250)
        jarvis_ok, jarvis_chats, jarvis_state = self._get_jarvis_chats(fresh=fresh)
        notes_ok, _ = self._get_harness_note_entries(fresh=False)

        running_tasks = [t for t in tasks if t["status"] == "running"]
        queued_tasks = [t for t in tasks if t["status"] == "queued"]
        harness_tasks = [t for t in tasks if t["mode"] in ("bash", "mcp")]
        agent_tasks = [t for t in tasks if t["mode"] == "agent"]

        return {
            "ok": True,
            "time_utc": _utc_iso(),
            "watcher_running": watcher_running,
            "tmux_tail": tmux_tail,
            "jarvis_reachable": jarvis_ok,
            "notes_reachable": notes_ok,
            "pending_approvals": ((jarvis_state or {}).get("pending_permissions") or {}).get("count", 0),
            "config": defaults,
            "counts": {
                "queued": len(queued_tasks),
                "running": len(running_tasks),
                "harness": len(harness_tasks),
                "agent_tasks": len(agent_tasks),
                "messages": len(messages),
                "jarvis_chats": len(jarvis_chats),
            },
        }

    def get_messages(self, chat: str = "", limit: int = 120) -> dict:
        tasks = self._scan_tasks()
        records = bridge_log.read_messages(self.bridge_dir, limit=max(limit, 1), chat=chat or None, newest_first=False)
        existing_drive_files = {r.get("drive_file") for r in records if r.get("drive_file")}

        # Also include any Drive outbox to_gemini_*.md files not in jsonl
        outbox_dir = self.bridge_dir / "outbox"
        if outbox_dir.is_dir():
            for p in sorted(outbox_dir.glob("to_gemini_*.md")):
                rel = f"outbox/{p.name}"
                if rel in existing_drive_files:
                    continue
                try:
                    raw = p.read_text(encoding="utf-8", errors="replace")
                    st = p.stat()
                except OSError:
                    continue
                parsed = self._parse_to_gemini_md(raw, p.name, st.st_mtime)
                if chat and parsed.get("chat") != chat:
                    continue
                records.append(parsed)

        # Merge recent completed tasks as incoming Gemini -> Device bubbles (two-way feed)
        seen_ids = {r.get("id") for r in records if r.get("id")}
        completed_tasks = [t for t in tasks if t.get("status") in ("ok", "error")]
        completed_tasks.sort(key=lambda t: int(t.get("epoch_ms") or 0), reverse=True)
        for t in completed_tasks[:40]:
            t_chat = str(t.get("chat") or "").strip()
            if chat and t_chat != chat:
                continue
            tid = f"task-infeed:{t['filename']}"
            if tid in seen_ids:
                continue
            seen_ids.add(tid)
            out_raw = str(t.get("output_raw") or "").strip()
            preview_lines = [ln.strip() for ln in out_raw.splitlines() if ln.strip() and not ln.strip().startswith("```")]
            summary = "\n".join(preview_lines[:6])[:480] if preview_lines else f"Task {t['filename']} finished (exit {t.get('exit_code')})."
            records.append(
                {
                    "id": tid,
                    "ts": t.get("timestamp_utc") or "",
                    "epoch_ms": int(t.get("epoch_ms") or 0),
                    "direction": "from_gemini",
                    "source": "task_result",
                    "sender": "Gemini → Device",
                    "tag": f"{t.get('mode') or 'task'}:{t.get('agent') or 'none'}" if t.get("agent") not in ("", "none") else (t.get("mode") or "task"),
                    "chat": t_chat,
                    "project": str(t.get("project") or ""),
                    "subject": t.get("title") or t["filename"],
                    "message": summary,
                    "ledger_raw": out_raw[:4000],
                    "delivery": "drive",
                    "drive_file": t.get("outbox_file") or "",
                    "exit_code": t.get("exit_code"),
                    "mode": t.get("mode") or "",
                    "agent": t.get("agent") or "",
                    "ok": t.get("status") == "ok",
                    "status_detail": f"exit={t.get('exit_code')} • {t['filename']}",
                }
            )

        records.sort(key=lambda r: (int(r.get("epoch_ms") or 0), str(r.get("ts") or "")))
        if limit > 0 and len(records) > limit:
            records = records[-limit:]

        synced_chats = self.get_chats().get("chats", [])
        slugs = sorted(
            {
                str(x).strip()
                for x in (
                    [t.get("chat") for t in tasks]
                    + [r.get("chat") for r in bridge_log.read_messages(self.bridge_dir, limit=500)]
                    + [c.get("slug") for c in synced_chats]
                )
                if x and str(x).strip()
            }
        )
        projects = self._discover_projects(tasks)
        return {
            "ok": True,
            "messages": records,
            "chat_slugs": slugs,
            "chats": synced_chats,
            "projects": projects,
            "defaults": self.resolved_defaults(),
        }

    @staticmethod
    def _parse_to_gemini_md(raw: str, filename: str, mtime: float) -> dict:
        lines = raw.splitlines()
        meta: dict[str, str] = {}
        body_start = 0
        for idx, ln in enumerate(lines):
            if ln.strip() == "---":
                body_start = idx + 1
                break
            m = re.match(r"^-\s+\*\*([^*]+):\*\*\s*(.+)$", ln.strip())
            if m:
                k = m.group(1).strip().lower()
                v = m.group(2).strip().strip("`")
                meta[k] = v
        body = "\n".join(lines[body_start:]).strip() if body_start else raw.strip()
        ts = meta.get("timestamp (utc)") or _utc_iso(mtime)
        return bridge_log.normalize_record(
            {
                "id": f"drive:{filename}",
                "ts": ts,
                "epoch_ms": _parse_iso_epoch_ms(ts) or int(mtime * 1000),
                "direction": "to_gemini",
                "source": "drive_outbox",
                "sender": meta.get("sender") or "You",
                "tag": meta.get("tag") or "To-Gemini",
                "chat": meta.get("chat") or "",
                "project": meta.get("project") or "",
                "subject": meta.get("subject") or f"[To-Gemini] {filename}",
                "message": body,
                "delivery": "drive",
                "drive_file": f"outbox/{filename}",
                "ok": True,
                "status_detail": f"Saved to {filename}",
            }
        )

    def _resolve_harness_project_dir(self, project: str = "") -> Path:
        clean = (project or "").strip()
        if clean:
            proj_cand = self.projects_root / clean
            if proj_cand.is_dir():
                return proj_cand.resolve()
            cand = Path(clean).expanduser()
            if cand.is_absolute() and cand.is_dir():
                return cand.resolve()
        # Default to first project under projects_root that has .bridger/
        if self.projects_root.is_dir():
            for p in sorted(self.projects_root.iterdir()):
                if p.is_dir() and (p / ".bridger").is_dir():
                    return p.resolve()
        return self.projects_root

    def get_harness_state(self, project: str = "") -> dict:
        target_dir = self._resolve_harness_project_dir(project)
        bridger_dir = target_dir / ".bridger"
        state_obj: dict = {}
        if (bridger_dir / "state.json").is_file():
            try:
                raw = json.loads((bridger_dir / "state.json").read_text(encoding="utf-8", errors="replace"))
                if isinstance(raw, dict):
                    state_obj = raw
            except (OSError, ValueError):
                state_obj = {}

        recent_progress: list[dict] = []
        checkpoints: list[dict] = []
        if bridger_harness is not None and target_dir.is_dir():
            recent_progress = bridger_harness.read_recent_progress(bridger_dir, limit=15)
            checkpoints = bridger_harness.list_checkpoints(target_dir, limit=15)

        board_obj: dict = {}
        if (bridger_dir / "BOARD.json").is_file():
            try:
                raw_b = json.loads((bridger_dir / "BOARD.json").read_text(encoding="utf-8", errors="replace"))
                if isinstance(raw_b, dict):
                    board_obj = raw_b
            except (OSError, ValueError):
                board_obj = {}

        harness_projects: list[str] = []
        if self.projects_root.is_dir():
            for p in sorted(self.projects_root.iterdir()):
                if p.is_dir() and not p.name.startswith(".") and (p / ".bridger").is_dir():
                    harness_projects.append(p.name)

        return {
            "ok": True,
            "project": project or target_dir.name,
            "workdir": str(target_dir),
            "initialized": bridger_dir.is_dir(),
            "repo_map_exists": (bridger_dir / "repo_map.md").is_file(),
            "board": board_obj,
            "projects": harness_projects,
            "state": state_obj,
            "recent_progress": recent_progress,
            "checkpoints": checkpoints,
        }

    def rollback_harness_checkpoint(self, payload: dict) -> tuple[int, dict]:
        if bridger_harness is None:
            return 500, {"ok": False, "error": "bridger_harness module not available"}
        ref = str(payload.get("ref") or "").strip()
        project = str(payload.get("project") or "").strip()
        if not ref:
            return 400, {"ok": False, "error": "Checkpoint ref is required."}
        target_dir = self._resolve_harness_project_dir(project)
        ok, msg = bridger_harness.rollback_checkpoint(target_dir, ref)
        return (200 if ok else 400), {"ok": ok, "message": msg, "workdir": str(target_dir), "ref": ref}

    def get_chats(self) -> dict:
        """Read synced cloud chat registry entries from ~/.antigem_bridge/chats/*.json."""
        chats_dir = self.bridge_dir / "chats"
        by_slug: dict[str, dict] = {}
        if chats_dir.is_dir():
            for p in sorted(chats_dir.glob("*.json")):
                if not p.is_file():
                    continue
                try:
                    raw_obj = json.loads(p.read_text(encoding="utf-8", errors="replace"))
                except (OSError, json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(raw_obj, dict):
                    continue
                slug = str(raw_obj.get("slug") or p.stem).strip()
                if not slug or not CHAT_SLUG_RE.fullmatch(slug):
                    continue
                title = str(raw_obj.get("title") or slug).strip() or slug
                try:
                    fallback_ts = _utc_iso(p.stat().st_mtime)
                except OSError:
                    fallback_ts = _utc_iso()
                updated_at = str(raw_obj.get("updated_at") or fallback_ts).strip() or fallback_ts
                notify_mode = str(raw_obj.get("notify_mode") or "drive").strip().lower()
                if notify_mode not in ("drive", "email", "both", "none"):
                    notify_mode = "drive"
                entry = {
                    "slug": slug,
                    "title": title,
                    "updated_at": updated_at,
                    "notify_mode": notify_mode,
                }
                prev = by_slug.get(slug)
                if prev is None or str(entry["updated_at"]) >= str(prev["updated_at"]):
                    by_slug[slug] = entry

        chats_list = sorted(
            by_slug.values(),
            key=lambda c: (str(c.get("updated_at") or ""), str(c.get("slug") or "")),
            reverse=True,
        )
        return {
            "ok": True,
            "chats": chats_list,
            "count": len(chats_list),
        }

    def _discover_projects(self, tasks: list[dict]) -> list[str]:
        names: set[str] = set()
        if self.projects_root.is_dir():
            for p in self.projects_root.iterdir():
                if p.is_dir() and not p.name.startswith("."):
                    names.add(p.name)
        for t in tasks:
            pr = str(t.get("project_raw") or "").strip()
            if pr:
                names.add(pr)
        return sorted(names, key=str.casefold)

    def send_to_gemini(self, payload: dict) -> tuple[int, dict]:
        message = payload.get("message")
        if not isinstance(message, str) or not message.strip():
            return 400, {"ok": False, "error": "Message body is required."}
        message_clean = message.strip()

        chat = str(payload.get("chat") or "").strip()
        if chat and not CHAT_SLUG_RE.fullmatch(chat):
            return 400, {"ok": False, "error": "Chat slug must match [a-zA-Z0-9_-]+."}

        project = str(payload.get("project") or "").strip()
        kind = str(payload.get("kind") or "message").strip().lower()
        tag = "AntiGem-Alert" if kind == "alert" else "To-Gemini"

        defaults = self.resolved_defaults()
        requested_delivery = str(payload.get("delivery") or "auto").strip().lower()
        if requested_delivery == "auto":
            delivery = str(defaults["reply_mode"])
        elif requested_delivery in ("email", "drive", "both"):
            delivery = requested_delivery
        else:
            return 400, {"ok": False, "error": f"Invalid delivery mode: {requested_delivery}"}

        custom_suffix = str(payload.get("subject_suffix") or "").strip()
        if custom_suffix:
            suffix = " ".join(custom_suffix.splitlines())[:80]
        elif project:
            suffix = " ".join(project.splitlines())[:80]
        else:
            first_line = next((ln.strip() for ln in message_clean.splitlines() if ln.strip()), "Message from Bridger UI")
            suffix = first_line[:80]

        effective_tag = f"{tag}:{chat}" if chat else tag
        subject = f"[{effective_tag}] {suffix}" if suffix else f"[{effective_tag}]"
        ts_iso = bridge_log.utc_now_iso()

        drive_result: dict | None = None
        email_result: dict | None = None
        drive_rel = ""
        overall_ok = True
        details: list[str] = []

        if delivery in ("drive", "both"):
            stamp_slug = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            chat_part = f"_{chat}" if chat else ""
            fname = f"to_gemini_{stamp_slug}{chat_part}.md"
            outbox_dir = self.bridge_dir / "outbox"
            outbox_dir.mkdir(parents=True, exist_ok=True)
            local_file = outbox_dir / fname
            drive_rel = f"outbox/{fname}"
            header_lines = [
                f"# {subject}",
                f"- **Timestamp (UTC):** {ts_iso}",
                f"- **Direction:** AntiGem -> Gemini",
                f"- **Sender:** You (Bridger UI)",
                f"- **Tag:** `{tag}`",
                f"- **Chat:** `{chat or 'global'}`",
                f"- **Project:** `{project or 'none'}`",
                f"- **Subject:** {subject}",
                "",
                "---",
                "",
                message_clean,
                "",
            ]
            local_file.write_text("\n".join(header_lines), encoding="utf-8")

            rclone_bin = shutil.which("rclone")
            if not rclone_bin:
                drive_result = {"ok": False, "local_file": str(local_file), "detail": "rclone not found on PATH"}
                overall_ok = False
                details.append("Drive: rclone missing")
            else:
                clean_dir = (self.drive_bridge_dir or "").strip().strip("/")
                remote_prefix = f"{self.rclone_remote}:{clean_dir}/" if clean_dir else f"{self.rclone_remote}:"
                remote_dest = f"{remote_prefix}outbox/{fname}"
                try:
                    proc = subprocess.run(
                        [rclone_bin, "copyto", str(local_file), remote_dest, "--quiet"],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    if proc.returncode == 0:
                        drive_result = {"ok": True, "remote": remote_dest, "detail": f"Uploaded to {remote_dest}"}
                        details.append(f"Drive: {fname}")
                    else:
                        err = (proc.stderr or proc.stdout or f"rclone exit {proc.returncode}").strip()
                        drive_result = {"ok": False, "remote": remote_dest, "detail": err[:300]}
                        overall_ok = False
                        details.append(f"Drive error: {err[:140]}")
                except Exception as exc:
                    drive_result = {"ok": False, "detail": str(exc)}
                    overall_ok = False
                    details.append(f"Drive error: {exc}")

        if delivery in ("email", "both"):
            gmail_push = self.bridge_dir / "gmail_push.py"
            if not gmail_push.is_file():
                email_result = {"ok": False, "detail": f"gmail_push.py not found at {gmail_push}"}
                overall_ok = False
                details.append("Email: gmail_push.py missing")
            else:
                body_text = f"Project: {project}\n\n{message_clean}" if project else message_clean
                cmd = [
                    sys.executable,
                    str(gmail_push),
                    "--strict",
                    "--tag",
                    tag,
                    "--subject-suffix",
                    suffix,
                    "--body",
                    body_text,
                    "--env-file",
                    str(self.bridge_dir / ".env"),
                ]
                if chat:
                    cmd.extend(["--chat", chat])
                to_email = str(payload.get("to_email") or "").strip()
                if to_email:
                    cmd.extend(["--to", to_email])
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                    out_txt = "\n".join(x.strip() for x in (proc.stdout, proc.stderr) if x.strip())
                    if proc.returncode == 0:
                        email_result = {"ok": True, "detail": out_txt or "Sent via Gmail"}
                        details.append("Email: sent")
                    else:
                        email_result = {"ok": False, "detail": out_txt or f"gmail_push exited {proc.returncode}"}
                        overall_ok = False
                        details.append(f"Email error: {(out_txt or str(proc.returncode))[:160]}")
                except Exception as exc:
                    email_result = {"ok": False, "detail": str(exc)}
                    overall_ok = False
                    details.append(f"Email error: {exc}")

        record = bridge_log.append_message(
            {
                "ts": ts_iso,
                "direction": "to_gemini",
                "source": "user_ui",
                "sender": "You",
                "tag": tag,
                "chat": chat,
                "project": project,
                "subject": subject,
                "message": message_clean,
                "delivery": delivery,
                "drive_file": drive_rel,
                "ok": overall_ok,
                "status_detail": " · ".join(details) if details else "Logged",
            },
            bridge_dir=self.bridge_dir,
        )
        return (200 if overall_ok else 502), {
            "ok": overall_ok,
            "delivery_used": delivery,
            "email": email_result,
            "drive": drive_result,
            "record": record,
            "error": None if overall_ok else (" · ".join(details) or "Delivery failed"),
        }

    def get_harness(
        self,
        *,
        mode: str = "all",
        status: str = "all",
        query: str = "",
        limit: int = 120,
        fresh: bool = False,
    ) -> dict:
        tasks = [t for t in self._scan_tasks() if t["mode"] in ("bash", "mcp", "harness")]
        seen_names = {t["filename"] for t in tasks}

        notes_ok, note_entries = self._get_harness_note_entries(fresh=fresh)
        for ne in note_entries:
            if ne["filename"] not in seen_names:
                tasks.append(ne)
                seen_names.add(ne["filename"])

        tasks.sort(key=lambda x: (int(x.get("epoch_ms") or 0), str(x.get("filename") or "")), reverse=True)

        mode_f = mode.strip().lower()
        status_f = status.strip().lower()
        q_f = query.strip().casefold()

        filtered: list[dict] = []
        for item in tasks:
            if mode_f in ("bash", "mcp", "harness") and item.get("mode") != mode_f:
                continue
            if status_f in ("running", "queued", "ok", "error") and item.get("status") != status_f:
                continue
            if q_f:
                hay = " ".join(
                    [
                        str(item.get("filename") or ""),
                        str(item.get("title") or ""),
                        str(item.get("project") or ""),
                        str(item.get("chat") or ""),
                        str(item.get("input_raw") or ""),
                        str(item.get("output_raw") or ""),
                    ]
                ).casefold()
                if q_f not in hay:
                    continue
            filtered.append(item)

        if limit > 0:
            filtered = filtered[:limit]

        watcher_running, tmux_tail = self._watcher_tmux_status()
        return {
            "ok": True,
            "items": filtered,
            "total": len(tasks),
            "notes_reachable": notes_ok,
            "watcher_running": watcher_running,
            "tmux_tail": tmux_tail,
        }

    def _extract_referenced_chat_ids(self, tasks: list[dict]) -> dict[str, list[dict]]:
        refs: dict[str, list[dict]] = {}
        for t in tasks:
            if t.get("mode") != "mcp" or not t.get("mcp_calls"):
                continue
            for call in t["mcp_calls"]:
                args = call.get("args")
                if not isinstance(args, dict):
                    continue
                cid = str(args.get("id") or "").strip()
                if cid and len(cid) >= 8:
                    refs.setdefault(cid, []).append(t)
        return refs

    def get_agent_chats(self, *, scope: str = "bridge", agent: str = "all", query: str = "", fresh: bool = False) -> dict:
        tasks = self._scan_tasks()
        messages = bridge_log.read_messages(self.bridge_dir, limit=400, newest_first=False)
        jarvis_ok, jarvis_chats, _ = self._get_jarvis_chats(fresh=fresh)

        ref_map = self._extract_referenced_chat_ids(tasks)
        agent_tasks = [t for t in tasks if t["mode"] == "agent"]
        tasks_by_jarvis_title = {t["jarvis_title"].casefold(): t for t in agent_tasks}

        threads: list[dict] = []
        matched_task_files: set[str] = set()

        # 1. Jarvis live chats
        for jc in jarvis_chats:
            cid = str(jc.get("id") or "")
            title = str(jc.get("title") or "Conversation")
            proj = str(jc.get("project") or "")
            j_agent = str(jc.get("agent") or "agy").lower()
            linked_task = tasks_by_jarvis_title.get(title.casefold())
            if linked_task:
                matched_task_files.add(linked_task["filename"])
            referenced_tasks = ref_map.get(cid, [])

            is_bridge = (
                title.casefold().startswith("[gemini]")
                or "gemini-bridge" in proj.casefold()
                or "gemini bridge" in proj.casefold()
                or bool(linked_task)
                or bool(referenced_tasks)
            )
            slug = (linked_task or {}).get("chat") or ""
            preview = ""
            if referenced_tasks:
                preview = f"Referenced by {referenced_tasks[0]['filename']}"
            elif linked_task:
                preview = (linked_task.get("output_raw") or linked_task.get("input_raw") or "")[:160]
            else:
                preview = f"Project: {proj}" if proj else "AntiGem chat"

            threads.append(
                {
                    "thread_id": f"jarvis:{cid}",
                    "kind": "jarvis_chat",
                    "raw_id": cid,
                    "title": title,
                    "agent": j_agent,
                    "project": proj,
                    "chat_slug": slug,
                    "running": bool(jc.get("running")),
                    "on_screen": bool(jc.get("on_screen")),
                    "updated_label": str(jc.get("updated") or ""),
                    "epoch_ms": int((linked_task or {}).get("epoch_ms") or 0),
                    "is_bridge": is_bridge,
                    "preview": preview,
                    "task_filename": (linked_task or {}).get("filename") or "",
                }
            )

        # 2. Agent bridge tasks (# MODE: agent) not already covered as a live jarvis chat (or claude/codex/opencode)
        for t in agent_tasks:
            if t["filename"] in matched_task_files:
                continue
            threads.append(
                {
                    "thread_id": f"task:{t['filename']}",
                    "kind": "agent_task",
                    "raw_id": t["filename"],
                    "title": t["title"],
                    "agent": t["agent"],
                    "project": t["project"],
                    "chat_slug": t["chat"],
                    "running": t["status"] in ("running", "queued"),
                    "on_screen": False,
                    "updated_label": t["timestamp_utc"],
                    "epoch_ms": int(t["epoch_ms"]),
                    "is_bridge": True,
                    "preview": (t.get("output_raw") or t.get("input_raw") or "")[:160],
                    "task_filename": t["filename"],
                    "exit_code": t.get("exit_code"),
                }
            )

        # 3. Chat-slug unified threads (# CHAT: <slug> across tasks + bridge_messages)
        slug_groups: dict[str, dict] = {}
        for t in tasks:
            slug = str(t.get("chat") or "").strip()
            if not slug:
                continue
            grp = slug_groups.setdefault(
                slug,
                {"tasks": [], "messages": [], "epoch_ms": 0, "agents": set(), "projects": set()},
            )
            grp["tasks"].append(t)
            grp["epoch_ms"] = max(grp["epoch_ms"], int(t.get("epoch_ms") or 0))
            if t.get("agent") and t["agent"] != "none":
                grp["agents"].add(t["agent"])
            if t.get("project"):
                grp["projects"].add(t["project"])

        for m in messages:
            slug = str(m.get("chat") or "").strip()
            if not slug:
                continue
            grp = slug_groups.setdefault(
                slug,
                {"tasks": [], "messages": [], "epoch_ms": 0, "agents": set(), "projects": set()},
            )
            grp["messages"].append(m)
            grp["epoch_ms"] = max(grp["epoch_ms"], int(m.get("epoch_ms") or 0))
            if m.get("project"):
                grp["projects"].add(m["project"])

        slug_threads: list[dict] = []
        for slug, grp in slug_groups.items():
            last_msg = grp["messages"][-1] if grp["messages"] else None
            last_task = grp["tasks"][0] if grp["tasks"] else None
            preview = (
                str(last_msg.get("message") or "")[:140]
                if last_msg
                else str((last_task or {}).get("output_raw") or (last_task or {}).get("input_raw") or "")[:140]
            )
            slug_threads.append(
                {
                    "thread_id": f"slug:{slug}",
                    "kind": "chat_slug",
                    "raw_id": slug,
                    "title": f"#{slug}",
                    "agent": ", ".join(sorted(grp["agents"])) or "multi",
                    "project": ", ".join(sorted(grp["projects"]))[:60],
                    "chat_slug": slug,
                    "running": any(t["status"] == "running" for t in grp["tasks"]),
                    "on_screen": False,
                    "updated_label": _utc_iso(grp["epoch_ms"] / 1000.0) if grp["epoch_ms"] else "",
                    "epoch_ms": grp["epoch_ms"],
                    "is_bridge": True,
                    "preview": preview or f"{len(grp['tasks'])} tasks · {len(grp['messages'])} messages",
                    "message_count": len(grp["messages"]),
                    "task_count": len(grp["tasks"]),
                }
            )
        slug_threads.sort(key=lambda th: int(th.get("epoch_ms") or 0), reverse=True)
        threads.extend(slug_threads)

        scope_f = scope.strip().lower()
        agent_f = agent.strip().lower()
        q_f = query.strip().casefold()

        filtered: list[dict] = []
        for th in threads:
            if scope_f == "bridge" and not th["is_bridge"]:
                continue
            elif scope_f == "slugs" and th["kind"] != "chat_slug":
                continue
            elif scope_f == "tasks" and th["kind"] != "agent_task":
                continue
            elif scope_f == "jarvis" and th["kind"] != "jarvis_chat":
                continue

            if agent_f != "all" and agent_f not in str(th.get("agent") or "").lower():
                continue

            if q_f:
                hay = " ".join(
                    [
                        str(th.get("title") or ""),
                        str(th.get("project") or ""),
                        str(th.get("chat_slug") or ""),
                        str(th.get("preview") or ""),
                        str(th.get("agent") or ""),
                    ]
                ).casefold()
                if q_f not in hay:
                    continue
            filtered.append(th)

        # Keep Jarvis chats in their live order first when epoch_ms is 0, else sort newest
        return {
            "ok": True,
            "jarvis_reachable": jarvis_ok,
            "threads": filtered,
        }

    def get_agent_chat_detail(self, thread_id: str, fresh: bool = False) -> tuple[int, dict]:
        tasks = self._scan_tasks()
        all_messages = bridge_log.read_messages(self.bridge_dir, limit=500, newest_first=False)

        if thread_id.startswith("jarvis:"):
            cid = thread_id[len("jarvis:") :]
            try:
                info = self.mcp.call_tool("jarvis_mcp", "jarvis_get_chat", {"id": cid}, timeout=6.0, cache_ttl=2.0, fresh=fresh)
                hist = self.mcp.call_tool(
                    "jarvis_mcp",
                    "jarvis_read_chat",
                    {"id": cid, "limit": 50, "from_end": True, "role": "all", "include_tools": True, "max_chars": 30000},
                    timeout=8.0,
                    cache_ttl=2.0,
                    fresh=fresh,
                )
            except Exception as exc:
                return 502, {"ok": False, "error": f"Cannot load Jarvis chat {cid}: {exc}"}

            title = str(info.get("title") or "Conversation")
            agent_name = str(info.get("agent") or "agy")
            project = str(info.get("project") or "")
            running = bool(info.get("running"))
            is_gemini_chat = title.casefold().startswith("[gemini]") or "gemini" in project.casefold()

            raw_msgs = list(hist.get("messages") or [])
            if hist.get("order") == "newest_first":
                raw_msgs.reverse()

            ref_tasks = self._extract_referenced_chat_ids(tasks).get(cid, [])
            linked_task = next((t for t in tasks if t["mode"] == "agent" and t["jarvis_title"].casefold() == title.casefold()), None)
            chat_slug = (linked_task or {}).get("chat") or ""

            bubbles: list[dict] = []
            for idx, m in enumerate(raw_msgs):
                role = str(m.get("role") or "user")
                text = str(m.get("text") or "")
                speaker = "agent" if role == "assistant" else ("gemini" if (is_gemini_chat or "gemini" in text[:160].lower()) else "user")
                bubbles.append(
                    {
                        "id": f"jmsg:{idx}",
                        "speaker": speaker,
                        "sender_label": f"Agent ({agent_name})" if speaker == "agent" else ("Gemini / Bridge" if speaker == "gemini" else "You"),
                        "time_label": str(m.get("time") or ""),
                        "text": text,
                        "cut": bool(m.get("cut")),
                        "tools": m.get("tools") or [],
                        "meta": {},
                    }
                )

            # Append related bridge callbacks
            for cb in all_messages:
                cb_proj = str(cb.get("project") or "").casefold()
                cb_chat = str(cb.get("chat") or "")
                if (chat_slug and cb_chat == chat_slug) or (project and project.casefold() in cb_proj):
                    bubbles.append(
                        {
                            "id": cb["id"],
                            "speaker": "callback",
                            "sender_label": f"{cb['sender']} -> [{cb['tag']}{':' + cb_chat if cb_chat else ''}]",
                            "time_label": cb["ts"],
                            "text": cb["message"],
                            "tools": [],
                            "meta": {
                                "delivery": cb.get("delivery"),
                                "ok": cb.get("ok"),
                                "subject": cb.get("subject"),
                                "status_detail": cb.get("status_detail"),
                            },
                        }
                    )

            return 200, {
                "ok": True,
                "thread": {
                    "thread_id": thread_id,
                    "kind": "jarvis_chat",
                    "raw_id": cid,
                    "title": title,
                    "agent": agent_name,
                    "project": project,
                    "chat_slug": chat_slug,
                    "running": running,
                    "waiting_permissions": info.get("waiting_permissions"),
                    "can_reply": not running,
                    "reply_mode": "jarvis",
                    "can_open": True,
                    "linked_task": (linked_task or {}).get("filename") or "",
                    "referenced_by": [rt["filename"] for rt in ref_tasks],
                },
                "bubbles": bubbles,
            }

        if thread_id.startswith("task:"):
            fname = thread_id[len("task:") :]
            task = next((t for t in tasks if t["filename"] == fname), None)
            if not task:
                return 404, {"ok": False, "error": f"Task {fname} not found"}

            bubbles = [
                {
                    "id": f"task-in:{fname}",
                    "speaker": "gemini",
                    "sender_label": "Gemini (Bridge Inbox)",
                    "time_label": task["timestamp_utc"],
                    "text": task["input_raw"] or "(empty prompt)",
                    "tools": [],
                    "meta": {
                        "mode": task["mode"],
                        "agent": task["agent"],
                        "project": task["project"],
                        "chat": task["chat"],
                        "hop": task["hop"],
                        "batch": f"{task['batch_id']} ({task['batch_total']})" if task["batch_id"] else "",
                    },
                }
            ]
            if task["output_raw"] or task["status"] in ("ok", "error"):
                bubbles.append(
                    {
                        "id": f"task-out:{fname}",
                        "speaker": "agent",
                        "sender_label": f"Agent ({task['agent']})",
                        "time_label": task["timestamp_utc"],
                        "text": task["output_raw"] or "(no output captured)",
                        "tools": [],
                        "meta": {
                            "exit_code": task["exit_code"],
                            "outbox_file": task["outbox_file"],
                            "workdir": task["workdir"],
                        },
                    }
                )
            if task["chat"]:
                for cb in all_messages:
                    if cb.get("chat") == task["chat"]:
                        bubbles.append(
                            {
                                "id": cb["id"],
                                "speaker": "callback",
                                "sender_label": f"{cb['sender']} -> [{cb['tag']}:{cb['chat']}]",
                                "time_label": cb["ts"],
                                "text": cb["message"],
                                "tools": [],
                                "meta": {"ok": cb.get("ok"), "delivery": cb.get("delivery")},
                            }
                        )

            return 200, {
                "ok": True,
                "thread": {
                    "thread_id": thread_id,
                    "kind": "agent_task",
                    "raw_id": fname,
                    "title": task["title"],
                    "agent": task["agent"],
                    "project": task["project"],
                    "chat_slug": task["chat"],
                    "running": task["status"] in ("running", "queued"),
                    "can_reply": True,
                    "reply_mode": "queue_followup",
                    "can_open": False,
                },
                "bubbles": bubbles,
            }

        if thread_id.startswith("slug:"):
            slug = thread_id[len("slug:") :]
            slug_tasks = sorted([t for t in tasks if t.get("chat") == slug], key=lambda x: int(x.get("epoch_ms") or 0))
            slug_msgs = [m for m in all_messages if m.get("chat") == slug]

            events: list[tuple[int, dict]] = []
            for t in slug_tasks:
                ep = int(t.get("epoch_ms") or 0)
                events.append(
                    (
                        ep,
                        {
                            "id": f"slug-in:{t['filename']}",
                            "speaker": "gemini",
                            "sender_label": f"Gemini -> {t['filename']} ({t['mode']})",
                            "time_label": t["timestamp_utc"],
                            "text": t["input_raw"] or "(empty)",
                            "tools": [],
                            "meta": {"mode": t["mode"], "agent": t["agent"], "hop": t["hop"], "project": t["project"]},
                        },
                    )
                )
                if t["output_raw"] or t["status"] in ("ok", "error"):
                    events.append(
                        (
                            ep + 1,
                            {
                                "id": f"slug-out:{t['filename']}",
                                "speaker": "agent",
                                "sender_label": f"AntiGem ({t['agent'] if t['agent'] != 'none' else t['mode']})",
                                "time_label": t["timestamp_utc"],
                                "text": t["output_raw"] or "(no output)",
                                "tools": [],
                                "meta": {"exit_code": t["exit_code"], "outbox_file": t["outbox_file"]},
                            },
                        )
                    )

            for m in slug_msgs:
                events.append(
                    (
                        int(m.get("epoch_ms") or 0),
                        {
                            "id": m["id"],
                            "speaker": "callback",
                            "sender_label": f"{m['sender']} -> [{m['tag']}:{slug}]",
                            "time_label": m["ts"],
                            "text": m["message"],
                            "tools": [],
                            "meta": {"delivery": m.get("delivery"), "ok": m.get("ok"), "subject": m.get("subject")},
                        },
                    )
                )

            events.sort(key=lambda pair: pair[0])
            return 200, {
                "ok": True,
                "thread": {
                    "thread_id": thread_id,
                    "kind": "chat_slug",
                    "raw_id": slug,
                    "title": f"#{slug}",
                    "agent": "bridge",
                    "project": "",
                    "chat_slug": slug,
                    "running": any(t["status"] == "running" for t in slug_tasks),
                    "can_reply": True,
                    "reply_mode": "send_to_gemini",
                    "can_open": False,
                },
                "bubbles": [b for _, b in events],
            }

        return 404, {"ok": False, "error": f"Unknown thread_id: {thread_id}"}

    def send_to_agent_chat(self, thread_id: str, payload: dict) -> tuple[int, dict]:
        if not thread_id.startswith("jarvis:"):
            return 400, {"ok": False, "error": "Replies are only supported for live Jarvis agent chats."}
        cid = thread_id[len("jarvis:") :]
        msg = str(payload.get("message") or "").strip()
        if not msg:
            return 400, {"ok": False, "error": "Message is required."}
        reason = str(payload.get("reason") or "user_named_this_chat").strip()
        if reason not in ("user_named_this_chat", "continues_that_chats_work"):
            reason = "user_named_this_chat"

        try:
            info = self.mcp.call_tool("jarvis_mcp", "jarvis_get_chat", {"id": cid}, timeout=6.0, fresh=True)
            if info.get("running"):
                return 409, {"ok": False, "error": "This agent chat is currently running. Wait for it to finish before sending another message."}
            res = self.mcp.call_tool(
                "jarvis_mcp",
                "jarvis_send_to_chat",
                {"id": cid, "message": msg, "reason": reason},
                timeout=8.0,
                fresh=True,
            )
            return 200, {"ok": True, "chat_id": cid, "result": res}
        except Exception as exc:
            return 502, {"ok": False, "error": str(exc)}

    def queue_agent_followup(self, thread_id: str, payload: dict) -> tuple[int, dict]:
        if not thread_id.startswith("task:"):
            return 400, {"ok": False, "error": "Queue follow-up is only supported for task: threads."}
        raw_fname = thread_id[len("task:") :].strip()
        if not raw_fname or "/" in raw_fname or "\\" in raw_fname or ".." in raw_fname:
            return 400, {"ok": False, "error": "Invalid task thread_id."}

        msg = str(payload.get("message") or "").strip()
        if not msg:
            return 400, {"ok": False, "error": "Follow-up message is required."}

        tasks = self._scan_tasks()
        parent = next((t for t in tasks if t["filename"] == raw_fname), None)

        mode = str(payload.get("mode") or (parent.get("mode") if parent else "") or "agent").strip().lower()
        if mode not in ("agent", "harness", "bash"):
            return 400, {"ok": False, "error": f"Unsupported mode: {mode}"}

        agent = str(payload.get("agent") or (parent.get("agent") if parent else "") or "agy").strip().lower()
        if mode == "bash":
            agent = "none"
        elif agent not in ("agy", "claude", "codex", "opencode", "none"):
            return 400, {"ok": False, "error": f"Unsupported agent: {agent}"}

        project = str(payload.get("project") or (parent.get("project") if parent else "") or "").strip()
        chat = str(payload.get("chat") or (parent.get("chat") if parent else "") or "").strip()
        swarm = bool(payload.get("swarm", False))

        headers = [f"# MODE: {mode}"]
        if mode in ("agent", "harness") and agent and agent != "none":
            headers.append(f"# AGENT: {agent}")
        if project:
            headers.append(f"# PROJECT: {project}")
        if chat:
            headers.append(f"# CHAT: {chat}")
        if mode == "harness":
            headers.append("# CHECKPOINT: 1")
        if swarm:
            headers.append("# SWARM: 1")

        task_content = "\n".join(headers) + "\n\n" + f"Follow-up to `{raw_fname}`:\n\n{msg}\n"
        inbox_dir = self.bridge_dir / "inbox"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(raw_fname).stem)[:32] or "task"
        new_fname = f"followup_{stamp}_{safe_stem}.md"
        target_path = inbox_dir / new_fname
        target_path.write_text(task_content, encoding="utf-8")

        return 200, {
            "ok": True,
            "filename": new_fname,
            "path": str(target_path),
            "mode": mode,
            "agent": agent,
            "project": project,
            "chat": chat,
            "swarm": swarm,
        }

    def open_agent_chat(self, thread_id: str) -> tuple[int, dict]:
        if not thread_id.startswith("jarvis:"):
            return 400, {"ok": False, "error": "Only live Jarvis chats can be opened in AntiGem."}
        cid = thread_id[len("jarvis:") :]
        try:
            res = self.mcp.call_tool("jarvis_mcp", "jarvis_open_chat", {"id": cid}, timeout=6.0, fresh=True)
            return 200, {"ok": True, "result": res}
        except Exception as exc:
            return 502, {"ok": False, "error": str(exc)}

    def start_watcher(self) -> tuple[int, dict]:
        running, _ = self._watcher_tmux_status()
        if running:
            return 200, {"ok": True, "already_running": True, "message": "Watcher tmux session 'antigem-bridge' is already running."}
        tmux_bin = shutil.which("tmux")
        watcher = self.bridge_dir / "antigem_watcher.sh"
        if not tmux_bin:
            return 500, {"ok": False, "error": "tmux is not installed."}
        if not watcher.is_file():
            return 500, {"ok": False, "error": f"Watcher not found at {watcher}"}
        home = os.path.expanduser("~")
        cmd_str = f"WORKSPACE_DIR={home} LOCAL_BRIDGE_DIR={self.bridge_dir} {watcher}"
        proc = subprocess.run([tmux_bin, "new", "-d", "-s", "antigem-bridge", cmd_str], capture_output=True, text=True, timeout=8)
        if proc.returncode != 0:
            return 500, {"ok": False, "error": (proc.stderr or proc.stdout or "Failed to start tmux session").strip()}
        return 200, {"ok": True, "already_running": False, "message": "Started 'antigem-bridge' tmux session."}

    def get_setup_status(self, fresh: bool = False, verify_smtp: bool = False) -> tuple[int, dict]:
        if bridger_setup is None:
            return 500, {"ok": False, "error": "bridger_setup.py is not installed."}
        data = bridger_setup.run_doctor(
            bridge_dir=self.bridge_dir,
            remote=self.rclone_remote,
            drive_dir=self.drive_bridge_dir,
            live_drive=fresh,
            verify_smtp=verify_smtp,
        )
        data["drive_auth"] = self.drive_auth.snapshot() if self.drive_auth else {"status": "idle"}
        return 200, data

    def update_setup_config(self, payload: dict) -> tuple[int, dict]:
        if bridger_setup is None:
            return 500, {"ok": False, "error": "bridger_setup.py is not installed."}
        updates: dict[str, str] = {}
        agent_bin = str(payload.get("agent_bin") or "").strip().lower()
        if agent_bin:
            if agent_bin not in ("agy", "claude", "codex", "opencode"):
                return 400, {"ok": False, "error": "agent_bin must be agy, claude, codex, or opencode."}
            updates["AGENT_BIN"] = agent_bin
        reply_mode = str(payload.get("reply_mode") or "").strip().lower()
        if reply_mode:
            if reply_mode not in ("email", "both", "drive"):
                return 400, {"ok": False, "error": "reply_mode must be email, both, or drive."}
            updates["REPLY_MODE"] = reply_mode
        email_format = str(payload.get("email_format") or "").strip().lower()
        if email_format in ("minimal", "verbose"):
            updates["EMAIL_FORMAT"] = email_format
        if "alert_on_error" in payload:
            updates["ALERT_ON_ERROR"] = "1" if bool(payload["alert_on_error"]) else "0"
        if "auto_restart_on_open" in payload:
            updates["BRIDGER_AUTO_RESTART_ON_OPEN"] = "1" if bool(payload["auto_restart_on_open"]) else "0"
        if not updates:
            return 400, {"ok": False, "error": "No valid configuration fields provided."}

        env_path = self.bridge_dir / ".env"
        bridger_setup.upsert_env_vars(env_path, updates, example_path=self.bridge_dir / ".env.example")
        if agent_bin:
            bridger_setup.ensure_reporting_rule(agent_bin)
        running, _ = self._watcher_tmux_status()
        if running:
            bridger_setup.restart_watcher(self.bridge_dir)
        return 200, {"ok": True, "updated": updates, "defaults": self.resolved_defaults()}

    def start_drive_auth(self, payload: dict) -> tuple[int, dict]:
        if self.drive_auth is None:
            return 500, {"ok": False, "error": "bridger_setup.py is not installed."}
        res = self.drive_auth.start(
            client_id=str(payload.get("client_id") or ""),
            client_secret=str(payload.get("client_secret") or ""),
            client_json=str(payload.get("client_json") or ""),
        )
        return (200 if res.get("ok") else 400), res

    def get_drive_auth_status(self) -> tuple[int, dict]:
        if self.drive_auth is None:
            return 500, {"ok": False, "error": "bridger_setup.py is not installed."}
        return 200, {"ok": True, **self.drive_auth.snapshot()}

    def cancel_drive_auth(self) -> tuple[int, dict]:
        if self.drive_auth is None:
            return 500, {"ok": False, "error": "bridger_setup.py is not installed."}
        return 200, {"ok": True, **self.drive_auth.cancel()}

    def save_gmail_setup(self, payload: dict) -> tuple[int, dict]:
        if bridger_setup is None:
            return 500, {"ok": False, "error": "bridger_setup.py is not installed."}
        res = bridger_setup.configure_gmail(
            email=str(payload.get("email") or ""),
            app_password=str(payload.get("app_password") or ""),
            bridge_dir=self.bridge_dir,
            to_email=str(payload.get("to_email") or ""),
            reply_mode=str(payload.get("reply_mode") or "").strip().lower(),
            verify=bool(payload.get("verify", True)),
        )
        if res.get("ok") and bool(payload.get("send_test", False)):
            code, send_res = self.send_to_gemini(
                {
                    "delivery": "email",
                    "subject_suffix": "Bridger Setup Test",
                    "message": "Your Bridger Gmail notification setup is working!",
                    "to_email": str(payload.get("to_email") or payload.get("email") or ""),
                }
            )
            res["test_email"] = send_res
            if code != 200:
                return code, {"ok": False, "error": send_res.get("error") or "Test email failed", **res}
        return (200 if res.get("ok") else 400), res

    def install_autostart_hooks(self, payload: dict | None = None) -> tuple[int, dict]:
        if isinstance(payload, dict) and "auto_restart_on_open" in payload and bridger_setup is not None:
            env_path = self.bridge_dir / ".env"
            val = "1" if bool(payload["auto_restart_on_open"]) else "0"
            bridger_setup.upsert_env_vars(env_path, {"BRIDGER_AUTO_RESTART_ON_OPEN": val}, example_path=self.bridge_dir / ".env.example")
        installer = self.bridge_dir / "install_autostart.sh"
        if not installer.is_file():
            return 404, {"ok": False, "error": f"install_autostart.sh not found at {installer}"}
        os.chmod(installer, 0o755)
        env = os.environ.copy()
        env["LOCAL_BRIDGE_DIR"] = str(self.bridge_dir)
        proc = subprocess.run([str(installer), "--install"], capture_output=True, text=True, env=env, timeout=20)
        out = "\n".join(x.strip() for x in (proc.stdout, proc.stderr) if x.strip())
        return (200 if proc.returncode == 0 else 500), {"ok": proc.returncode == 0, "detail": out}

    def restart_bridger_services(self) -> tuple[int, dict]:
        autostart = self.bridge_dir / "bridger_autostart.sh"
        if not autostart.is_file():
            return 404, {"ok": False, "error": f"bridger_autostart.sh not found at {autostart}"}
        os.chmod(autostart, 0o755)
        env = os.environ.copy()
        env["LOCAL_BRIDGE_DIR"] = str(self.bridge_dir)
        proc = subprocess.run([str(autostart), "--restart", "--verbose"], capture_output=True, text=True, env=env, timeout=20)
        out = "\n".join(x.strip() for x in (proc.stdout, proc.stderr) if x.strip())
        return (200 if proc.returncode == 0 else 500), {"ok": proc.returncode == 0, "detail": out}


SEND_TO_GEMINI_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Bridger — Send to Gemini</title>
  <style>
    :root { color-scheme: dark; --bg: #0f1117; --card: #171a23; --border: #272c3a; --text: #e8ecf4; --muted: #98a2b3; --accent: #4f8cff; }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); padding: 16px; }
    .card { max-width: 640px; margin: 0 auto; background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 18px; }
    h1 { font-size: 18px; margin: 0 0 4px; }
    .sub { color: var(--muted); font-size: 13px; margin: 0 0 16px; }
    label { display: block; font-size: 12px; color: var(--muted); margin: 12px 0 6px; }
    select, input, textarea, button { width: 100%; border-radius: 8px; border: 1px solid var(--border); background: #0f121a; color: var(--text); padding: 10px 12px; font-size: 14px; }
    textarea { min-height: 110px; resize: vertical; }
    .row { display: flex; gap: 8px; align-items: center; }
    .row > :first-child { flex: 1; }
    .btn-sm { width: auto; padding: 10px 12px; cursor: pointer; background: #1e2433; }
    .btn-primary { margin-top: 14px; background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }
    .btn-primary:disabled { opacity: 0.6; cursor: default; }
    .status { margin-top: 12px; font-size: 13px; min-height: 20px; color: var(--muted); }
    .status.ok { color: #5bd68a; }
    .status.err { color: #ff6b6b; }
  </style>
</head>
<body>
  <div class="card">
    <div class="row" style="justify-content:space-between;margin-bottom:12px;gap:8px;">
      <a href="/" style="flex:1;text-align:center;padding:8px;border-radius:8px;background:var(--accent);color:#fff;text-decoration:none;font-size:13px;font-weight:600;">Send to Gemini</a>
      <a href="/setup" style="flex:1;text-align:center;padding:8px;border-radius:8px;background:#1e2433;color:var(--text);text-decoration:none;font-size:13px;border:1px solid var(--border);">Setup &amp; Health</a>
    </div>
    <h1>Send to Gemini</h1>
    <p class="sub">Route messages to Global <code>[To-Gemini]</code> or any synced cloud chat.</p>

    <label for="target-chat">Target Chat</label>
    <div class="row">
      <select id="target-chat" name="chat">
        <option value="">Global [To-Gemini]</option>
      </select>
      <button type="button" id="refresh-chats" class="btn-sm" title="Refresh synced chats">Refresh</button>
    </div>

    <label for="delivery">Delivery Mode</label>
    <select id="delivery" name="delivery">
      <option value="auto">Auto (use .env REPLY_MODE)</option>
      <option value="both">Both (Drive + Gmail)</option>
      <option value="email">Gmail only</option>
      <option value="drive">Drive outbox only</option>
    </select>

    <label for="subject-suffix">Subject Suffix (optional)</label>
    <input id="subject-suffix" type="text" placeholder="Short title or summary" />

    <label for="message">Message</label>
    <textarea id="message" placeholder="Write a message or update for your cloud chat..."></textarea>

    <button type="button" id="send-btn" class="btn-primary">Send to Gemini</button>
    <div id="status" class="status"></div>
  </div>

  <script>
    const chatSelect = document.getElementById("target-chat");
    const refreshBtn = document.getElementById("refresh-chats");
    const deliverySelect = document.getElementById("delivery");
    const suffixInput = document.getElementById("subject-suffix");
    const msgInput = document.getElementById("message");
    const sendBtn = document.getElementById("send-btn");
    const statusEl = document.getElementById("status");

    async function loadChats() {
      const prev = chatSelect.value;
      try {
        const res = await fetch("/api/chats");
        const data = await res.json();
        chatSelect.innerHTML = "";
        const globalOpt = document.createElement("option");
        globalOpt.value = "";
        globalOpt.textContent = "Global [To-Gemini]";
        chatSelect.appendChild(globalOpt);
        for (const c of (data.chats || [])) {
          const opt = document.createElement("option");
          opt.value = c.slug;
          const modeTag = c.notify_mode ? ` (${c.notify_mode})` : "";
          opt.textContent = c.title && c.title !== c.slug ? `${c.title} [${c.slug}]${modeTag}` : `${c.slug}${modeTag}`;
          chatSelect.appendChild(opt);
        }
        if (prev && Array.from(chatSelect.options).some(o => o.value === prev)) {
          chatSelect.value = prev;
        }
      } catch (err) {
        statusEl.className = "status err";
        statusEl.textContent = "Failed to load chats: " + err;
      }
    }

    refreshBtn.addEventListener("click", loadChats);
    sendBtn.addEventListener("click", async () => {
      const message = msgInput.value.trim();
      if (!message) {
        statusEl.className = "status err";
        statusEl.textContent = "Please enter a message.";
        return;
      }
      sendBtn.disabled = true;
      statusEl.className = "status";
      statusEl.textContent = "Sending...";
      try {
        const res = await fetch("/api/send-to-gemini", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            chat: chatSelect.value,
            delivery: deliverySelect.value,
            subject_suffix: suffixInput.value.trim(),
            message,
          }),
        });
        const data = await res.json();
        if (data.ok) {
          statusEl.className = "status ok";
          statusEl.textContent = "Sent (" + (data.delivery_used || "ok") + "): " + ((data.record && data.record.subject) || "Delivered");
          msgInput.value = "";
        } else {
          statusEl.className = "status err";
          statusEl.textContent = "Error: " + (data.error || "Delivery failed");
        }
      } catch (err) {
        statusEl.className = "status err";
        statusEl.textContent = "Request failed: " + err;
      } finally {
        sendBtn.disabled = false;
      }
    });

    loadChats();
  </script>
</body>
</html>
"""


SETUP_WIZARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Bridger — Setup &amp; Health</title>
  <style>
    :root { color-scheme: dark; --bg: #0f1117; --card: #171a23; --panel: #11151f; --border: #272c3a; --text: #e8ecf4; --muted: #98a2b3; --accent: #4f8cff; --ok: #5bd68a; --warn: #f5b942; --err: #ff6b6b; }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); padding: 16px; line-height: 1.45; }
    .wrap { max-width: 720px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }
    .nav { display: flex; gap: 8px; }
    .nav a { flex: 1; text-align: center; padding: 9px; border-radius: 8px; text-decoration: none; font-size: 13px; font-weight: 600; border: 1px solid var(--border); background: #1e2433; color: var(--text); }
    .nav a.active { background: var(--accent); border-color: var(--accent); color: #fff; }
    h1 { font-size: 18px; margin: 0 0 4px; }
    h2 { font-size: 15px; margin: 0 0 8px; }
    .sub { color: var(--muted); font-size: 13px; margin: 0 0 10px; }
    .chk { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; padding: 8px 10px; border-radius: 8px; background: var(--panel); border: 1px solid var(--border); margin-top: 8px; font-size: 13px; }
    .badge { font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 99px; text-transform: uppercase; white-space: nowrap; }
    .badge.pass { background: rgba(91,214,138,.16); color: var(--ok); }
    .badge.warn { background: rgba(245,185,66,.16); color: var(--warn); }
    .badge.fail { background: rgba(255,107,107,.16); color: var(--err); }
    .detail { color: var(--muted); font-size: 12px; margin-top: 2px; word-break: break-word; }
    .hint { color: #ffd685; font-size: 12px; margin-top: 4px; }
    label { display: block; font-size: 12px; color: var(--muted); margin: 10px 0 5px; }
    select, input, textarea, button { width: 100%; border-radius: 8px; border: 1px solid var(--border); background: #0f121a; color: var(--text); padding: 10px 12px; font-size: 14px; }
    textarea { min-height: 82px; font-family: monospace; font-size: 12px; }
    .row { display: flex; gap: 8px; align-items: center; }
    .row > * { flex: 1; }
    .btn { margin-top: 10px; cursor: pointer; font-weight: 600; background: #1e2433; }
    .btn-primary { background: var(--accent); border-color: var(--accent); color: #fff; }
    .btn:disabled { opacity: 0.55; cursor: default; }
    .note { background: rgba(79,140,255,.1); border: 1px solid rgba(79,140,255,.35); border-radius: 8px; padding: 10px 12px; font-size: 12px; color: #cfe0ff; margin-top: 8px; }
    .warnbox { background: rgba(245,185,66,.1); border: 1px solid rgba(245,185,66,.35); border-radius: 8px; padding: 10px 12px; font-size: 12px; color: #ffe4ad; margin-top: 8px; }
    details { margin-top: 10px; background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }
    summary { cursor: pointer; font-size: 13px; font-weight: 600; }
    .status { margin-top: 8px; font-size: 13px; min-height: 18px; color: var(--muted); }
    .status.ok { color: var(--ok); }
    .status.err { color: var(--err); }
    a.oauth-link { display: block; margin-top: 8px; padding: 10px 12px; border-radius: 8px; background: var(--ok); color: #0b1911; text-align: center; text-decoration: none; font-weight: 700; font-size: 14px; }
    code { background: #0b0e14; padding: 1px 5px; border-radius: 4px; font-size: 12px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <div class="nav" style="margin-bottom:12px;">
        <a href="/">Send to Gemini</a>
        <a href="/setup" class="active">Setup &amp; Health</a>
      </div>
      <h1>Bridger Guided Setup</h1>
      <p class="sub">Check local status, connect Google Drive (<code>rclone</code>), configure Gmail wake-up notifications, and copy your Cloud AI prompt.</p>
      <div class="row">
        <button type="button" id="refresh-btn" class="btn">Refresh Status</button>
        <button type="button" id="doctor-btn" class="btn btn-primary">Run Full Doctor Check</button>
      </div>
      <div id="checks-list"></div>
      <div id="doctor-msg" class="status"></div>
    </div>

    <div class="card">
      <h2>1. Default CLI &amp; Reply Mode</h2>
      <label for="agent-bin">Local Agentic CLI (<code>AGENT_BIN</code>)</label>
      <select id="agent-bin">
        <option value="agy">Antigravity / AntiGem UI (agy)</option>
        <option value="claude">Claude Code (claude)</option>
        <option value="codex">Codex CLI (codex)</option>
        <option value="opencode">OpenCode (opencode)</option>
      </select>
      <label for="reply-mode">Reply Mode (<code>REPLY_MODE</code>)</label>
      <select id="reply-mode">
        <option value="email">Email (Recommended — fastest 1-line Gmail wake-up ping)</option>
        <option value="both">Both (Gmail wake-up ping + Drive outbox)</option>
        <option value="drive">Drive only (Zero Gmail setup fallback)</option>
      </select>
      <label for="email-format">Email Format</label>
      <select id="email-format">
        <option value="minimal">Minimal (1-line Drive pointer — lowest token usage)</option>
        <option value="verbose">Verbose (25-line output preview)</option>
      </select>
      <button type="button" id="save-cfg-btn" class="btn btn-primary">Save Preferences</button>
      <div id="cfg-msg" class="status"></div>
    </div>

    <div class="card">
      <h2>2. Connect Google Drive (<code>rclone gdrive:</code>)</h2>
      <div class="note">
        <strong>Note for AntiGem users:</strong> AntiGem's Marketplace <em>Google Drive</em> plugin is separate from Bridger. Bridger's background watcher uses <code>rclone</code> so your phone works even when the chat tab is closed.
      </div>
      <div class="warnbox">
        <strong>What to expect on Google's screen:</strong><br/>
        • If Google says <em>"rclone already has some access"</em>, that's normal if you used rclone before (tap <strong>Continue</strong>, or manage access at <code>myaccount.google.com/connections</code>).<br/>
        • If using your own Cloud project, Google may say <em>"Google hasn't verified this app"</em> — tap <strong>Continue</strong>.
      </div>
      <button type="button" id="drive-start-btn" class="btn btn-primary">Start Google Drive Sign-In</button>
      <div id="drive-auth-box"></div>

      <details>
        <summary>Got <code>Error 403: rate_limit_exceeded</code>? Use your own Google Cloud Client ID</summary>
        <p class="sub" style="margin-top:8px;">
          <code>rclone</code>'s shared Google app occasionally hits Google's global sign-in limit (switching Gmail accounts will not bypass it). Create a free <strong>Desktop app</strong> OAuth Client in Google Cloud Console:
          <br/>1. Enable <strong>Google Drive API</strong> (<code>console.cloud.google.com/apis/library/drive.googleapis.com</code>)
          <br/>2. Set up <strong>Google Auth Platform</strong> (External) &amp; add your Gmail under <strong>Audience → Test users</strong>
          <br/>3. Create a <strong>Desktop app</strong> client (<code>console.cloud.google.com/auth/clients</code>) and paste the credentials or downloaded JSON below:
        </p>
        <label for="oauth-cid">Client ID</label>
        <input id="oauth-cid" type="text" placeholder="1234567890-xxx.apps.googleusercontent.com" />
        <label for="oauth-csec">Client Secret</label>
        <input id="oauth-csec" type="password" placeholder="GOCSPX-..." />
        <label for="oauth-json">Or paste downloaded Google Cloud OAuth JSON</label>
        <textarea id="oauth-json" placeholder='{"installed":{"client_id":"...","client_secret":"..."}}'></textarea>
        <button type="button" id="drive-custom-btn" class="btn">Connect Drive with Personal Client ID</button>
      </details>
      <div id="drive-msg" class="status"></div>
    </div>

    <div class="card">
      <h2>3. Gmail Wake-Up Notifications (Recommended)</h2>
      <p class="sub">
        1. Ensure <strong>2-Step Verification</strong> is on in your Google Account.<br/>
        2. Open <code>https://myaccount.google.com/apppasswords</code> and create an App Password named <strong>Bridger</strong>.<br/>
        3. Enter your Gmail and 16-character App Password below:
      </p>
      <label for="gmail-addr">Gmail Address</label>
      <input id="gmail-addr" type="email" placeholder="you@gmail.com" />
      <label for="gmail-pass">16-Character Google App Password</label>
      <input id="gmail-pass" type="password" placeholder="xxxx xxxx xxxx xxxx" />
      <label class="row" style="gap:8px;margin-top:10px;color:var(--text);">
        <input id="gmail-send-test" type="checkbox" style="width:auto;" />
        <span>Also send a real 1-line test email to my inbox</span>
      </label>
      <button type="button" id="gmail-save-btn" class="btn btn-primary">Save &amp; Verify Gmail Login</button>
      <div id="gmail-msg" class="status"></div>
    </div>

    <div class="card">
      <h2>4. Autostart &amp; Cloud AI Setup Prompt</h2>
      <label class="row" style="gap:8px;margin:4px 0 10px;color:var(--text);">
        <input id="auto-restart-open" type="checkbox" checked style="width:auto;" />
        <span>Auto-restart Bridger when AntiGem opens or reopens</span>
      </label>
      <div class="row" style="gap:8px;flex-wrap:wrap;">
        <button type="button" id="autostart-btn" class="btn">Install / Repair Autostart &amp; Watcher</button>
        <button type="button" id="restart-bridger-btn" class="btn">Restart Bridger Now</button>
      </div>
      <div id="autostart-msg" class="status"></div>
      <label for="cloud-prompt">Paste this into Gemini, Claude, or ChatGPT (same Google account)</label>
      <textarea id="cloud-prompt" readonly></textarea>
      <button type="button" id="copy-prompt-btn" class="btn">Copy Cloud Setup Prompt</button>
      <div id="copy-msg" class="status"></div>
    </div>
  </div>

  <script>
    const checksEl = document.getElementById("checks-list");
    const doctorMsg = document.getElementById("doctor-msg");
    const agentSel = document.getElementById("agent-bin");
    const replySel = document.getElementById("reply-mode");
    const fmtSel = document.getElementById("email-format");
    const cfgMsg = document.getElementById("cfg-msg");
    const driveBox = document.getElementById("drive-auth-box");
    const driveMsg = document.getElementById("drive-msg");
    const gmailAddr = document.getElementById("gmail-addr");
    const gmailPass = document.getElementById("gmail-pass");
    const gmailSendTest = document.getElementById("gmail-send-test");
    const gmailMsg = document.getElementById("gmail-msg");
    const autoRestartOpen = document.getElementById("auto-restart-open");
    const autostartMsg = document.getElementById("autostart-msg");
    const cloudPromptEl = document.getElementById("cloud-prompt");
    const copyMsg = document.getElementById("copy-msg");
    let drivePollTimer = null;

    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
    }

    async function loadStatus(fresh = false) {
      doctorMsg.className = "status";
      doctorMsg.textContent = fresh ? "Running full live checks (Drive + Gmail SMTP)..." : "Loading status...";
      try {
        const res = await fetch("/api/setup/status" + (fresh ? "?fresh=1" : ""));
        const data = await res.json();
        if (!data.ok) {
          doctorMsg.className = "status err";
          doctorMsg.textContent = data.error || "Failed to load status.";
          return;
        }
        const cfg = data.config || {};
        if (cfg.agent_bin) agentSel.value = cfg.agent_bin;
        if (cfg.reply_mode) replySel.value = cfg.reply_mode;
        if (cfg.email_format) fmtSel.value = cfg.email_format;
        if (cfg.gmail_address && !gmailAddr.value) gmailAddr.value = cfg.gmail_address;
        if (typeof cfg.auto_restart_on_open === "boolean") autoRestartOpen.checked = cfg.auto_restart_on_open;
        if (data.cloud_prompts) cloudPromptEl.value = data.cloud_prompts.github;

        checksEl.innerHTML = (data.checks || []).map(c => `
          <div class="chk">
            <div>
              <div><strong>${esc(c.label)}</strong></div>
              <div class="detail">${esc(c.detail)}</div>
              ${c.fix_hint ? `<div class="hint">Fix: ${esc(c.fix_hint)}</div>` : ""}
            </div>
            <span class="badge ${esc(c.status)}">${esc(c.status)}</span>
          </div>
        `).join("");

        doctorMsg.className = data.ready_for_cloud ? "status ok" : "status";
        doctorMsg.textContent = data.ready_for_cloud
          ? "Ready! Paste the Cloud Setup Prompt in Step 4 into Gemini, Claude, or ChatGPT."
          : "Complete any WARN/FAIL items below, then run Full Doctor Check.";
      } catch (err) {
        doctorMsg.className = "status err";
        doctorMsg.textContent = "Request failed: " + err;
      }
    }

    document.getElementById("refresh-btn").addEventListener("click", () => loadStatus(false));
    document.getElementById("doctor-btn").addEventListener("click", () => loadStatus(true));

    document.getElementById("save-cfg-btn").addEventListener("click", async () => {
      cfgMsg.className = "status";
      cfgMsg.textContent = "Saving...";
      try {
        const res = await fetch("/api/setup/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            agent_bin: agentSel.value,
            reply_mode: replySel.value,
            email_format: fmtSel.value,
          }),
        });
        const data = await res.json();
        cfgMsg.className = data.ok ? "status ok" : "status err";
        cfgMsg.textContent = data.ok ? "Preferences saved to .env." : (data.error || "Save failed.");
        if (data.ok) loadStatus(false);
      } catch (err) {
        cfgMsg.className = "status err";
        cfgMsg.textContent = "Request failed: " + err;
      }
    });

    async function startDriveAuth(custom) {
      driveMsg.className = "status";
      driveMsg.textContent = "Starting rclone authorization...";
      driveBox.innerHTML = "";
      if (drivePollTimer) clearInterval(drivePollTimer);
      const body = custom ? {
        client_id: document.getElementById("oauth-cid").value.trim(),
        client_secret: document.getElementById("oauth-csec").value.trim(),
        client_json: document.getElementById("oauth-json").value.trim(),
      } : {};
      try {
        const res = await fetch("/api/setup/drive/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const data = await res.json();
        if (!data.ok) {
          driveMsg.className = "status err";
          driveMsg.textContent = data.error || "Could not start Drive auth.";
          return;
        }
        renderDriveState(data);
        drivePollTimer = setInterval(pollDriveAuth, 1500);
      } catch (err) {
        driveMsg.className = "status err";
        driveMsg.textContent = "Request failed: " + err;
      }
    }

    function renderDriveState(s) {
      if (s.auth_url && s.status !== "done") {
        driveBox.innerHTML = `<a class="oauth-link" href="${esc(s.auth_url)}" target="_blank" rel="noopener">Open Google Drive Sign-In</a>`;
      }
      if (s.status === "waiting_auth") {
        driveMsg.className = "status";
        driveMsg.textContent = "Waiting for you to approve Google Drive access in the browser...";
      } else if (s.status === "creating_folders") {
        driveMsg.className = "status";
        driveMsg.textContent = "Token received! Creating AntiGem_Bridge folders on Google Drive...";
      } else if (s.status === "done") {
        driveBox.innerHTML = "";
        driveMsg.className = "status ok";
        driveMsg.textContent = "Google Drive connected and AntiGem_Bridge folders created!";
        if (drivePollTimer) { clearInterval(drivePollTimer); drivePollTimer = null; }
        loadStatus(true);
      } else if (s.status === "error") {
        driveMsg.className = "status err";
        driveMsg.textContent = "Drive auth error: " + (s.error || "Unknown error");
        if (drivePollTimer) { clearInterval(drivePollTimer); drivePollTimer = null; }
      }
    }

    async function pollDriveAuth() {
      try {
        const res = await fetch("/api/setup/drive/status");
        const data = await res.json();
        if (data.ok) renderDriveState(data);
      } catch (_) {}
    }

    document.getElementById("drive-start-btn").addEventListener("click", () => startDriveAuth(false));
    document.getElementById("drive-custom-btn").addEventListener("click", () => startDriveAuth(true));

    document.getElementById("gmail-save-btn").addEventListener("click", async () => {
      gmailMsg.className = "status";
      gmailMsg.textContent = "Saving and testing Gmail SMTP login...";
      try {
        const res = await fetch("/api/setup/gmail", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            email: gmailAddr.value.trim(),
            app_password: gmailPass.value.trim(),
            reply_mode: replySel.value,
            verify: true,
            send_test: gmailSendTest.checked,
          }),
        });
        const data = await res.json();
        if (data.ok) {
          gmailMsg.className = "status ok";
          gmailMsg.textContent = gmailSendTest.checked
            ? "Gmail verified and test email sent!"
            : "Gmail SMTP login verified!";
          gmailPass.value = "";
          loadStatus(false);
        } else {
          gmailMsg.className = "status err";
          gmailMsg.textContent = data.error || "Gmail verification failed.";
        }
      } catch (err) {
        gmailMsg.className = "status err";
        gmailMsg.textContent = "Request failed: " + err;
      }
    });

    autoRestartOpen.addEventListener("change", async () => {
      autostartMsg.className = "status";
      autostartMsg.textContent = "Saving auto-restart preference...";
      try {
        const res = await fetch("/api/setup/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ auto_restart_on_open: autoRestartOpen.checked }),
        });
        const data = await res.json();
        autostartMsg.className = data.ok ? "status ok" : "status err";
        autostartMsg.textContent = data.ok
          ? (autoRestartOpen.checked ? "Auto-restart on AntiGem open enabled." : "Auto-restart on AntiGem open disabled.")
          : (data.error || "Failed to save.");
      } catch (err) {
        autostartMsg.className = "status err";
        autostartMsg.textContent = "Request failed: " + err;
      }
    });

    document.getElementById("restart-bridger-btn").addEventListener("click", async () => {
      autostartMsg.className = "status";
      autostartMsg.textContent = "Restarting Bridger watcher...";
      try {
        const res = await fetch("/api/setup/restart", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        const data = await res.json();
        autostartMsg.className = data.ok ? "status ok" : "status err";
        autostartMsg.textContent = data.ok ? "Bridger watcher restarted!" : (data.error || "Restart failed.");
        loadStatus(false);
      } catch (err) {
        autostartMsg.className = "status err";
        autostartMsg.textContent = "Request failed: " + err;
      }
    });

    document.getElementById("autostart-btn").addEventListener("click", async () => {
      autostartMsg.className = "status";
      autostartMsg.textContent = "Installing autostart hooks...";
      try {
        const res = await fetch("/api/setup/autostart", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ auto_restart_on_open: autoRestartOpen.checked }),
        });
        const data = await res.json();
        autostartMsg.className = data.ok ? "status ok" : "status err";
        autostartMsg.textContent = data.ok ? "Autostart hooks installed!" : (data.error || "Failed.");
        loadStatus(false);
      } catch (err) {
        autostartMsg.className = "status err";
        autostartMsg.textContent = "Request failed: " + err;
      }
    });

    document.getElementById("copy-prompt-btn").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(cloudPromptEl.value);
        copyMsg.className = "status ok";
        copyMsg.textContent = "Copied! Paste it into Gemini, Claude, or ChatGPT.";
      } catch (_) {
        cloudPromptEl.select();
        document.execCommand("copy");
        copyMsg.className = "status ok";
        copyMsg.textContent = "Selected/copied prompt.";
      }
    });

    loadStatus(false);
  </script>
</body>
</html>
"""


def make_handler(backend: BridgerBackend) -> type[BaseHTTPRequestHandler]:
    class BridgerRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            sys.stderr.write(f"[bridger_ui_server] {self.address_string()} - {format % args}\n")

        def _send_html(self, status: int, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_json(self, status: int, body: dict) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> tuple[dict | None, str | None]:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                return None, "Invalid Content-Length header"
            if length <= 0 or length > 2 * 1024 * 1024:
                return None, "Request body empty or too large"
            raw = self.rfile.read(length)
            try:
                obj = json.loads(raw.decode("utf-8"))
            except ValueError as exc:
                return None, f"Invalid JSON: {exc}"
            if not isinstance(obj, dict):
                return None, "JSON body must be an object"
            return obj, None

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            fresh = (qs.get("fresh", ["0"])[0] == "1")

            try:
                if path in ("/", "/index.html"):
                    self._send_html(200, SEND_TO_GEMINI_HTML)
                    return

                if path == "/setup":
                    self._send_html(200, SETUP_WIZARD_HTML)
                    return

                if path == "/api/setup/status":
                    verify_smtp = qs.get("fresh", ["0"])[0] == "1" or qs.get("verify_smtp", ["0"])[0] == "1"
                    code, data = backend.get_setup_status(fresh=fresh, verify_smtp=verify_smtp)
                    self._send_json(code, data)
                    return

                if path == "/api/setup/drive/status":
                    code, data = backend.get_drive_auth_status()
                    self._send_json(code, data)
                    return

                if path == "/api/mcp-profile":
                    script = self.server.backend.bridge_dir / "bridger_mcp_profile.py" if hasattr(self.server, "backend") else (backend.bridge_dir / "bridger_mcp_profile.py")
                    probe = qs.get("audit", ["0"])[0] == "1"
                    cmd_arg = "audit" if probe else "status"
                    if not script.is_file():
                        self._send_json(404, {"ok": False, "error": "bridger_mcp_profile.py not installed"})
                        return
                    proc = subprocess.run([sys.executable, str(script), "--json", cmd_arg], capture_output=True, text=True, timeout=20)
                    try:
                        data = json.loads(proc.stdout or "{}")
                    except ValueError:
                        data = {"ok": False, "error": proc.stderr or proc.stdout or "Invalid output"}
                    self._send_json(200 if data.get("ok") else 500, data)
                    return

                if path == "/api/chats":
                    self._send_json(200, backend.get_chats())
                    return

                if path == "/api/harness/state":
                    project = qs.get("project", [""])[0]
                    self._send_json(200, backend.get_harness_state(project=project))
                    return

                if path == "/api/health":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "service": "bridger_ui_server",
                            "version": "2.6.0",
                            "pid": os.getpid(),
                            "time_utc": _utc_iso(),
                        },
                    )
                    return

                if path == "/api/status":
                    self._send_json(200, backend.get_status(fresh=fresh))
                    return

                if path == "/api/messages":
                    chat = qs.get("chat", [""])[0]
                    limit = int(qs.get("limit", ["120"])[0] or 120)
                    self._send_json(200, backend.get_messages(chat=chat, limit=limit))
                    return

                if path == "/api/harness":
                    mode = qs.get("mode", ["all"])[0]
                    status = qs.get("status", ["all"])[0]
                    q = qs.get("q", [""])[0]
                    limit = int(qs.get("limit", ["120"])[0] or 120)
                    self._send_json(
                        200,
                        backend.get_harness(mode=mode, status=status, query=q, limit=limit, fresh=fresh),
                    )
                    return

                if path == "/api/agent-chats":
                    scope = qs.get("scope", ["bridge"])[0]
                    agent = qs.get("agent", ["all"])[0]
                    q = qs.get("q", [""])[0]
                    self._send_json(
                        200,
                        backend.get_agent_chats(scope=scope, agent=agent, query=q, fresh=fresh),
                    )
                    return

                if path.startswith("/api/agent-chats/"):
                    thread_id = urllib.parse.unquote(path[len("/api/agent-chats/") :])
                    code, data = backend.get_agent_chat_detail(thread_id, fresh=fresh)
                    self._send_json(code, data)
                    return

                if path.startswith("/api/task-log/"):
                    conv_id = urllib.parse.unquote(path[len("/api/task-log/") :]).strip("/")
                    if not conv_id or "/" in conv_id or "\\" in conv_id or ".." in conv_id:
                        self._send_json(400, {"ok": False, "error": "Invalid conversation id"})
                        return
                    tail_n = max(10, min(500, int(qs.get("tail", ["80"])[0] or 80)))
                    brain_root = Path(os.path.expanduser(os.environ.get("ANTIGEM_BRAIN_ROOT", "~/.gemini/antigravity-cli/brain")))
                    tasks_dir = brain_root / conv_id / ".system_generated" / "tasks"
                    if not tasks_dir.is_dir():
                        self._send_json(200, {"ok": True, "conv_id": conv_id, "active": False, "task_file": "", "lines": []})
                        return
                    logs = sorted(tasks_dir.glob("*.log"), key=lambda f: f.stat().st_mtime, reverse=True)
                    if not logs:
                        self._send_json(200, {"ok": True, "conv_id": conv_id, "active": False, "task_file": "", "lines": []})
                        return
                    latest = logs[0]
                    raw_lines = latest.read_text(encoding="utf-8", errors="replace").splitlines()
                    tail_lines = raw_lines[-tail_n:]
                    is_active = (time.time() - latest.stat().st_mtime) <= 15.0 and not any("Command exited with code" in ln for ln in tail_lines[-10:])
                    self._send_json(200, {"ok": True, "conv_id": conv_id, "active": is_active, "task_file": latest.name, "lines": tail_lines})
                    return

                self._send_json(404, {"ok": False, "error": f"Not found: {path}"})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            try:
                if path == "/api/watcher/start":
                    code, data = backend.start_watcher()
                    self._send_json(code, data)
                    return

                if path.startswith("/api/agent-chats/") and path.endswith("/open"):
                    thread_id = urllib.parse.unquote(path[len("/api/agent-chats/") : -len("/open")])
                    code, data = backend.open_agent_chat(thread_id)
                    self._send_json(code, data)
                    return

                payload, err = self._read_json_body()
                if err or payload is None:
                    self._send_json(400, {"ok": False, "error": err or "Bad request"})
                    return

                if path == "/api/send-to-gemini":
                    code, data = backend.send_to_gemini(payload)
                    self._send_json(code, data)
                    return

                if path == "/api/setup/config":
                    code, data = backend.update_setup_config(payload)
                    self._send_json(code, data)
                    return

                if path == "/api/setup/drive/start":
                    code, data = backend.start_drive_auth(payload)
                    self._send_json(code, data)
                    return

                if path == "/api/setup/drive/cancel":
                    code, data = backend.cancel_drive_auth()
                    self._send_json(code, data)
                    return

                if path == "/api/setup/gmail":
                    code, data = backend.save_gmail_setup(payload)
                    self._send_json(code, data)
                    return

                if path == "/api/setup/autostart":
                    code, data = backend.install_autostart_hooks(payload)
                    self._send_json(code, data)
                    return

                if path == "/api/setup/restart":
                    code, data = backend.restart_bridger_services()
                    self._send_json(code, data)
                    return

                if path == "/api/mcp-profile":
                    script = backend.bridge_dir / "bridger_mcp_profile.py"
                    if not script.is_file():
                        self._send_json(404, {"ok": False, "error": "bridger_mcp_profile.py not installed"})
                        return
                    profile = str(payload.get("profile") or "").strip().lower()
                    server = str(payload.get("server") or "").strip()
                    if profile in ("lean", "full"):
                        cmd = [sys.executable, str(script), "--json", "set", profile]
                    elif server and "enabled" in payload:
                        subcmd = "enable" if bool(payload.get("enabled")) else "disable"
                        cmd = [sys.executable, str(script), "--json", subcmd, server]
                    else:
                        self._send_json(400, {"ok": False, "error": "Provide profile ('lean'|'full') or server+enabled."})
                        return
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
                    try:
                        data = json.loads(proc.stdout or "{}")
                    except ValueError:
                        data = {"ok": False, "error": proc.stderr or proc.stdout or "Profile update failed"}
                    self._send_json(200 if data.get("ok") else 400, data)
                    return

                if path == "/api/harness/rollback":
                    code, data = backend.rollback_harness_checkpoint(payload)
                    self._send_json(code, data)
                    return

                if path.startswith("/api/agent-chats/") and path.endswith("/send"):
                    thread_id = urllib.parse.unquote(path[len("/api/agent-chats/") : -len("/send")])
                    code, data = backend.send_to_agent_chat(thread_id, payload)
                    self._send_json(code, data)
                    return

                if path.startswith("/api/agent-chats/") and path.endswith("/queue-followup"):
                    thread_id = urllib.parse.unquote(path[len("/api/agent-chats/") : -len("/queue-followup")])
                    code, data = backend.queue_agent_followup(thread_id, payload)
                    self._send_json(code, data)
                    return

                self._send_json(404, {"ok": False, "error": f"Not found: {path}"})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})

    return BridgerRequestHandler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Local HTTP API server for the Bridger Mini App.")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--bridge-dir", default=os.environ.get("LOCAL_BRIDGE_DIR") or bridge_log.DEFAULT_BRIDGE_DIR)
    parser.add_argument("--mcp-config", default=os.environ.get("ANTIGEM_MCP_CONFIG") or DEFAULT_MCP_CONFIG)
    parser.add_argument("--projects-root", default=os.environ.get("ANTIGEM_PROJECTS_ROOT") or DEFAULT_PROJECTS_ROOT)
    parser.add_argument("--remote", default=os.environ.get("RCLONE_REMOTE") or "gdrive")
    parser.add_argument("--drive-dir", default=os.environ.get("DRIVE_BRIDGE_DIR", "AntiGem_Bridge"))
    return parser.parse_args(argv)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    backend = BridgerBackend(
        bridge_dir=Path(os.path.expanduser(args.bridge_dir)),
        mcp_config_path=Path(os.path.expanduser(args.mcp_config)),
        projects_root=Path(os.path.expanduser(args.projects_root)),
        rclone_remote=args.remote,
        drive_bridge_dir=args.drive_dir,
    )
    server = ReusableThreadingHTTPServer((args.host, args.port), make_handler(backend))
    sys.stderr.write(f"[bridger_ui_server] Listening on http://{args.host}:{args.port} (bridge_dir={backend.bridge_dir})\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
