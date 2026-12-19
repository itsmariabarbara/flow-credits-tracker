# Google Flow Credits Tracker

A lightweight local dashboard and API for tracking **Google Flow** credits, **50 daily credit** usage, **linked Google Family** pools, **reset times**, and **workflow-aware account rotation** across multiple Google accounts.

![Google Flow Credits Tracker Dashboard](docs/dashboard.png)

---

## Features

- **Multi-Account Credit & Reset Tracking**: Tracks total credits, 50-credit daily usage, plan tier (`Google AI Pro`, `Google AI Ultra`, `Free`), daily reset times, and subscription renewal dates across any number of Google accounts.
- **Sequential, Low-RAM Scanner**: Launches one isolated Chrome profile at a time (`tracker_profiles/`), blocks heavy media/image/font assets during scans, and closes each browser immediately after checking.
- **Google Family Pool Deduplication**: Groups accounts by Google Family and avoids double-counting shared monthly pools in the total credits summary.
- **Nearest Expiring Reset Priority**: Automatically sorts and selects accounts whose daily or subscription credits expire/reset soonest so expiring credits are used first.
- **Generation Workflow Modes** (for `flow-mcp` integration):
  - **Single Account (Consistency)**: Stays on the active account for character, asset, and project continuity.
  - **Auto-Switch (50 Credits · Clips Only)**: Automatically rotates to the next eligible account with the nearest expiring reset once 50 session credits are spent—without altering your video quality, model, or duration settings.
- **One-Time Isolated Sign-In**: Sign into each account once via the built-in **Sign In** button without conflicting with your everyday Chrome browser.

---

## Quick Start (Windows)

### Requirements
- **Windows 10/11**
- **Google Chrome** installed (`C:\Program Files\Google\Chrome\Application\chrome.exe`)
- **Python 3.10+** (with **Add Python to PATH** enabled)

### Launch
1. Clone this repository and open the folder.
2. Double-click **`start.bat`**.
   - On the first run, it automatically creates `.venv`, installs dependencies (`fastapi`, `uvicorn`, `playwright`), and opens **`http://127.0.0.1:8766`**.
3. Keep the terminal window open while using the dashboard.

*(Manual launch alternative:)*
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\uvicorn.exe app:app --host 127.0.0.1 --port 8766
```

*(Headless CLI scan without opening the UI:)*
Double-click **`scan.bat`** or run `.\.venv\Scripts\python.exe scan.py`.

---

## How to Use

1. **Add or Discover Accounts**:
   - Click **`Discover Chrome Profiles`** to import existing Chrome profile names/emails, or **`+ Dedicated Account`** to create a fresh profile slot.
2. **Sign In (One-Time Per Account)**:
   - Click **`Sign In`** on an account row, log into Google Flow in the Chrome window that opens, then close that window—the tracker will automatically scan that account's credits.
3. **Scan Credits**:
   - Check **`Use`** on the accounts you want to track and click **`Scan Enabled`** (or **`Check`** on a single row).
4. **Choose Workflow Mode**:
   - **Single Account (Consistency)**: Use for multi-scene stories or comics that require the same Flow project/assets. Click **`Set Active`** on the account you want to use.
   - **Auto-Switch (50 Credits · Clips Only)**: Use for standalone clips. The tracker picks the enabled `OK` account with the nearest expiring reset and rotates automatically after 50 credits are used.
   - Use **`Switch Next`** to manually advance to the next account, or **`Reset 50-Credit Counters`** to clear session usage counters.

---

## API Reference

The local FastAPI server (`http://127.0.0.1:8766`) exposes:

| Endpoint | Method | Description |
| --- | --- | --- |
| `/api/accounts` | `GET` | List accounts, family-deduplicated summary, settings, workflow state, and scan status |
| `/api/accounts` | `POST` | Create a new dedicated tracker account |
| `/api/accounts/{id}` | `PATCH` | Update `label`, `enabled`, `family_group`, `daily_reset_at`, `subscription_reset_at` |
| `/api/accounts/{id}/login` | `POST` | Open a dedicated Chrome window for one-time sign-in |
| `/api/scan` | `POST` | Scan all enabled accounts (or `{ "account_id": id }`) |
| `/api/workflow` | `GET` / `PATCH` | Read or update `workflow_mode` (`single` / `auto_switch`), `active_account_id`, `session_credits_limit` |
| `/api/workflow/select-next` | `POST` | Select the next eligible account prioritized by nearest expiring reset |
| `/api/workflow/record-spend` | `POST` | Record credits spent on an account and auto-switch at the 50-credit limit |
| `/api/workflow/reset-usage` | `POST` | Reset session credit counters |

---

## Project Structure

```text
flow-credits-tracker/
├── app.py               # FastAPI server & background scan worker
├── db.py                # SQLite schema, credit history & nearest-reset rotation logic
├── scraper.py           # Sequential Playwright Chrome credit & reset-time scraper
├── chrome_profiles.py   # Local Chrome profile discovery
├── scan.py              # CLI batch scanner
├── static/index.html    # Web dashboard UI
├── docs/dashboard.png   # Dashboard screenshot
├── start.bat            # Windows launcher
├── scan.bat             # Windows CLI scan launcher
├── requirements.txt     # Python dependencies
└── INSTRUCTIONS.md      # Detailed setup & sharing guide
```

---

## Privacy & Security

`credits.db` and `tracker_profiles/` are excluded via `.gitignore`. Never commit or share them—they contain your email addresses and active Google login sessions.
