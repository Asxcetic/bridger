# Bridger — Turn Any Cloud Chatbot into a Local Autonomous Agent

**Type a prompt in Gemini, Claude, or ChatGPT—and your phone or PC actually does the work.**

> [!TIP]
> **Highlight:** Use frontier cloud models (including **Gemini Neon**) to drive **Antigravity, Claude Code, Codex, OpenCode, and AntiGem** right on your device—with **no VPS, no port forwarding, and no webhooks. Just Google Drive.**

---

> [!IMPORTANT]
> ### Instructions for AI Agents & Assistants (Read This First!)
> If a user pasted this repository link to you and asked you to set up **Bridger**, follow the guide that matches **where you are running**—do not ask the user to manually type terminal commands if you can run them for them:
>
> - **Local Agentic CLIs, Mobile IDEs & Terminal Agents** *(AntiGem, Antigravity / `agy`, Claude Code, OpenAI Codex CLI, OpenCode, Cursor, Windsurf, Cline, Aider, etc.)*:
>   👉 **Read and follow [`SETUP_LOCAL.md`](SETUP_LOCAL.md)** from start to finish.
> - **Cloud AI Chatbots, Cloud Agents & Wrappers with Google Drive access** *(Gemini, Claude, ChatGPT, or any cloud assistant/wrapper connected to Google Drive)*:
>   👉 **Read and follow [`SETUP_CLOUD.md`](SETUP_CLOUD.md)** from start to finish.
>   *(If you cannot open GitHub URLs directly, read `AntiGem_Bridge/bridger-setup/SETUP_CLOUD.md` from the user's Google Drive instead.)*

---

## What You Get (Key Features)

* **Your cloud chatbot actually gets things done:** Send a message from Gemini, Claude, or ChatGPT anywhere you are, and your phone or PC writes code, edits real projects, builds apps, and uses local tools for you.
* **Works with the AI you already use:** Pair any Google Drive-connected cloud chatbot (Gemini, Claude, ChatGPT) with your favorite local coding CLI (Antigravity, Claude Code, Codex, OpenCode, or AntiGem)—and switch CLIs anytime.
* **Zero servers, zero port forwarding, zero monthly VPS bills:** Everything syncs quietly through your own Google Drive. No tunnels, no webhooks, and no complex networking.
* **Built-in `agent-harness` discipline for cloud chats:** Ships with a generic cloud-side `agent-harness` skill (5-stage Inspect → Plan → Execute → Verify → Ledger loop, `plan`/`default`/`auto` modes, context-budget pointer demotion, and 2-failure re-plan triggers) so your cloud AI works with IDE/CLI-grade rigor by default.
* **Built-in safety nets while you're away:** Automatically saves a clean restore point before editing your code, blocks dangerous commands, and stops itself instead of burning tokens if it gets stuck repeating the same error.
* **Wakes your cloud chat fast with a 1-line ping (or runs Drive-only):** Recommended **Email mode** (`EMAIL_FORMAT=minimal`) sends only a tiny 1-line Gmail wake-up ping pointing straight to your project's live `BOARD.json` / receipt on Drive, keeping token usage ultra-low—or use **Drive-only mode** if you want zero Gmail setup.
* **Built-in Setup & Health Wizard (`/setup` + `bridger_setup.py doctor`):** Includes a local web wizard at `http://127.0.0.1:8788/setup` and an 8-layer diagnostic CLI (`bridger_setup.py doctor`) with 1-click Google Cloud OAuth JSON import and live Gmail SMTP verification.
* **Clean, fast shared workspace (`BOARD.json` + 24h auto-archive):** Each project keeps one tiny living state file plus compact JSON receipts, while old `outbox/` logs archive automatically every 24 hours so fresh chats stay fast.
* **Run multiple tasks at once without file conflicts:** Kick off several jobs in parallel—each task stays safely isolated so nothing gets overwritten.
* **Simple mobile control panel:** Check status and pick which cloud chat you want to message from a clean Target Chat dropdown right on your device.

---

## Set Up Bridger in 2 Copy-Pastes (No Manual Commands)

You don't need to memorize commands or edit config files by hand. Just paste two short prompts—one on your device, and one in your cloud chatbot.

### Step 1: Set Up Your Phone or PC (Local Side)

Open **AntiGem** (or **Claude Code, Codex, OpenCode, or Antigravity**), start a new chat, and paste this:

> ```text
> Set up Bridger on this device by following https://github.com/Saleem7x3/bridger/blob/main/SETUP_LOCAL.md step by step. Ask me which default CLI and reply mode I want, handle all setup automatically, and pause only when you need my Google sign-in or approval.
> ```

*(Using AntiGem's plugin menu instead? Go to **Settings → Custom AntiGem Plugins → Repositories**, add `Saleem7x3/bridger`, tap **Install**, then open a chat with `/plu:bridger:bridger` and ask it to set Bridger up for you.)*

**What you'll be asked to tap during Step 1:**
1. **Pick your preferences:** Choose your default local CLI (Antigravity, Claude Code, Codex, or OpenCode) and your reply mode (**Email** with `EMAIL_FORMAT=minimal` is recommended for instant 1-line wake-ups; choose **Drive-only** if you want to skip Gmail setup).
2. **Sign in to Google Drive once:** A Google login page will open so Bridger (`rclone`) can create your `AntiGem_Bridge` folder. **Sign in with the exact same Google account you use in your cloud chatbot.** *(If Google shows `Error 403: rate_limit_exceeded`, open `http://127.0.0.1:8788/setup` or let your local AI guide you through a personal Google Cloud OAuth Client ID—it takes ~2 minutes and fixes 403 permanently.)*
3. **Gmail App Password (for recommended Email mode / alerts):** Google requires a 16-character **App Password** instead of your regular password (turn on **2-Step Verification** in your Google Account → open `https://myaccount.google.com/apppasswords` → create one named **Bridger**).

*(Prefer running it yourself? Clone the repo and run `./install.sh`, then open `http://127.0.0.1:8788/setup` in your browser.)*

---

### Step 2: Connect Your Cloud Chatbot (Cloud Side)

Now open **Gemini, Claude, or ChatGPT** (signed into the **same Google account** with Google Drive connected) and paste this:

> ```text
> Set up Bridger for this cloud account by following https://github.com/Saleem7x3/bridger/blob/main/SETUP_CLOUD.md step by step.
> ```

**If your cloud chatbot says it can't open GitHub links**, paste this instead (Step 1 automatically mirrored the setup files into your Drive!):

> ```text
> Read AntiGem_Bridge/bridger-setup/SETUP_CLOUD.md from my Google Drive and follow it step by step to set up Bridger.
> ```

Your cloud AI will automatically find your `AntiGem_Bridge` folder, save its Bridger skills, register your chat, and run a quick live test to confirm your phone responds.

---

### Step 3: Start Using It!

Once the test succeeds, you can talk to your cloud chatbot normally—for example:
- *"Check my local projects folder and summarize what's in there."*
- *"Run the tests on my app and fix any failures."*
- *"Check my phone's battery and recent notes."*

---

## Quick Troubleshooting & Watch-Outs

| Common Snag | Why It Happens | Quick Fix |
| --- | --- | --- |
| **Google shows `Error 403: rate_limit_exceeded` during Drive login** | `rclone`'s shared global OAuth app hit Google's sign-in rate limit (switching Gmail accounts won't bypass it). | Open `http://127.0.0.1:8788/setup` → **Step 2 → "Got Error 403?"** and connect a free personal Google Cloud **Desktop app** Client ID (or let your local AI set it up via Browser MCP). |
| **Google says *"rclone already has some access"* or *"Google hasn't verified this app"*** | You authorized `rclone` before, or you're using your own unverified personal Google Cloud test app. | Tap **Continue** (both are normal). To revoke prior `rclone` access anytime, visit `https://myaccount.google.com/connections`. |
| **AntiGem's Marketplace Google Drive plugin didn't connect Bridger** | AntiGem's `gdrive` plugin is a separate interactive tool and its `4/0A...` code can't be used by `rclone`. | Connect Drive through `rclone` via `http://127.0.0.1:8788/setup` or `python3 ~/.antigem_bridge/bridger_setup.py auth-drive`. |
| **Tasks run twice or emails go to the wrong inbox** | Your phone's Drive login and your cloud chatbot are on two different Google accounts. | Sign in to Drive on your device with the **same Google account** your cloud chatbot uses. |
| **Gmail notifications fail to log in** | Google blocks regular passwords for automated sign-in. | Turn on **2-Step Verification** in Google Account Security and generate a 16-character **App Password**. |
| **Cloud chatbot can't read GitHub** | Some cloud chat sessions block direct GitHub browsing. | Tell it: *"Read `AntiGem_Bridge/bridger-setup/SETUP_CLOUD.md` from my Google Drive."* |
| **Phone stops replying when the screen turns off** | Android battery saver pauses background apps. | Allow unrestricted background battery usage for AntiGem in Android Settings. |
| **Keeping your account safe** | Your local `.env` holds your personal credentials. | Never share or upload your `.env` or token files. |

---

## Keeping Bridger Updated

- **In AntiGem:** Open **Settings → Custom AntiGem Plugins** and tap **Update** on **Bridger** (your settings and `.env` stay intact).
- **In your cloud chatbot:** Tell it *"Check `Saleem7x3/bridger` and update my Bridger skills to the latest version."*
