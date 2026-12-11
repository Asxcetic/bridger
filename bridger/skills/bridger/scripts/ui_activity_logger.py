#!/usr/bin/env python3
"""Zero-token UI activity logger for AntiGem direct harness runs (# MODE: bash / mcp).

Flashes live status on the Jarvis card (jarvis_status) and appends timestamped
execution entries to a pinned AntiGem Note titled 'Gemini Harness Log' (notes_mcp).
Best-effort: never fails the parent task if the local MCP bridge is unreachable.
"""
import argparse
import json
import os
import re
import sys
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
}


def _encode_claude_project_dir(cwd: str) -> str:
    clean = os.path.abspath(os.path.expanduser(cwd or str(Path.home())))
    return re.sub(r"[^A-Za-z0-9-]", "-", clean)


def _canonical_project_label(project: str, cwd: str) -> str:
    clean = (project or "").strip()
    if clean.lower().startswith("gemini bridge - "):
        clean = clean[len("gemini bridge - "):].strip()
    return clean or Path(cwd).name or "Bridger"


def mirror_to_claude_jsonl(
    task: str,
    mode: str,
    exit_code: str,
    inp: str,
    out: str,
    project: str = "",
    workdir: str = "",
) -> str | None:
    """Append a zero-token Bridger run to one persistent [Bridge] <project> chat in ~/.claude/projects/."""
    enabled = os.environ.get("BRIDGER_MIRROR_ZERO_TOKEN_CHATS", "1").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        return None
    cwd = os.path.abspath(os.path.expanduser(workdir or str(Path.home())))
    proj_label = _canonical_project_label(project, cwd)
    proj_slug = _encode_claude_project_dir(cwd)
    proj_dir = Path.home() / ".claude" / "projects" / proj_slug
    proj_dir.mkdir(parents=True, exist_ok=True)

    # Deterministic session ID per real project folder -> 1 persistent chat per project
    session_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"bridger-project:{cwd}"))
    jsonl_path = proj_dir / f"{session_id}.jsonl"
    chat_title = f"[Bridge] {proj_label}"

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
            "version": "bridger-2.5.3",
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
            "version": "bridger-2.5.3",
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
            "summary": chat_title,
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
    label = short_task_label(args.task)
    status_word = "OK" if str(args.exit_code) == "0" else f"exit {args.exit_code}"
    try:
        mcp_call("jarvis_mcp", "jarvis_status", {"text": f"Gemini {args.mode}: {status_word}"})
    except Exception as e:
        print(f"[ui_activity_logger] jarvis_status warning: {e}", file=sys.stderr)

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    inp = ""
    if args.input_file and Path(args.input_file).exists():
        inp = truncate(Path(args.input_file).read_text(encoding="utf-8", errors="replace"), 500)
    out = ""
    if args.output_file and Path(args.output_file).exists():
        out = truncate(Path(args.output_file).read_text(encoding="utf-8", errors="replace"), 900)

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

    try:
        chat_path = mirror_to_claude_jsonl(
            task=args.task,
            mode=args.mode,
            exit_code=str(args.exit_code),
            inp=inp,
            out=out,
            project=getattr(args, "project", ""),
            workdir=getattr(args, "workdir", ""),
        )
        if chat_path:
            print(f"[ui_activity_logger] Mirrored zero-token chat to {chat_path}")
    except Exception as e:
        print(f"[ui_activity_logger] chat mirror warning: {e}", file=sys.stderr)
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

    args = p.parse_args()
    return cmd_start(args) if args.cmd == "start" else cmd_finish(args)


if __name__ == "__main__":
    raise SystemExit(main())
