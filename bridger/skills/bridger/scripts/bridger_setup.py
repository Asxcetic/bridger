#!/usr/bin/env python3
"""Bridger — Unified Local Installer, Resilient Drive OAuth Helper & Doctor."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BRIDGE_DIR = Path.home() / ".antigem_bridge"
DEFAULT_REMOTE = "gdrive"
DEFAULT_DRIVE_DIR = "AntiGem_Bridge"
DEFAULT_UI_PORT = 8788
DRIVE_SUBFOLDERS = (
    "inbox",
    "running",
    "outbox",
    "chats",
    "workspaces",
    "bundles",
    "context",
    "bridger-setup",
)
REPORTING_RULE_HEADER = "## Bridger Cloud Reporting Rule"
REPORTING_RULE_BLOCK = """## Bridger Cloud Reporting Rule
- When executing a task triggered via Bridger (or working inside a `Gemini Bridge` workspace), report both **completed deliverables** and **unrecoverable errors/blockers** back to the cloud AI.
- If the `bridger` MCP server (`gemini_bridge_mcp.py`) is available, call `send_to_gemini` on completion (when requested) and `send_gemini_alert` immediately on any blocking error, crash, or failed build.
- If MCP is unavailable and `~/.antigem_bridge/.env` has Gmail configured, run `python3 ~/.antigem_bridge/gmail_push.py --tag AntiGem-Alert --subject-suffix "<short summary>" --body "<error details>"` (adding `--chat <chat_slug>` when known)."""

AUTH_URL_RE = re.compile(r"https?://127\.0\.0\.1:\d+/auth\?[^\s]+")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _format_env_value(val: str) -> str:
    if any(ch.isspace() for ch in val) or "#" in val:
        escaped = val.replace('"', '\\"')
        return f'"{escaped}"'
    return val


def parse_env_file(env_path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines from an env file, stripping optional quotes."""
    if not env_path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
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


def upsert_env_vars(
    env_path: Path,
    updates: dict[str, str],
    example_path: Path | None = None,
) -> Path:
    """Create or update keys in env_path atomically while preserving existing lines and 0600 mode."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    if not env_path.is_file() and example_path and example_path.is_file():
        shutil.copy2(example_path, env_path)

    existing_lines = (
        env_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if env_path.is_file()
        else []
    )
    remaining = {str(k): str(v) for k, v in updates.items()}
    out_lines: list[str] = []

    for raw in existing_lines:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#"):
            cand = stripped[len("export ") :].strip() if stripped.startswith("export ") else stripped
            if "=" in cand:
                key = cand.split("=", 1)[0].strip()
                if key in remaining:
                    out_lines.append(f"{key}={_format_env_value(remaining.pop(key))}")
                    continue
        out_lines.append(raw)

    for key, val in remaining.items():
        out_lines.append(f"{key}={_format_env_value(val)}")

    tmp = env_path.with_name(f".{env_path.name}.tmp.{os.getpid()}")
    tmp.write_text("\n".join(out_lines).rstrip("\n") + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, env_path)
    os.chmod(env_path, 0o600)
    return env_path


def find_repo_root(start: Path | None = None) -> Path | None:
    """Locate the asxcetic/bridger repository root containing cloud-skills/ and SETUP_CLOUD.md."""
    candidates: list[Path] = []
    if start is not None:
        candidates.extend([start, *start.parents])
    here = Path(__file__).resolve()
    candidates.extend([
        here.parent,
        here.parent / "cloud-setup",
        here.parent.parent / "cloud-setup",
        DEFAULT_BRIDGE_DIR / "cloud-setup",
        *here.parents,
    ])
    candidates.extend([Path.cwd(), *Path.cwd().parents, Path.home() / "projects" / "bridger"])

    seen: set[Path] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        if (cand / "cloud-skills").is_dir() and (cand / "SETUP_CLOUD.md").is_file():
            return cand
    return None


def find_scripts_source_dir(explicit: Path | None = None) -> Path:
    """Locate the source directory containing Bridger scripts."""
    if explicit and (explicit / "antigem_watcher.sh").is_file():
        return explicit
    here = Path(__file__).resolve().parent
    if (here / "antigem_watcher.sh").is_file():
        return here
    repo = find_repo_root()
    if repo:
        cand = repo / "bridger" / "skills" / "bridger" / "scripts"
        if (cand / "antigem_watcher.sh").is_file():
            return cand
    raise FileNotFoundError("Could not locate Bridger source scripts directory.")


def extract_oauth_client_from_json(raw_json: str) -> tuple[str, str]:
    """Extract (client_id, client_secret) from a Google Cloud OAuth client JSON string."""
    try:
        data = json.loads(raw_json)
    except ValueError as exc:
        raise ValueError(f"Invalid OAuth JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("OAuth JSON must be a JSON object.")

    section = data.get("installed") or data.get("web") or data
    if not isinstance(section, dict):
        raise ValueError("OAuth JSON missing 'installed' or 'client_id' fields.")
    client_id = str(section.get("client_id") or "").strip()
    client_secret = str(section.get("client_secret") or "").strip()
    if not client_id or not client_secret:
        raise ValueError("OAuth JSON must contain non-empty 'client_id' and 'client_secret'.")
    return client_id, client_secret


def base_remote_name(remote: str = DEFAULT_REMOTE) -> str:
    """Return the configured rclone section name without inline ',flag=val' options."""
    return (remote or DEFAULT_REMOTE).split(",", 1)[0].strip() or DEFAULT_REMOTE


def format_remote_prefix(remote: str = DEFAULT_REMOTE, drive_dir: str = DEFAULT_DRIVE_DIR) -> str:
    """Build an rclone prefix with no stray leading or double slash when drive_dir is empty."""
    clean_dir = (drive_dir or "").strip().strip("/")
    return f"{remote}:{clean_dir}/" if clean_dir else f"{remote}:"


def inspect_rclone_remote(remote: str = DEFAULT_REMOTE, rclone_bin: str | None = None) -> dict:
    """Inspect rclone remote state without failing on incomplete tokens."""
    rclone_exe = rclone_bin or shutil.which("rclone")
    if not rclone_exe:
        return {
            "state": "rclone_missing",
            "ok": False,
            "remote": remote,
            "has_custom_client": False,
            "detail": "rclone is not installed.",
        }

    try:
        proc = subprocess.run(
            [rclone_exe, "config", "dump"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "state": "error",
            "ok": False,
            "remote": remote,
            "has_custom_client": False,
            "detail": f"Failed to inspect rclone config: {exc}",
        }

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"rclone exited {proc.returncode}").strip()
        return {
            "state": "error",
            "ok": False,
            "remote": remote,
            "has_custom_client": False,
            "detail": err,
        }

    try:
        cfg = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        return {
            "state": "error",
            "ok": False,
            "remote": remote,
            "has_custom_client": False,
            "detail": f"Invalid rclone config dump JSON: {exc}",
        }

    section = cfg.get(base_remote_name(remote))
    if not isinstance(section, dict):
        return {
            "state": "not_configured",
            "ok": False,
            "remote": remote,
            "has_custom_client": False,
            "detail": f"Remote '{remote}:' is not configured yet.",
        }

    has_custom_client = bool(str(section.get("client_id") or "").strip())
    raw_token = section.get("token")
    if not raw_token:
        return {
            "state": "incomplete_token",
            "ok": False,
            "remote": remote,
            "has_custom_client": has_custom_client,
            "detail": f"Remote '{remote}:' exists but has an empty OAuth token (interrupted sign-in).",
        }

    try:
        tok_obj = json.loads(raw_token) if isinstance(raw_token, str) else raw_token
    except ValueError:
        tok_obj = None

    if not isinstance(tok_obj, dict) or not (tok_obj.get("access_token") or tok_obj.get("refresh_token")):
        return {
            "state": "incomplete_token",
            "ok": False,
            "remote": remote,
            "has_custom_client": has_custom_client,
            "detail": f"Remote '{remote}:' token is incomplete or missing refresh/access tokens.",
        }

    return {
        "state": "configured",
        "ok": True,
        "remote": remote,
        "has_custom_client": has_custom_client,
        "detail": (
            f"Remote '{remote}:' authorized"
            + (" (custom Google Cloud OAuth client)" if has_custom_client else " (rclone shared client)")
        ),
    }


def check_drive_live(
    remote: str = DEFAULT_REMOTE,
    drive_dir: str = DEFAULT_DRIVE_DIR,
    rclone_bin: str | None = None,
) -> dict:
    """Verify live Drive access and list existing subfolders under AntiGem_Bridge."""
    rclone_exe = rclone_bin or shutil.which("rclone")
    if not rclone_exe:
        return {"ok": False, "folders": [], "missing": list(DRIVE_SUBFOLDERS), "detail": "rclone missing"}
    try:
        clean_dir = (drive_dir or "").strip().strip("/")
        target = f"{remote}:{clean_dir}" if clean_dir else f"{remote}:"
        proc = subprocess.run(
            [rclone_exe, "lsd", target],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "folders": [], "missing": list(DRIVE_SUBFOLDERS), "detail": str(exc)}

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"rclone exit {proc.returncode}").strip()
        return {"ok": False, "folders": [], "missing": list(DRIVE_SUBFOLDERS), "detail": err}

    folders = [ln.split()[-1] for ln in proc.stdout.splitlines() if ln.strip()]
    missing = [f for f in DRIVE_SUBFOLDERS if f not in folders]
    return {
        "ok": len(missing) == 0,
        "folders": folders,
        "missing": missing,
        "detail": "All Drive folders ready" if not missing else f"Missing folders: {', '.join(missing)}",
    }


def ensure_drive_folders(
    remote: str = DEFAULT_REMOTE,
    drive_dir: str = DEFAULT_DRIVE_DIR,
    repo_root: Path | None = None,
    rclone_bin: str | None = None,
) -> dict:
    """Create AntiGem_Bridge subfolders and mirror cloud-skills/ + SETUP_CLOUD.md if repo_root is found."""
    rclone_exe = rclone_bin or shutil.which("rclone")
    if not rclone_exe:
        return {"ok": False, "error": "rclone is not installed."}

    prefix = format_remote_prefix(remote, drive_dir)
    for sub in DRIVE_SUBFOLDERS:
        proc = subprocess.run(
            [rclone_exe, "mkdir", f"{prefix}{sub}"],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"rclone mkdir {sub} failed").strip()
            return {"ok": False, "error": err}

    mirrored: list[str] = []
    root = repo_root or find_repo_root()
    if root:
        cloud_skills = root / "cloud-skills"
        setup_cloud = root / "SETUP_CLOUD.md"
        if cloud_skills.is_dir():
            p1 = subprocess.run(
                [rclone_exe, "copy", str(cloud_skills), f"{prefix}bridger-setup/cloud-skills", "--quiet"],
                capture_output=True,
                text=True,
                timeout=45,
            )
            if p1.returncode == 0:
                mirrored.append("cloud-skills/")
        if setup_cloud.is_file():
            p2 = subprocess.run(
                [rclone_exe, "copyto", str(setup_cloud), f"{prefix}bridger-setup/SETUP_CLOUD.md", "--quiet"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if p2.returncode == 0:
                mirrored.append("SETUP_CLOUD.md")

    return {"ok": True, "folders": list(DRIVE_SUBFOLDERS), "mirrored": mirrored}


def ensure_reporting_rule(agent_bin: str = "agy", home_dir: Path | None = None) -> list[str]:
    """Idempotently append the Bridger Cloud Reporting Rule to GEMINI.md and/or CLAUDE.md."""
    home = home_dir or Path.home()
    targets: list[Path] = []
    gemini_md = home / ".gemini" / "config" / "GEMINI.md"
    claude_md = home / ".claude" / "CLAUDE.md"

    if agent_bin == "agy" or gemini_md.parent.is_dir():
        targets.append(gemini_md)
    if agent_bin == "claude" or claude_md.parent.is_dir():
        targets.append(claude_md)

    updated: list[str] = []
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        current = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        if REPORTING_RULE_HEADER in current:
            continue
        sep = "\n\n" if current.strip() else ""
        target.write_text(current.rstrip() + sep + REPORTING_RULE_BLOCK + "\n", encoding="utf-8")
        updated.append(str(target))
    return updated


def restart_watcher(bridge_dir: Path = DEFAULT_BRIDGE_DIR) -> dict:
    """Restart the antigem-bridge tmux watcher session if tmux and valid rclone remote exist."""
    tmux_bin = shutil.which("tmux")
    autostart = bridge_dir / "bridger_autostart.sh"
    if not tmux_bin:
        return {"ok": False, "detail": "tmux is not installed."}
    if not autostart.is_file():
        return {"ok": False, "detail": f"bridger_autostart.sh not found at {autostart}"}

    subprocess.run([tmux_bin, "kill-session", "-t", "antigem-bridge"], capture_output=True, text=True, timeout=5)
    env = os.environ.copy()
    env["LOCAL_BRIDGE_DIR"] = str(bridge_dir)
    proc = subprocess.run([str(autostart), "--verbose"], capture_output=True, text=True, env=env, timeout=15)
    running = subprocess.run([tmux_bin, "has-session", "-t", "antigem-bridge"], capture_output=True).returncode == 0
    detail = "\n".join(x.strip() for x in (proc.stdout, proc.stderr) if x.strip())
    return {"ok": running, "detail": detail or ("Watcher running" if running else "Watcher did not start")}


def _ui_health_check(port: int = DEFAULT_UI_PORT) -> dict:
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
        return {"ok": bool(body.get("ok")), "detail": f"Healthy (pid={body.get('pid')}, v{body.get('version')})"}
    except (urllib.error.URLError, ValueError, OSError):
        return {"ok": False, "detail": f"Offline on 127.0.0.1:{port}"}


def install_local(
    bridge_dir: Path = DEFAULT_BRIDGE_DIR,
    source_dir: Path | None = None,
    agent_bin: str = "agy",
    reply_mode: str = "email",
    email_format: str = "minimal",
    alert_on_error: str = "1",
    run_autostart: bool = True,
    home_dir: Path | None = None,
) -> dict:
    """Idempotently install Bridger scripts, initialize .env (preserving secrets), and wire autostart."""
    src = find_scripts_source_dir(source_dir)
    bridge_dir.mkdir(parents=True, exist_ok=True)
    (bridge_dir / "chats").mkdir(parents=True, exist_ok=True)

    copied: list[str] = []
    for pattern in ("*.sh", "*.py", ".env.example"):
        for item in sorted(src.glob(pattern)):
            dest = bridge_dir / item.name
            if item.resolve() != dest.resolve():
                shutil.copy2(item, dest)
            if item.suffix == ".sh":
                os.chmod(dest, 0o755)
            copied.append(item.name)

    cloud_setup_src = src.parent / "cloud-setup"
    if cloud_setup_src.is_dir():
        cloud_setup_dst = bridge_dir / "cloud-setup"
        if cloud_setup_src.resolve() != cloud_setup_dst.resolve():
            shutil.copytree(cloud_setup_src, cloud_setup_dst, dirs_exist_ok=True)
            copied.append("cloud-setup/")

    env_path = bridge_dir / ".env"
    example_path = bridge_dir / ".env.example"
    agent_clean = (agent_bin or "agy").strip().lower()
    if agent_clean not in ("agy", "claude", "codex", "opencode"):
        agent_clean = "agy"
    reply_clean = (reply_mode or "email").strip().lower()
    if reply_clean not in ("email", "both", "drive"):
        reply_clean = "email"
    fmt_clean = "verbose" if (email_format or "").strip().lower() == "verbose" else "minimal"
    alert_clean = "0" if str(alert_on_error).strip() == "0" else "1"

    upsert_env_vars(
        env_path,
        {
            "AGENT_BIN": agent_clean,
            "REPLY_MODE": reply_clean,
            "EMAIL_FORMAT": fmt_clean,
            "ALERT_ON_ERROR": alert_clean,
        },
        example_path=example_path,
    )

    rules_updated = ensure_reporting_rule(agent_clean, home_dir=home_dir)

    autostart_detail = "Skipped (--no-autostart)"
    autostart_ok = True
    if run_autostart:
        installer = bridge_dir / "install_autostart.sh"
        os.chmod(installer, 0o755)
        env = os.environ.copy()
        env["LOCAL_BRIDGE_DIR"] = str(bridge_dir)
        proc = subprocess.run([str(installer), "--install"], capture_output=True, text=True, env=env, timeout=20)
        autostart_ok = proc.returncode == 0
        autostart_detail = "\n".join(x.strip() for x in (proc.stdout, proc.stderr) if x.strip())

    return {
        "ok": autostart_ok,
        "bridge_dir": str(bridge_dir),
        "copied_count": len(copied),
        "env_path": str(env_path),
        "rules_updated": rules_updated,
        "autostart_detail": autostart_detail,
    }


def configure_gmail(
    email: str,
    app_password: str,
    bridge_dir: Path = DEFAULT_BRIDGE_DIR,
    to_email: str = "",
    reply_mode: str = "",
    verify: bool = True,
) -> dict:
    """Save Gmail credentials to .env (0600), verify SMTP login if requested, and restart watcher."""
    clean_email = (email or "").strip()
    clean_pass = (app_password or "").strip()
    clean_to = (to_email or "").strip()

    if not EMAIL_RE.fullmatch(clean_email):
        return {"ok": False, "error": "Enter a valid Gmail address."}
    if len(clean_pass.replace(" ", "")) < 16:
        return {
            "ok": False,
            "error": "Google App Passwords are 16 characters (e.g. 'abcd efgh ijkl mnop').",
        }
    if clean_to and not EMAIL_RE.fullmatch(clean_to):
        return {"ok": False, "error": "Recipient email (GMAIL_TO_ADDRESS) is not a valid email."}

    env_path = bridge_dir / ".env"
    updates: dict[str, str] = {
        "GMAIL_ADDRESS": clean_email,
        "GMAIL_APP_PASSWORD": clean_pass,
    }
    if clean_to:
        updates["GMAIL_TO_ADDRESS"] = clean_to
    if reply_mode in ("email", "both", "drive"):
        updates["REPLY_MODE"] = reply_mode

    upsert_env_vars(env_path, updates, example_path=bridge_dir / ".env.example")

    smtp_ok = True
    smtp_detail = "Saved without SMTP check"
    if verify:
        gmail_push = bridge_dir / "gmail_push.py"
        if not gmail_push.is_file():
            return {"ok": False, "error": f"gmail_push.py not found at {gmail_push}"}
        proc = subprocess.run(
            [sys.executable, str(gmail_push), "--verify-only", "--env-file", str(env_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        smtp_ok = proc.returncode == 0
        smtp_detail = "\n".join(x.strip() for x in (proc.stdout, proc.stderr) if x.strip())

    watcher_res = restart_watcher(bridge_dir) if smtp_ok else {"ok": False, "detail": "Not restarted"}
    return {
        "ok": smtp_ok,
        "smtp_verified": smtp_ok,
        "detail": smtp_detail,
        "watcher": watcher_res,
        "error": None if smtp_ok else smtp_detail,
    }


def run_doctor(
    bridge_dir: Path = DEFAULT_BRIDGE_DIR,
    remote: str = DEFAULT_REMOTE,
    drive_dir: str = DEFAULT_DRIVE_DIR,
    live_drive: bool = True,
    verify_smtp: bool = False,
    home_dir: Path | None = None,
) -> dict:
    """Run comprehensive 8-layer setup diagnostics and return structured checklist."""
    home = home_dir or Path.home()
    env_path = bridge_dir / ".env"
    env = parse_env_file(env_path)
    if remote == DEFAULT_REMOTE and env.get("RCLONE_REMOTE"):
        remote = env["RCLONE_REMOTE"].strip()
    if drive_dir == DEFAULT_DRIVE_DIR and "DRIVE_BRIDGE_DIR" in env:
        drive_dir = env["DRIVE_BRIDGE_DIR"].strip()
    reply_mode = (env.get("REPLY_MODE") or "email").strip().lower()
    agent_bin = (env.get("AGENT_BIN") or "agy").strip().lower()
    email_format = (env.get("EMAIL_FORMAT") or "minimal").strip().lower()
    alert_on_error = (env.get("ALERT_ON_ERROR") or "1").strip() == "1"
    try:
        ui_port = int(env.get("BRIDGER_UI_PORT") or DEFAULT_UI_PORT)
    except ValueError:
        ui_port = DEFAULT_UI_PORT

    checks: list[dict[str, object]] = []

    # 1. Prerequisites & installed CLIs
    bins = {name: shutil.which(name) for name in ("python3", "rclone", "tmux", "curl")}
    missing_req = [k for k in ("python3", "rclone", "tmux") if not bins[k]]
    clis = {name: bool(shutil.which(name)) for name in ("agy", "claude", "codex", "opencode")}
    installed_clis = [k for k, v in clis.items() if v]
    checks.append(
        {
            "id": "prereqs",
            "label": "System Prerequisites (python3, rclone, tmux)",
            "status": "pass" if not missing_req else "fail",
            "detail": (
                f"Installed CLIs: {', '.join(installed_clis) or 'none detected'}"
                if not missing_req
                else f"Missing required packages: {', '.join(missing_req)}"
            ),
            "fix_hint": f"pkg install -y {' '.join(missing_req)}" if missing_req else "",
        }
    )

    # 2. Local scripts & .env permissions
    watcher_ok = (bridge_dir / "antigem_watcher.sh").is_file()
    env_ok = env_path.is_file()
    env_mode = stat.S_IMODE(env_path.stat().st_mode) if env_ok else 0
    perms_ok = env_ok and (env_mode & 0o077) == 0
    checks.append(
        {
            "id": "scripts",
            "label": "Bridger Scripts & .env (chmod 600)",
            "status": "pass" if (watcher_ok and perms_ok) else ("warn" if watcher_ok and env_ok else "fail"),
            "detail": (
                f"Installed in {bridge_dir} (mode {oct(env_mode)})"
                if (watcher_ok and env_ok)
                else f"Missing files in {bridge_dir}"
            ),
            "fix_hint": "python3 ~/extensions/bridger/skills/bridger/scripts/bridger_setup.py install"
            if not (watcher_ok and env_ok)
            else (f"chmod 600 {env_path}" if not perms_ok else ""),
        }
    )

    # 3. rclone Drive token
    rclone_info = inspect_rclone_remote(remote=remote, rclone_bin=bins["rclone"])
    checks.append(
        {
            "id": "drive_token",
            "label": f"Google Drive OAuth ({remote}:)",
            "status": "pass" if rclone_info["ok"] else "fail",
            "detail": rclone_info["detail"],
            "fix_hint": (
                "Run 'bridger_setup.py auth-drive' or use http://127.0.0.1:8788/setup "
                "(use a personal Google Cloud Client ID if you see Error 403: rate_limit_exceeded)."
                if not rclone_info["ok"]
                else ""
            ),
        }
    )

    # 4. Live Drive folders
    if rclone_info["ok"] and live_drive:
        live = check_drive_live(remote=remote, drive_dir=drive_dir, rclone_bin=bins["rclone"])
        checks.append(
            {
                "id": "drive_live",
                "label": f"Drive Workspace ({drive_dir}/)",
                "status": "pass" if live["ok"] else "warn",
                "detail": live["detail"],
                "fix_hint": "Run 'bridger_setup.py auth-drive --folders-only' to create missing folders"
                if not live["ok"]
                else "",
            }
        )
    else:
        checks.append(
            {
                "id": "drive_live",
                "label": f"Drive Workspace ({drive_dir}/)",
                "status": "warn" if rclone_info["ok"] else "fail",
                "detail": "Skipped live check" if rclone_info["ok"] else "Waiting for Drive OAuth first",
                "fix_hint": "",
            }
        )

    # 5. Gmail SMTP
    gmail_addr = (env.get("GMAIL_ADDRESS") or "").strip()
    gmail_pass = (env.get("GMAIL_APP_PASSWORD") or "").strip()
    gmail_configured = bool(gmail_addr and gmail_pass)
    if not gmail_configured:
        gmail_status = "warn" if reply_mode in ("email", "both") else "pass"
        gmail_detail = (
            "REPLY_MODE uses email, but GMAIL_ADDRESS / GMAIL_APP_PASSWORD are not set yet."
            if reply_mode in ("email", "both")
            else "Drive-only mode active (Gmail optional)."
        )
        gmail_hint = "Add a 16-char Google App Password at http://127.0.0.1:8788/setup"
    elif verify_smtp and (bridge_dir / "gmail_push.py").is_file():
        proc = subprocess.run(
            [sys.executable, str(bridge_dir / "gmail_push.py"), "--verify-only", "--env-file", str(env_path)],
            capture_output=True,
            text=True,
            timeout=25,
        )
        gmail_status = "pass" if proc.returncode == 0 else "fail"
        gmail_detail = "\n".join(x.strip() for x in (proc.stdout, proc.stderr) if x.strip())
        gmail_hint = "Verify 2-Step Verification and 16-char App Password" if proc.returncode != 0 else ""
    else:
        gmail_status = "pass"
        gmail_detail = f"Configured for {gmail_addr} (run with --verify-smtp to test login)"
        gmail_hint = ""

    checks.append(
        {
            "id": "gmail",
            "label": "Gmail Wake-Up Notifications",
            "status": gmail_status,
            "detail": gmail_detail,
            "fix_hint": gmail_hint,
        }
    )

    # 6. Reporting rule
    gemini_md = home / ".gemini" / "config" / "GEMINI.md"
    claude_md = home / ".claude" / "CLAUDE.md"
    has_rule = any(
        p.is_file() and REPORTING_RULE_HEADER in p.read_text(encoding="utf-8", errors="replace")
        for p in (gemini_md, claude_md)
    )
    checks.append(
        {
            "id": "reporting_rule",
            "label": "Global Agent Reporting Rule",
            "status": "pass" if has_rule else "warn",
            "detail": "Present in GEMINI.md / CLAUDE.md" if has_rule else "Not added yet",
            "fix_hint": "Run 'bridger_setup.py install' to add it automatically" if not has_rule else "",
        }
    )

    # 7. Autostart & MCP registration
    mcp_cfg = home / ".gemini" / "config" / "mcp_config.json"
    mcp_ok = mcp_cfg.is_file() and (
        "gemini_bridge_mcp" in mcp_cfg.read_text(encoding="utf-8", errors="replace")
    )
    rc_ok = any(
        (home / name).is_file()
        and "bridger-autostart" in (home / name).read_text(encoding="utf-8", errors="replace")
        for name in (".zshrc", ".bashrc", ".profile")
    )
    checks.append(
        {
            "id": "autostart",
            "label": "Zero-Touch Autostart & MCP",
            "status": "pass" if (mcp_ok and rc_ok) else "warn",
            "detail": f"MCP={'registered' if mcp_ok else 'missing'}, Shell hook={'installed' if rc_ok else 'missing'}",
            "fix_hint": "~/.antigem_bridge/install_autostart.sh --install" if not (mcp_ok and rc_ok) else "",
        }
    )

    # 8. Live services
    tmux_running = bool(bins["tmux"]) and (
        subprocess.run([bins["tmux"], "has-session", "-t", "antigem-bridge"], capture_output=True).returncode == 0
    )
    ui_info = _ui_health_check(ui_port)
    svc_ok = tmux_running and ui_info["ok"]
    checks.append(
        {
            "id": "services",
            "label": "Background Watcher & UI Server",
            "status": "pass" if svc_ok else "warn",
            "detail": f"tmux={'RUNNING' if tmux_running else 'STOPPED'} | UI={ui_info['detail']}",
            "fix_hint": "~/.antigem_bridge/bridger_autostart.sh --verbose" if not svc_ok else "",
        }
    )

    core_ok = all(
        c["status"] == "pass"
        for c in checks
        if c["id"] in ("prereqs", "scripts", "drive_token")
    )
    drive_live_ok = (not live_drive) or any(
        c["id"] == "drive_live" and c["status"] == "pass" for c in checks
    )
    gmail_ready = (reply_mode == "drive") or (gmail_status == "pass")

    return {
        "ok": True,
        "ready_for_cloud": bool(core_ok and drive_live_ok and gmail_ready and tmux_running),
        "config": {
            "agent_bin": agent_bin,
            "reply_mode": reply_mode,
            "email_format": email_format,
            "alert_on_error": alert_on_error,
            "auto_restart_on_open": (env.get("BRIDGER_AUTO_RESTART_ON_OPEN") or "1").strip().lower() not in ("0", "false", "no", "off"),
            "gmail_configured": gmail_configured,
            "gmail_address": gmail_addr,
            "has_custom_drive_client": rclone_info.get("has_custom_client", False),
            "installed_clis": installed_clis,
            "ui_port": ui_port,
        },
        "checks": checks,
        "cloud_prompts": {
            "github": "Set up Bridger for this cloud account by following https://github.com/asxcetic/bridger/blob/main/SETUP_CLOUD.md step by step.",
            "drive_fallback": "Read AntiGem_Bridge/bridger-setup/SETUP_CLOUD.md from my Google Drive and set up Bridger.",
        },
    }


class DriveAuthSessionManager:
    """Manages a background rclone OAuth session for the Setup Wizard UI."""

    def __init__(self, bridge_dir: Path, remote: str = DEFAULT_REMOTE, drive_dir: str = DEFAULT_DRIVE_DIR) -> None:
        self.bridge_dir = bridge_dir
        self.remote = remote
        self.drive_dir = drive_dir
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._state: dict[str, object] = {
            "status": "idle",
            "auth_url": "",
            "using_custom_client": False,
            "error": "",
            "folders_created": False,
            "mirrored": [],
        }

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return dict(self._state)

    def cancel(self) -> dict[str, object]:
        with self._lock:
            proc = self._proc
            self._proc = None
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            self._state = {
                "status": "idle",
                "auth_url": "",
                "using_custom_client": False,
                "error": "",
                "folders_created": False,
                "mirrored": [],
            }
            return dict(self._state)

    def start(
        self,
        client_id: str = "",
        client_secret: str = "",
        client_json: str = "",
        wait_url_seconds: float = 4.0,
    ) -> dict[str, object]:
        rclone_bin = shutil.which("rclone")
        if not rclone_bin:
            return {"ok": False, "error": "rclone is not installed. Install with: pkg install -y rclone"}

        cid = (client_id or "").strip()
        csec = (client_secret or "").strip()
        if client_json.strip():
            try:
                cid, csec = extract_oauth_client_from_json(client_json)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        if bool(cid) != bool(csec):
            return {"ok": False, "error": "Provide both Client ID and Client Secret (or leave both blank)."}

        self.cancel()
        # Clean up any prior or partial stanza so rclone never prompts interactively
        subprocess.run([rclone_bin, "config", "delete", self.remote], capture_output=True, text=True, timeout=10)

        cmd = [rclone_bin, "config", "create", self.remote, "drive", "scope=drive"]
        if cid and csec:
            cmd.extend([f"client_id={cid}", f"client_secret={csec}"])

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        with self._lock:
            self._proc = proc
            self._state = {
                "status": "starting",
                "auth_url": "",
                "using_custom_client": bool(cid),
                "error": "",
                "folders_created": False,
                "mirrored": [],
            }

        thread = threading.Thread(target=self._watch_process, args=(proc,), daemon=True)
        thread.start()

        deadline = time.monotonic() + wait_url_seconds
        while time.monotonic() < deadline:
            snap = self.snapshot()
            if snap["auth_url"] or snap["status"] in ("done", "error"):
                break
            time.sleep(0.15)

        snap = self.snapshot()
        return {"ok": snap["status"] != "error", **snap}

    def _watch_process(self, proc: subprocess.Popen[str]) -> None:
        lines: list[str] = []
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.append(line.rstrip("\n"))
                match = AUTH_URL_RE.search(line)
                if match:
                    with self._lock:
                        if self._proc is proc:
                            self._state["auth_url"] = match.group(0)
                            self._state["status"] = "waiting_auth"
            rc = proc.wait()
        except Exception as exc:
            with self._lock:
                if self._proc is proc:
                    self._state["status"] = "error"
                    self._state["error"] = str(exc)
            return

        if rc != 0:
            with self._lock:
                if self._proc is proc:
                    self._state["status"] = "error"
                    self._state["error"] = "\n".join(lines[-6:]) or f"rclone exited with code {rc}"
            return

        with self._lock:
            if self._proc is proc:
                self._state["status"] = "creating_folders"

        folder_res = ensure_drive_folders(remote=self.remote, drive_dir=self.drive_dir)
        if folder_res.get("ok"):
            restart_watcher(self.bridge_dir)
            with self._lock:
                if self._proc is proc:
                    self._state["status"] = "done"
                    self._state["folders_created"] = True
                    self._state["mirrored"] = folder_res.get("mirrored", [])
        else:
            with self._lock:
                if self._proc is proc:
                    self._state["status"] = "error"
                    self._state["error"] = str(folder_res.get("error") or "Failed to create Drive folders")


def _print_doctor_human(report: dict) -> None:
    icons = {"pass": "[PASS]", "warn": "[WARN]", "fail": "[FAIL]"}
    print("=== Bridger Setup & Health Doctor ===")
    for chk in report["checks"]:
        icon = icons.get(str(chk["status"]), "[INFO]")
        print(f"{icon} {chk['label']}: {chk['detail']}")
        if chk.get("fix_hint"):
            print(f"       Fix: {chk['fix_hint']}")
    print("")
    if report["ready_for_cloud"]:
        print("Status: READY FOR CLOUD AI")
        print(f"Cloud Prompt: {report['cloud_prompts']['github']}")
    else:
        print("Status: ACTION NEEDED (see FAIL/WARN items above, or open http://127.0.0.1:8788/setup)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bridger local installer, Drive OAuth helper, and doctor.")
    parser.add_argument("--bridge-dir", default=str(DEFAULT_BRIDGE_DIR))
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", help="Inspect all Bridger prerequisites, Drive, Gmail, and services")
    p_doc.add_argument("--no-live-drive", action="store_true", help="Skip live rclone lsd check")
    p_doc.add_argument("--verify-smtp", action="store_true", help="Test Gmail SMTP login")
    p_doc.add_argument("--json", action="store_true")

    p_inst = sub.add_parser("install", help="Install scripts into ~/.antigem_bridge and configure autostart")
    p_inst.add_argument("--source-dir", default="", help="Source directory containing scripts")
    p_inst.add_argument("--agent", default="agy", choices=["agy", "claude", "codex", "opencode"])
    p_inst.add_argument("--reply-mode", default="email", choices=["email", "both", "drive"])
    p_inst.add_argument("--email-format", default="minimal", choices=["minimal", "verbose"])
    p_inst.add_argument("--no-autostart", action="store_true")
    p_inst.add_argument("--json", action="store_true")

    p_auth = sub.add_parser("auth-drive", help="Authorize rclone gdrive: cleanly and create Drive folders")
    p_auth.add_argument("--client-id", default="")
    p_auth.add_argument("--client-secret", default="")
    p_auth.add_argument("--client-json", default="", help="Path to Google Cloud OAuth JSON file")
    p_auth.add_argument("--folders-only", action="store_true", help="Only create Drive folders and mirror setup files")
    p_auth.add_argument("--timeout", type=int, default=300)

    p_gm = sub.add_parser("set-gmail", help="Save Gmail + App Password to .env and verify SMTP login")
    p_gm.add_argument("--email", required=True)
    p_gm.add_argument("--app-password", required=True)
    p_gm.add_argument("--to-email", default="")
    p_gm.add_argument("--reply-mode", default="", choices=["", "email", "both", "drive"])
    p_gm.add_argument("--no-verify", action="store_true")
    p_gm.add_argument("--json", action="store_true")

    sub.add_parser("restart-watcher", help="Restart the antigem-bridge tmux watcher")

    args = parser.parse_args(argv)
    bridge_dir = Path(os.path.expanduser(args.bridge_dir))

    if args.cmd == "doctor":
        rep = run_doctor(
            bridge_dir=bridge_dir,
            live_drive=not args.no_live_drive,
            verify_smtp=args.verify_smtp,
        )
        if args.json:
            print(json.dumps(rep, indent=2))
        else:
            _print_doctor_human(rep)
        return 0 if rep["ready_for_cloud"] else 1

    if args.cmd == "install":
        src = Path(os.path.expanduser(args.source_dir)) if args.source_dir else None
        res = install_local(
            bridge_dir=bridge_dir,
            source_dir=src,
            agent_bin=args.agent,
            reply_mode=args.reply_mode,
            email_format=args.email_format,
            run_autostart=not args.no_autostart,
        )
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"Installed {res['copied_count']} files into {res['bridge_dir']}")
            print(f"Open Setup Wizard: http://127.0.0.1:{DEFAULT_UI_PORT}/setup")
        return 0 if res["ok"] else 1

    if args.cmd == "auth-drive":
        if args.folders_only:
            res = ensure_drive_folders()
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
        json_raw = ""
        if args.client_json:
            json_raw = Path(os.path.expanduser(args.client_json)).read_text(encoding="utf-8")
        mgr = DriveAuthSessionManager(bridge_dir=bridge_dir)
        started = mgr.start(client_id=args.client_id, client_secret=args.client_secret, client_json=json_raw)
        if not started.get("ok"):
            print(f"[bridger_setup] {started.get('error')}", file=sys.stderr)
            return 1
        if started.get("auth_url"):
            print(f"Open this URL in your browser to authorize Google Drive:\n  {started['auth_url']}")
        deadline = time.monotonic() + max(30, args.timeout)
        while time.monotonic() < deadline:
            snap = mgr.snapshot()
            if snap["status"] == "done":
                print("Google Drive authorized and AntiGem_Bridge folders created!")
                return 0
            if snap["status"] == "error":
                print(f"[bridger_setup] Drive auth failed: {snap['error']}", file=sys.stderr)
                return 1
            time.sleep(0.5)
        mgr.cancel()
        print("[bridger_setup] Timed out waiting for Google Drive OAuth.", file=sys.stderr)
        return 1

    if args.cmd == "set-gmail":
        res = configure_gmail(
            email=args.email,
            app_password=args.app_password,
            bridge_dir=bridge_dir,
            to_email=args.to_email,
            reply_mode=args.reply_mode,
            verify=not args.no_verify,
        )
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(res.get("detail") or res.get("error") or "")
        return 0 if res.get("ok") else 1

    if args.cmd == "restart-watcher":
        res = restart_watcher(bridge_dir)
        print(res["detail"])
        return 0 if res["ok"] else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
