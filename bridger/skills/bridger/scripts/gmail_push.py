#!/usr/bin/env python3
"""Push tagged bridge notifications via Gmail SMTP SSL.

Loads Gmail credentials from ~/.antigem_bridge/.env.
Supports single-account (.env GMAIL_ADDRESS + GMAIL_APP_PASSWORD) and
multi-account configurations:
  - GMAIL_ADDRESS_2 / GMAIL_APP_PASSWORD_2 (or any matching _<SUFFIX>)
  - GMAIL_ACCOUNTS="a@gmail.com:app_pass_1,b@gmail.com:app_pass_2"

When a target recipient (--to, chats/<slug>.json notify_email, or
GMAIL_TO_ADDRESS) matches one of the configured Gmail accounts in .env,
that matching account + App Password is used to send the notification.
If .env is missing or incomplete, prints a setup notice to stderr and exits 0
(or exits 1 when --strict is specified).
"""

import argparse
from email.message import EmailMessage
import os
import re
import smtplib
import sys

DEFAULT_ENV_PATH = os.path.expanduser("~/.antigem_bridge/.env")
ALLOWED_TAGS = ("To-Gemini", "AntiGem-Done", "AntiGem-Alert")
CHAT_SLUG_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


def parse_env_file(env_path: str) -> dict[str, str]:
    """Parse KEY=VALUE lines from an env file, ignoring comments and blank lines."""
    values: dict[str, str] = {}
    with open(env_path, "r", encoding="utf-8") as f:
        for raw_line in f:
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


def resolve_chat_notify_email(chat_slug: str, env_path: str) -> str:
    """Look up optional per-chat notify_email in <bridge_dir>/chats/<chat_slug>.json."""
    clean = (chat_slug or "").strip()
    if not clean or not CHAT_SLUG_RE.fullmatch(clean):
        return ""
    bridge_dir = os.path.dirname(os.path.abspath(os.path.expanduser(env_path)))
    chat_json = os.path.join(bridge_dir, "chats", f"{clean}.json")
    if not os.path.isfile(chat_json):
        return ""
    try:
        import json
        with open(chat_json, "r", encoding="utf-8") as f:
            obj = json.load(f)
        if isinstance(obj, dict):
            cand = str(obj.get("notify_email") or obj.get("email") or "").strip()
            if cand and EMAIL_RE.fullmatch(cand):
                return cand
    except Exception:
        pass
    return ""


def load_accounts(
    env_path: str,
) -> tuple[dict[str, tuple[str, str]], tuple[str, str] | None, str]:
    """Load all configured Gmail accounts from env_path.

    Returns (accounts_by_lower_email, primary_pair, default_to_address).
    """
    if not os.path.exists(env_path):
        return {}, None, ""
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            if not f.read().strip():
                return {}, None, ""
        parsed = parse_env_file(env_path)
    except OSError:
        return {}, None, ""

    accounts: dict[str, tuple[str, str]] = {}
    primary: tuple[str, str] | None = None

    def _register(addr: str, pwd: str, is_primary: bool = False) -> None:
        nonlocal primary
        a = (addr or "").strip()
        p = (pwd or "").strip()
        if not a or not p or not EMAIL_RE.fullmatch(a):
            return
        accounts[a.lower()] = (a, p)
        if is_primary or primary is None:
            primary = (a, p)

    # 1. Primary GMAIL_ADDRESS / GMAIL_APP_PASSWORD
    _register(
        parsed.get("GMAIL_ADDRESS", ""),
        parsed.get("GMAIL_APP_PASSWORD", ""),
        is_primary=True,
    )

    # 2. Suffixed pairs: GMAIL_ADDRESS_<SUFFIX> / GMAIL_APP_PASSWORD_<SUFFIX>
    for key, val in parsed.items():
        if key.startswith("GMAIL_ADDRESS_"):
            suffix = key[len("GMAIL_ADDRESS_"):]
            if suffix:
                pwd = parsed.get(f"GMAIL_APP_PASSWORD_{suffix}", "")
                _register(val, pwd)

    # 3. Compact multi-account list: GMAIL_ACCOUNTS="a@gmail.com:pass1,b@gmail.com:pass2"
    raw_accounts = parsed.get("GMAIL_ACCOUNTS", "").strip()
    if raw_accounts:
        for entry in re.split(r"[,;]+", raw_accounts):
            entry = entry.strip()
            if ":" not in entry:
                continue
            addr, pwd = entry.split(":", 1)
            _register(addr, pwd)

    default_to = parsed.get("GMAIL_TO_ADDRESS", "").strip()
    if not default_to and primary is not None:
        default_to = primary[0]

    return accounts, primary, default_to


def load_credentials(env_path: str) -> tuple[str, str, str] | None:
    """Return (gmail_address, app_password, to_address) or None if missing/incomplete."""
    _accounts, primary, default_to = load_accounts(env_path)
    if primary is None:
        return None
    return primary[0], primary[1], (default_to or primary[0])


def select_sender_for_recipient(
    accounts: dict[str, tuple[str, str]],
    primary: tuple[str, str],
    to_address: str,
) -> tuple[str, str]:
    """Use the matching .env Gmail account if to_address is configured, else primary."""
    key = (to_address or "").strip().lower()
    if key and key in accounts:
        return accounts[key]
    return primary


def validate_tag(value: str) -> str:
    """Validate --tag as <base_tag> or <base_tag>:<chat_slug>."""
    if ":" in value:
        base_tag, chat_slug = value.split(":", 1)
        if base_tag in ALLOWED_TAGS and CHAT_SLUG_RE.fullmatch(chat_slug):
            return value
    elif value in ALLOWED_TAGS:
        return value
    allowed_str = ", ".join(ALLOWED_TAGS)
    raise argparse.ArgumentTypeError(
        f"Invalid tag {value!r}; expected one of ({allowed_str}) optionally followed by ':<slug>' matching [a-zA-Z0-9_-]+"
    )


def validate_chat(value: str) -> str:
    """Validate --chat as empty or matching [a-zA-Z0-9_-]+."""
    if value == "":
        return ""
    if CHAT_SLUG_RE.fullmatch(value):
        return value
    raise argparse.ArgumentTypeError(
        f"Invalid chat slug {value!r}; expected [a-zA-Z0-9_-]+"
    )


def resolve_tag(tag: str, chat: str = "") -> str:
    """Append :<chat> to tag when chat is provided and tag is not already scoped."""
    clean_chat = (chat or "").strip()
    if clean_chat and ":" not in tag:
        return f"{tag}:{clean_chat}"
    return tag


def build_subject(tag: str, subject_suffix: str, chat: str = "") -> str:
    """Format email subject as '[<tag>] <subject_suffix>' (or '[<tag>:<chat>] <subject_suffix>')."""
    effective_tag = resolve_tag(tag, chat)
    clean_suffix = " ".join((subject_suffix or "").splitlines()).strip()
    if clean_suffix:
        return f"[{effective_tag}] {clean_suffix}"
    return f"[{effective_tag}]"


def resolve_body(body: str | None, body_file: str | None) -> str:
    """Resolve email body from --body, --body-file, or stdin."""
    if body is not None:
        return body
    if body_file is not None:
        with open(body_file, "r", encoding="utf-8") as f:
            return f.read()
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


SMTP_STARTTLS_PORT = 587


def _smtp_execute(address: str, app_password: str, action) -> None:
    """Try Gmail SMTP over SSL (465) and fall back to STARTTLS (587) on connection errors."""
    clean_password = (app_password or "").replace(" ", "").strip()
    pref_port = os.environ.get("GMAIL_SMTP_PORT", "").strip()
    attempts = (
        [("starttls", SMTP_STARTTLS_PORT), ("ssl", SMTP_PORT)]
        if pref_port == "587"
        else [("ssl", SMTP_PORT), ("starttls", SMTP_STARTTLS_PORT)]
    )
    last_exc: Exception | None = None
    for mode, port in attempts:
        try:
            if mode == "ssl":
                with smtplib.SMTP_SSL(SMTP_HOST, port, timeout=30) as server:
                    server.login(address, clean_password)
                    action(server)
                    return
            else:
                with smtplib.SMTP(SMTP_HOST, port, timeout=30) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(address, clean_password)
                    action(server)
                    return
        except smtplib.SMTPAuthenticationError:
            raise
        except (smtplib.SMTPException, OSError) as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc


def verify_gmail_login(address: str, app_password: str) -> None:
    """Verify Gmail SMTP authentication (465 SSL with 587 STARTTLS fallback)."""
    _smtp_execute(address, app_password, lambda _server: None)


def send_gmail(
    address: str,
    app_password: str,
    subject: str,
    body: str,
    to_address: str | None = None,
) -> None:
    """Send an email to to_address (defaulting to address) via Gmail SMTP (465 SSL -> 587 STARTTLS)."""
    recipient = (to_address or "").strip() or address
    msg = EmailMessage()
    msg["From"] = address
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body or "")
    _smtp_execute(address, app_password, lambda server: server.send_message(msg))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send tagged bridge notifications via Gmail SMTP SSL.")
    parser.add_argument(
        "--tag",
        required=False,
        default="",
        help="Notification tag (To-Gemini, AntiGem-Done, AntiGem-Alert, or <tag>:<chat_slug>)",
    )
    parser.add_argument(
        "--chat",
        default="",
        type=validate_chat,
        help="Optional chat routing slug ([a-zA-Z0-9_-]+) appended as [<tag>:<slug>] if --tag has no ':'",
    )
    parser.add_argument("--subject-suffix", default="", help="Text appended after [<tag>]")
    parser.add_argument("--to", default="", help="Explicit recipient email override (precedence over chats/<slug>.json and .env)")
    body_group = parser.add_mutually_exclusive_group()
    body_group.add_argument("--body", default=None, help="Message body text")
    body_group.add_argument("--body-file", default=None, help="Path to file containing message body")
    parser.add_argument("--dry-run", action="store_true", help="Print payload without sending via SMTP")
    parser.add_argument("--verify-only", action="store_true", help="Verify Gmail SMTP SSL login without sending an email")
    parser.add_argument("--strict", action="store_true", help="Exit 1 if .env is missing/incomplete")
    parser.add_argument(
        "--env-file",
        default=os.environ.get("GMAIL_ENV_FILE") or DEFAULT_ENV_PATH,
        help=f"Path to .env file (default: {DEFAULT_ENV_PATH})",
    )
    args = parser.parse_args(argv)
    if not args.verify_only:
        if not args.tag:
            parser.error("--tag is required unless --verify-only is set")
        args.tag = validate_tag(args.tag)
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    env_path = os.path.expanduser(args.env_file)
    accounts, primary, default_to = load_accounts(env_path)

    if args.verify_only:
        if primary is None:
            print(
                f"[gmail_push] Cannot verify: {env_path} is missing GMAIL_ADDRESS / GMAIL_APP_PASSWORD.",
                file=sys.stderr,
            )
            return 1
        explicit_to = (getattr(args, "to", "") or "").strip()
        target = explicit_to if (explicit_to and EMAIL_RE.fullmatch(explicit_to)) else (default_to or primary[0])
        address, app_password = select_sender_for_recipient(accounts, primary, target)
        try:
            verify_gmail_login(address, app_password)
        except smtplib.SMTPAuthenticationError as exc:
            print(
                "[gmail_push] Gmail authentication failed (535). Ensure 2-Step Verification is enabled "
                f"and use a 16-character App Password (not your regular Google password). Details: {exc}",
                file=sys.stderr,
            )
            return 1
        except (smtplib.SMTPException, OSError) as exc:
            print(f"[gmail_push] SMTP connection failed: {exc}", file=sys.stderr)
            return 1
        print(f"[gmail_push] SMTP_AUTH_OK ({address})")
        return 0

    subject = build_subject(args.tag, args.subject_suffix, args.chat)

    try:
        body = resolve_body(args.body, args.body_file)
    except OSError as exc:
        print(f"[gmail_push] Cannot read body file: {exc}", file=sys.stderr)
        return 1

    if primary is None:
        print(
            f"[gmail_push] Setup notice: {env_path} is missing, empty, or lacks "
            "GMAIL_ADDRESS / GMAIL_APP_PASSWORD. Copy ~/.antigem_bridge/.env.example "
            "to ~/.antigem_bridge/.env and configure a Google App Password "
            "(see bridger/skills/bridger/setup-gmail.md).",
            file=sys.stderr,
        )
        if args.dry_run:
            print(f"[gmail_push] DRY RUN (unconfigured): Subject={subject!r}, BodyBytes={len(body.encode('utf-8'))}")
        return 1 if args.strict else 0

    explicit_to = (getattr(args, "to", "") or "").strip()
    if explicit_to and EMAIL_RE.fullmatch(explicit_to):
        to_address = explicit_to
    else:
        chat_slug = args.chat or (args.tag.split(":", 1)[1] if ":" in args.tag else "")
        to_address = resolve_chat_notify_email(chat_slug, args.env_file) or default_to or primary[0]

    address, app_password = select_sender_for_recipient(accounts, primary, to_address)

    if args.dry_run:
        print("[gmail_push] DRY RUN")
        print(f"From: {address}")
        print(f"To: {to_address}")
        print(f"Subject: {subject}")
        print("Body:")
        print(body)
        return 0

    try:
        send_gmail(address, app_password, subject, body, to_address=to_address)
    except (smtplib.SMTPException, OSError) as exc:
        print(f"[gmail_push] Failed to send email: {exc}", file=sys.stderr)
        return 1

    print(f"[gmail_push] Sent {subject!r} from {address} to {to_address}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
