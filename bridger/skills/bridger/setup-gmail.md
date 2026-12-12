# Gmail Notification & Bridge MCP Setup

AntiGem Bridge runs in **Timer Mode (`# NOTIFY: none`) by default**. You can enable email push notifications per task with `# NOTIFY: email`, batch fan-in with `# BATCH: <batch_id> <total>`, hop tracking with `# HOP: <current>/<max>`, and agent-to-Gemini pushes via `gemini_bridge_mcp`.

## 1. Create a Google App Password

1. Open your Google Account **Security** settings (`https://myaccount.google.com/security`).
2. Ensure **2-Step Verification** is enabled.
3. Open **App passwords** (`https://myaccount.google.com/apppasswords`), create a new app password (for example, `Bridger`), and copy the 16-character password.

> **Browser MCP tip:** If your local agent has a **Browser MCP** enabled (such as AntiGem's built-in Browser MCP, Playwright MCP, or Chrome DevTools MCP), it can open `https://myaccount.google.com/apppasswords`, create the `Bridger` App Password, and save it straight to `~/.antigem_bridge/.env` (`chmod 600`)—pausing only if Google asks for your password or 2FA.

## 2. Configure `~/.antigem_bridge/.env`

Copy the template and restrict its file permissions:

```bash
cp ~/.antigem_bridge/.env.example ~/.antigem_bridge/.env
chmod 600 ~/.antigem_bridge/.env
```

Edit `~/.antigem_bridge/.env` and set your Gmail address and App Password:

```env
GMAIL_ADDRESS=yourname@gmail.com
GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
```

Verify SMTP login without sending an email, or test dry-run formatting:

```bash
python3 ~/.antigem_bridge/gmail_push.py --verify-only
python3 ~/.antigem_bridge/gmail_push.py --tag AntiGem-Done --subject-suffix "Test" --body "Hello from AntiGem Bridge" --dry-run
```

> If `~/.antigem_bridge/.env` is missing or empty, `gmail_push.py` prints a setup notice to stderr and exits `0` (so tasks are never blocked) unless `--strict` is passed.

## 3. Task Header Protocol

Optional headers near the top of `.md`/`.txt` task files (any order, outside code fences):

```markdown
# AGENT: agy
# PROJECT: gemini-bridge
# NOTIFY: email
# HOP: 1/3
# BATCH: batch_01 3
```

- `# NOTIFY: none` (default): Timer Mode; uploads `*_result.md` to `gdrive:AntiGem_Bridge/outbox/` with no email.
- `# NOTIFY: email`: Sends `[AntiGem-Done]` (or `[AntiGem-Alert]` if the UI bridge failed before producing agent output) after uploading `*_result.md` to Drive.
- `# BATCH: <batch_id> <total>`: Holds email notifications in `~/.antigem_bridge/batches/<batch_id>/` until `completed >= total`, then sends one consolidated `[AntiGem-Done]` summary email.
- `# HOP: <current>/<max>`: Tracks multi-hop handoffs in results and notification summaries.

## 4. Optional: Jarvis Routing Rule

In the AntiGem app, open **Settings → Jarvis → Personality & you** and optionally add a rule such as:

```text
When a user or bridge task asks to notify Gemini or escalate a blocker, call `send_to_gemini` (for normal handoffs/updates) or `send_gemini_alert` (for urgent errors/failures) from `gemini_bridge_mcp`.
```
