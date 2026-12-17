#!/usr/bin/env python3
"""Zero-token UI activity logger for AntiGem Bridger runs.

Flashes live status on the Jarvis card (jarvis_status), appends timestamped
execution entries to a pinned AntiGem Note titled 'Gemini Harness Log'
(notes_mcp), and mirrors runs with 0 LLM tokens into AntiGem's On-device chat
store (/data/user/0/ai.antigem/files/local_chats/) named after the Gemini chat,
with nested subagent/command child chats per run.

Best-effort: never fails the parent task if the local MCP bridge is unreachable.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

MCP_CONFIG = Path.home() / ".gemini" / "config" / "mcp_config.json"
NOTE_TITLE = "Gemini Harness Log"


def load_headers(server_key: str) -> tuple[str, dict]:
    cfg = json.loads(MCP_CONFIG.read_text(encoding="utf-8"))
    servers = cfg.get("mcpServers", cfg)
    entry = servers.get(server_key) or {}
    url = entry.get("serverUrl") or entry.get("url")
    headers = dict(entry.get("headers") or {})
    if not url:
        short = "jarvis" if "jarvis" in server_key else "notes"
        url = f"http://127.0.0.1:8767/{short}"
    headers.setdefault("Content-Type", "application/json")
    headers.setdefault("Accept", "application/json, text/event-stream")
    return url, headers


def _post_json(url: str, headers: dict, payload: dict) -> tuple[dict, str | None]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        raw = resp.read().decode("utf-8", errors="replace").strip()
    if not raw:
        return {}, sid
    if raw.startswith("data:") or "\ndata:" in raw:
        for line in reversed(raw.splitlines()):
            if line.startswith("data:"):
                try:
                    return json.loads(line[5:].strip()), sid
                except Exception:
                    pass
    try:
        return json.loads(raw), sid
    except Exception:
        return {"raw": raw}, sid


def mcp_call(server_key: str, tool: str, arguments: dict) -> dict:
    url, headers = load_headers(server_key)
    _, sid = _post_json(
        url,
        headers,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "antigem-ui-logger", "version": "1.0"},
            },
        },
    )
    if sid:
        headers["Mcp-Session-Id"] = sid
    try:
        _post_json(url, headers, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
    except Exception:
        pass
    res, _ = _post_json(
        url,
        headers,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
    )
    return res


def extract_json_text(res: dict) -> dict:
    content = (res.get("result") or {}).get("content") or []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            try:
                return json.loads(item["text"])
            except Exception:
                return {"text": item["text"]}
    return {}


def short_task_label(task: str) -> str:
    stem = Path(task).stem
    return stem[:28] + ("…" if len(stem) > 28 else "")


def truncate(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…[truncated]"


def cmd_start(args: argparse.Namespace) -> int:
    label = short_task_label(args.task)
    try:
        mcp_call("jarvis_mcp", "jarvis_status", {"text": f"Gemini {args.mode}: {label}"})
    except Exception as e:
        print(f"[ui_activity_logger] jarvis_status warning: {e}", file=sys.stderr)
    return 0


MODE_CHAT_TAGS = {
    "harness": "Harness",
    "bash": "Bash",
    "mcp": "MCP",
    "bundle": "Bundle",
    "agent": "Agent",
    "swarm": "Swarm",
}


def _encode_claude_project_dir(cwd: str) -> str:
    clean = os.path.abspath(os.path.expanduser(cwd or str(Path.home())))
    return re.sub(r"[^A-Za-z0-9-]", "-", clean)


def _canonical_project_label(project: str, cwd: str) -> str:
    clean = (project or "").strip()
    if clean.lower().startswith("gemini bridge - "):
        clean = clean[len("gemini bridge - "):].strip()
    return clean or Path(cwd).name or "Bridger"


def _sanitize_id(raw: str, fallback: str = "default") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", (raw or "").strip()).strip("_.-")
    return cleaned[:96] or fallback


def _humanize_slug(slug: str) -> str:
    words = [w for w in re.split(r"[-_\s]+", (slug or "").strip()) if w]
    if not words:
        return ""
    return " ".join(w.capitalize() if w.islower() else w for w in words)


def _resolve_chats_registry_dir() -> Path:
    override = os.environ.get("BRIDGER_CHATS_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override))
    return Path.home() / ".antigem_bridge" / "chats"


def _resolve_local_chats_dir() -> Path:
    override = os.environ.get("BRIDGER_LOCAL_CHATS_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override))
    for candidate in (
        Path("/data/user/0/ai.antigem/files/local_chats"),
        Path("/data/data/ai.antigem/files/local_chats"),
    ):
        if candidate.is_dir() or candidate.parent.is_dir():
            return candidate
    home = Path.home()
    if home.name == "home" and (home.parent / "local_chats").is_dir():
        return home.parent / "local_chats"
    return home / ".antigem_bridge" / "local_chats"


def resolve_gemini_chat_identity(
    chat_slug: str = "",
    chat_title: str = "",
    project: str = "",
    cwd: str = "",
) -> tuple[str, str]:
    """Return (safe_slug, human_title) for a Gemini chat or fallback project."""
    slug = (chat_slug or "").strip()
    title = (chat_title or "").strip()

    if slug and not title:
        chat_meta_path = _resolve_chats_registry_dir() / f"{slug}.json"
        if chat_meta_path.is_file():
            try:
                meta = json.loads(chat_meta_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(meta, dict):
                    for key in ("title", "chat_title", "name"):
                        val = str(meta.get(key) or "").strip()
                        if val:
                            title = val
                            break
            except Exception:
                pass
        if not title:
            title = _humanize_slug(slug)

    if not title:
        title = _canonical_project_label(project, cwd)
    if not slug:
        slug = _sanitize_id(title.lower(), fallback="bridger")
    else:
        slug = _sanitize_id(slug, fallback="bridger")
    return slug, title


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _format_run_labels(task: str, mode: str, agent: str = "") -> tuple[str, str, str]:
    mode_key = (mode or "run").strip().lower()
    mode_label = MODE_CHAT_TAGS.get(mode_key, mode_key.capitalize())
    clean_agent = (agent or "").strip()
    if clean_agent and clean_agent.lower() not in ("none", "local", "bash", "mcp"):
        role_prefix = f"{mode_label} ({clean_agent})"
        type_name = f"{mode_key}:{clean_agent}"
    else:
        role_prefix = mode_label
        type_name = mode_key
    stem = Path(task).stem
    short_stem = re.sub(r"^task_", "", stem)
    subagent_role = f"{role_prefix}: {short_stem}"
    return role_prefix, subagent_role, type_name


def mirror_to_local_chat(
    task: str,
    mode: str,
    exit_code: str,
    inp: str,
    out: str,
    project: str = "",
    workdir: str = "",
    chat_slug: str = "",
    chat_title: str = "",
    agent: str = "",
    full_inp: str | None = None,
    full_out: str | None = None,
) -> tuple[str | None, str | None]:
    """Mirror a Bridger run into AntiGem's On-device chat store (local_chats/*.json).

    Writes:
      1. One persistent parent LocalChat named after the Gemini chat
         (id = bridger_chat_<slug>).
      2. One nested read-only child LocalChat per command/task/subagent run
         (parentConversationId = bridger_chat_<slug>) so AntiGem renders a
         fork/subagent tree under the Gemini chat.
    """
    enabled = os.environ.get("BRIDGER_MIRROR_ZERO_TOKEN_CHATS", "1").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        return None, None

    cwd = os.path.abspath(os.path.expanduser(workdir or str(Path.home())))
    safe_slug, resolved_title = resolve_gemini_chat_identity(
        chat_slug=chat_slug,
        chat_title=chat_title,
        project=project,
        cwd=cwd,
    )
    local_dir = _resolve_local_chats_dir()
    local_dir.mkdir(parents=True, exist_ok=True)

    now_ms = int(time.time() * 1000)
    status_ok = str(exit_code) == "0"
    status_word = "OK" if status_ok else f"exit {exit_code}"
    role_prefix, subagent_role, subagent_type = _format_run_labels(task, mode, agent)
    proj_label = _canonical_project_label(project, cwd)
    stem = Path(task).stem

    # 1. Parent On-device chat (1 per Gemini chat)
    parent_id = f"bridger_chat_{safe_slug}"
    parent_path = local_dir / f"{parent_id}.json"
    parent_doc: dict = {}
    if parent_path.is_file():
        try:
            loaded = json.loads(parent_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                parent_doc = loaded
        except Exception:
            parent_doc = {}

    subagent_on = os.environ.get("BRIDGER_LOCAL_SUBAGENT_CHATS", "0").strip().lower() not in ("0", "false", "no", "off")
    p_inp = inp if subagent_on else (full_inp if full_inp is not None else inp)
    p_out = out if subagent_on else (full_out if full_out is not None else out)
    parent_messages = list(parent_doc.get("messages") or [])
    parent_user_parts = [f"**{subagent_role}** (`{proj_label}`)"]
    if p_inp:
        parent_user_parts.append(f"\n```\n{p_inp}\n```")
    parent_asst_parts = [f"**Status:** `{status_word}` (`mode={mode}`, `task={task}`)"]
    if p_out:
        parent_asst_parts.append(f"\n```\n{p_out}\n```")
    else:
        parent_asst_parts.append("\n_(no stdout/stderr output)_")

    parent_messages.extend(
        [
            {
                "id": f"msg_u_{uuid.uuid4().hex[:12]}",
                "role": "user",
                "content": "\n".join(parent_user_parts),
                "thought": None,
                "images": [],
                "createdAt": now_ms,
                "totalTokens": 0,
                "outputTokens": 0,
                "durationMs": 0,
                "modelId": None,
                "error": False,
            },
            {
                "id": f"msg_a_{uuid.uuid4().hex[:12]}",
                "role": "assistant",
                "content": "\n".join(parent_asst_parts),
                "thought": None,
                "images": [],
                "createdAt": now_ms + 1,
                "totalTokens": 0,
                "outputTokens": 0,
                "durationMs": 0,
                "modelId": "bridger-zero-token",
                "error": not status_ok,
            },
        ]
    )

    parent_payload = {
        "id": parent_id,
        "title": resolved_title,
        "modelId": str(parent_doc.get("modelId") or "bridger-zero-token"),
        "createdAt": int(parent_doc.get("createdAt") or now_ms),
        "updatedAt": now_ms + 1,
        "archived": bool(parent_doc.get("archived", False)),
        "messages": parent_messages,
        "lastTokens": int(parent_doc.get("lastTokens") or 0),
    }
    _atomic_write_json(parent_path, parent_payload)

    # 2. Nested child subagent/command chat under the Gemini chat parent
    child_path_str: str | None = None
    subagent_enabled = os.environ.get("BRIDGER_LOCAL_SUBAGENT_CHATS", "0").strip().lower()
    if subagent_enabled not in ("0", "false", "no", "off"):
        safe_stem = _sanitize_id(stem, fallback="run")[:48]
        child_id = f"bridger_run_{safe_slug}_{safe_stem}_{now_ms}"
        child_path = local_dir / f"{child_id}.json"

        child_inp = full_inp if full_inp is not None else inp
        child_out = full_out if full_out is not None else out

        child_user_parts = [
            f"**{subagent_role}**",
            f"- **Gemini Chat:** {resolved_title}",
            f"- **Project:** `{proj_label}` (`{cwd}`)",
            f"- **Task:** `{task}`",
        ]
        if child_inp:
            child_user_parts.append(f"\n```\n{child_inp}\n```")

        child_asst_parts = [f"**Status:** `{status_word}` (`{role_prefix}`)"]
        if child_out:
            child_asst_parts.append(f"\n```\n{child_out}\n```")
        else:
            child_asst_parts.append("\n_(no stdout/stderr output)_")

        child_payload = {
            "id": child_id,
            "title": subagent_role,
            "modelId": "bridger-zero-token",
            "createdAt": now_ms,
            "updatedAt": now_ms + 1,
            "archived": False,
            "parentConversationId": parent_id,
            "subagentRole": subagent_role,
            "subagentTypeName": subagent_type,
            "readOnly": True,
            "messages": [
                {
                    "id": f"msg_u_{uuid.uuid4().hex[:12]}",
                    "role": "user",
                    "content": "\n".join(child_user_parts),
                    "thought": None,
                    "images": [],
                    "createdAt": now_ms,
                    "totalTokens": 0,
                    "outputTokens": 0,
                    "durationMs": 0,
                    "modelId": None,
                    "error": False,
                },
                {
                    "id": f"msg_a_{uuid.uuid4().hex[:12]}",
                    "role": "assistant",
                    "content": "\n".join(child_asst_parts),
                    "thought": None,
                    "images": [],
                    "createdAt": now_ms + 1,
                    "totalTokens": 0,
                    "outputTokens": 0,
                    "durationMs": 0,
                    "modelId": "bridger-zero-token",
                    "error": not status_ok,
                },
            ],
            "lastTokens": 0,
        }
        _atomic_write_json(child_path, child_payload)
        child_path_str = str(child_path)

    return str(parent_path), child_path_str


def mirror_to_claude_jsonl(
    task: str,
    mode: str,
    exit_code: str,
    inp: str,
    out: str,
    project: str = "",
    workdir: str = "",
    chat_slug: str = "",
    chat_title: str = "",
) -> str | None:
    """Legacy opt-in: append a zero-token Bridger run to ~/.claude/projects/."""
    enabled = os.environ.get("BRIDGER_MIRROR_ZERO_TOKEN_CHATS", "1").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        return None
    cwd = os.path.abspath(os.path.expanduser(workdir or str(Path.home())))
    proj_label = _canonical_project_label(project, cwd)
    _, resolved_title = resolve_gemini_chat_identity(
        chat_slug=chat_slug,
        chat_title=chat_title,
        project=project,
        cwd=cwd,
    )
    proj_slug = _encode_claude_project_dir(cwd)
    proj_dir = Path.home() / ".claude" / "projects" / proj_slug
    proj_dir.mkdir(parents=True, exist_ok=True)

    session_key = f"bridger-chat:{chat_slug}" if chat_slug else f"bridger-project:{cwd}"
    session_id = str(uuid.uuid5(uuid.NAMESPACE_URL, session_key))
    jsonl_path = proj_dir / f"{session_id}.jsonl"

    existing_records: list[dict] = []
    last_uuid: str | None = None
    if jsonl_path.is_file():
        for raw_line in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines():
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                rec = json.loads(raw_line)
            except Exception:
                continue
            if rec.get("type") == "summary":
                continue
            existing_records.append(rec)
            if rec.get("uuid"):
                last_uuid = str(rec["uuid"])

    user_uuid = str(uuid.uuid4())
    asst_uuid = str(uuid.uuid4())
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    mode_label = MODE_CHAT_TAGS.get((mode or "").lower(), (mode or "Run").capitalize())
    status_word = "OK" if str(exit_code) == "0" else f"exit {exit_code}"
    stem = Path(task).stem

    user_parts = [f"[Bridge] {proj_label} — {mode_label}: {stem}"]
    if inp:
        user_parts.append(f"\n```\n{inp}\n```")
    user_text = "\n".join(user_parts)

    asst_parts = [f"**Status:** `{status_word}` (`mode={mode}`, `task={task}`)"]
    if out:
        asst_parts.append(f"\n```\n{out}\n```")
    else:
        asst_parts.append("\n_(no stdout/stderr output)_")
    asst_text = "\n".join(asst_parts)

    new_records = [
        {
            "type": "user",
            "uuid": user_uuid,
            "parentUuid": last_uuid,
            "isSidechain": False,
            "userType": "external",
            "cwd": cwd,
            "sessionId": session_id,
            "version": "bridger-2.6.2",
            "timestamp": now_iso,
            "message": {"role": "user", "content": user_text},
        },
        {
            "type": "assistant",
            "uuid": asst_uuid,
            "parentUuid": user_uuid,
            "isSidechain": False,
            "userType": "external",
            "cwd": cwd,
            "sessionId": session_id,
            "version": "bridger-2.6.2",
            "timestamp": now_iso,
            "message": {
                "id": f"msg_bridger_{asst_uuid[:8]}",
                "type": "message",
                "role": "assistant",
                "model": "bridger-zero-token",
                "content": [{"type": "text", "text": asst_text}],
                "stop_reason": "end_turn",
            },
        },
        {
            "type": "summary",
            "summary": resolved_title,
            "leafUuid": asst_uuid,
        },
    ]

    all_records = existing_records + new_records
    tmp_path = proj_dir / f".{session_id}.jsonl.tmp.{os.getpid()}"
    with tmp_path.open("w", encoding="utf-8") as f:
        for rec in all_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.replace(tmp_path, jsonl_path)
    return str(jsonl_path)


def cmd_finish(args: argparse.Namespace) -> int:
    status_word = "OK" if str(args.exit_code) == "0" else f"exit {args.exit_code}"
    try:
        mcp_call("jarvis_mcp", "jarvis_status", {"text": f"Gemini {args.mode}: {status_word}"})
    except Exception as e:
        print(f"[ui_activity_logger] jarvis_status warning: {e}", file=sys.stderr)

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    raw_inp = ""
    if args.input_file and Path(args.input_file).exists():
        raw_inp = Path(args.input_file).read_text(encoding="utf-8", errors="replace")
    raw_out = ""
    if args.output_file and Path(args.output_file).exists():
        raw_out = Path(args.output_file).read_text(encoding="utf-8", errors="replace")

    inp = truncate(raw_inp, 500) if raw_inp else ""
    out = truncate(raw_out, 900) if raw_out else ""
    full_inp = truncate(raw_inp, 4000) if raw_inp else ""
    full_out = truncate(raw_out, 8000) if raw_out else ""

    entry_lines = [
        f"── [{stamp}] {args.task} | mode={args.mode} | exit={args.exit_code}",
    ]
    if inp:
        entry_lines.append(f"Input:\n{inp}")
    if out:
        entry_lines.append(f"Output:\n{out}")
    entry = "\n".join(entry_lines)

    try:
        listed = extract_json_text(
            mcp_call("notes_mcp", "notes_list", {"kind": "note", "query": NOTE_TITLE, "limit": 10})
        )
        notes = listed.get("notes") or listed.get("items") or []
        note_id = None
        for n in notes:
            if isinstance(n, dict) and n.get("title") == NOTE_TITLE:
                note_id = n.get("id")
                break
        if note_id:
            mcp_call(
                "notes_mcp",
                "notes_update",
                {"id": note_id, "text": "\n\n" + entry, "append_text": True, "pinned": True},
            )
        else:
            mcp_call(
                "notes_mcp",
                "notes_create",
                {"kind": "note", "title": NOTE_TITLE, "text": entry, "pinned": True},
            )
        print(f"[ui_activity_logger] Logged to note '{NOTE_TITLE}' (id={note_id or 'created'})")
    except Exception as e:
        print(f"[ui_activity_logger] notes_mcp warning: {e}", file=sys.stderr)

    store_mode = os.environ.get("BRIDGER_CHAT_STORE", "local").strip().lower()
    chat_slug = getattr(args, "chat", "") or ""
    chat_title = getattr(args, "chat_title", "") or ""
    agent = getattr(args, "agent", "") or ""

    if store_mode in ("local", "on-device", "ondevice", "both"):
        try:
            parent_path, child_path = mirror_to_local_chat(
                task=args.task,
                mode=args.mode,
                exit_code=str(args.exit_code),
                inp=inp,
                out=out,
                project=getattr(args, "project", ""),
                workdir=getattr(args, "workdir", ""),
                chat_slug=chat_slug,
                chat_title=chat_title,
                agent=agent,
                full_inp=full_inp,
                full_out=full_out,
            )
            if parent_path:
                msg = f"[ui_activity_logger] Mirrored On-device chat to {parent_path}"
                if child_path:
                    msg += f" (subagent: {child_path})"
                print(msg)
        except Exception as e:
            print(f"[ui_activity_logger] local chat mirror warning: {e}", file=sys.stderr)

    if store_mode in ("claude", "both"):
        try:
            chat_path = mirror_to_claude_jsonl(
                task=args.task,
                mode=args.mode,
                exit_code=str(args.exit_code),
                inp=inp,
                out=out,
                project=getattr(args, "project", ""),
                workdir=getattr(args, "workdir", ""),
                chat_slug=chat_slug,
                chat_title=chat_title,
            )
            if chat_path:
                print(f"[ui_activity_logger] Mirrored legacy Claude chat to {chat_path}")
        except Exception as e:
            print(f"[ui_activity_logger] claude chat mirror warning: {e}", file=sys.stderr)
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    p_start = sub.add_parser("start")
    p_start.add_argument("--task", required=True)
    p_start.add_argument("--mode", required=True)

    p_fin = sub.add_parser("finish")
    p_fin.add_argument("--task", required=True)
    p_fin.add_argument("--mode", required=True)
    p_fin.add_argument("--exit-code", required=True)
    p_fin.add_argument("--input-file", default="")
    p_fin.add_argument("--output-file", default="")
    p_fin.add_argument("--project", default="")
    p_fin.add_argument("--workdir", default="")
    p_fin.add_argument("--chat", default="")
    p_fin.add_argument("--chat-title", default="")
    p_fin.add_argument("--agent", default="")

    args = p.parse_args()
    return cmd_start(args) if args.cmd == "start" else cmd_finish(args)


if __name__ == "__main__":
    raise SystemExit(main())
