# Google Flow Credits Tracker — Setup & User Guide

A lightweight local dashboard for tracking **Google Flow** credits, **50 daily credit** usage, **linked Google Family** groups, and **reset times** across multiple Google accounts.

- Runs **sequentially** (one headless Chrome instance at a time) and **closes each browser immediately** after checking so it won't lag your computer.
- Uses **isolated tracker profiles** (`tracker_profiles/`) so your main Chrome browser can stay open without profile lock conflicts.

---

## Requirements (Windows)
1. **Google Chrome** installed (`C:\Program Files\Google\Chrome\Application\chrome.exe`).
2. **Python 3.10+** installed (with **"Add Python to PATH"** checked during installation).

---

## First-Time Setup & Launch

1. Open the `flow-credits-tracker` folder.
2. Double-click **`start.bat`**.
   - On the very first run, it will automatically create a local Python environment (`.venv`) and install the required packages (`fastapi`, `uvicorn`, `playwright`).
   - Once started, keep the terminal window open while using the tracker.
3. Your browser will open **`http://127.0.0.1:8766`** automatically.

*(Manual setup alternative if you prefer PowerShell/CMD:)*
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\uvicorn.exe app:app --host 127.0.0.1 --port 8766
```

---

## How to Use

### 1. Add / Discover Accounts
- On startup, the tracker auto-discovers existing Chrome profile names/emails from your PC (unchecked by default).
- You can also click **`+ Dedicated Account`** to add any account manually.

### 2. Sign In (One-Time Per Account)
1. Click **`Sign In`** on an account row.
2. A clean Chrome window will open to Google Flow—sign into that Google account.
3. Once you see your Flow workspace, **close that Chrome window** manually.
   - The tracker will automatically check that account's credits right after you close the window.

### 3. Scan Credits
- Check the **`Use`** box next to the accounts you want to track.
- Click **`Scan Enabled`** (top right) to check all enabled accounts one by one, or click **`Check`** on a single row.
- Click **`Cancel Scan`** anytime to stop after the current account.
- You can also double-click **`scan.bat`** to run a scan from the terminal without opening the dashboard.

### 4. Filter, Sort & Edit Reset Times
- **Filter by Family:** Use the family buttons above the table (`All`, individual family names, `Unassigned`).
- **Sort by:** `Nearest Expiring Reset` (default), `Daily Reset Time`, `Family`, `Credits (High → Low)`, `Credits (Low → High)`, or `Account (A → Z)`.
- **Custom Reset Times:** Click any time (or `+ Daily reset` / `+ Sub reset`) in the **Resets** column to set or lock a custom reset time. Locked daily reset times are preserved across future scans.

### 5. Workflow Modes (Single Account vs. Auto-Switch)
- **Single Account (Consistency):** Keeps `flow-mcp` on your selected **ACTIVE** account (`Set Active` button) for projects that require character or asset continuity.
- **Auto-Switch (50 Credits · Clips Only):** Automatically selects the enabled `OK` account with the **nearest expiring reset** and rotates to the next account after **50 credits** are used—without changing your video quality or generation settings.
- Use **`Switch Next`** to rotate manually or **`Reset 50-Credit Counters`** to clear session counters.

---

## Sharing This App Safely

> **IMPORTANT:** Never share your personal `credits.db` or `tracker_profiles/` folder—they contain your email addresses and active Google login cookies.

When sharing this app with someone else, **only include**:
- `app.py`
- `db.py`
- `scraper.py`
- `chrome_profiles.py`
- `scan.py`
- `requirements.txt`
- `start.bat`
- `scan.bat`
- `static/index.html`
- `INSTRUCTIONS.md`
- `README.md`
- `docs/`
- `.gitignore`

**Do NOT share:**
- `credits.db`
- `tracker_profiles/`
- `.venv/`
- `__pycache__/`
