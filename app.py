from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import db
from chrome_profiles import discover_chrome_profiles, is_chrome_running
from scraper import check_account_credits, open_login_window

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Google Flow Credits Tracker")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

_scan_lock = threading.Lock()
_cancel_event = threading.Event()
_active_logins: set[int] = set()
_login_lock = threading.Lock()
_scan_state: dict[str, Any] = {
    "running": False,
    "current": 0,
    "total": 0,
    "current_label": "",
    "last_finished_at": "",
}


@app.on_event("startup")
def on_startup() -> None:
    db.init_db()
    # Migrate any legacy chrome_default rows (blocked by Chrome 136+ remote-debugging policy) to dedicated
    with db.get_conn() as conn:
        conn.execute(
            """
            UPDATE accounts
            SET profile_mode = 'dedicated',
                status = CASE WHEN status IN ('locked', 'error') THEN 'pending' ELSE status END,
                error_message = CASE WHEN status IN ('locked', 'error') THEN '' ELSE error_message END
            WHERE profile_mode = 'chrome_default'
            """
        )
    if not db.list_accounts():
        for prof in discover_chrome_profiles():
            db.upsert_account(
                label=prof["label"],
                email=prof["email"],
                profile_dir=prof["profile_dir"],
                profile_mode="dedicated",
                enabled=False,
            )


class AccountCreate(BaseModel):
    label: str
    email: str = ""


class AccountPatch(BaseModel):
    label: str | None = None
    enabled: bool | None = None
    profile_mode: str | None = None
    family_group: str | None = None
    daily_reset_at: str | None = None
    subscription_reset_at: str | None = None


class ScanRequest(BaseModel):
    account_id: int | None = None


class SettingsPatch(BaseModel):
    flow_url: str | None = None
    headless: bool | None = None
    cooldown_seconds: int | None = None
    timeout_ms: int | None = None


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/accounts")
def get_accounts() -> dict[str, Any]:
    accounts = db.list_accounts()
    ok_accounts = [a for a in accounts if a["status"] == "ok"]
    # Avoid double-counting shared family monthly pools:
    # For a family where members show >50 credits (shared pool + daily), count the family pool once (max).
    # When all members are <=50 (shared pool depleted), sum each member's individual daily credits.
    total_credits = 0
    by_family: dict[str, list[dict[str, Any]]] = {}
    for a in ok_accounts:
        fam = (a.get("family_group") or "").strip().lower()
        if not fam or fam == "none":
            total_credits += a["credits"] or 0
        else:
            by_family.setdefault(fam, []).append(a)
    for fam_accs in by_family.values():
        vals = [a["credits"] or 0 for a in fam_accs]
        if any(v > 50 for v in vals):
            total_credits += max(vals)
        else:
            total_credits += sum(vals)

    daily_accounts = [a for a in ok_accounts if a.get("daily_credits_left") is not None]
    total_daily_left = sum(a["daily_credits_left"] for a in daily_accounts)
    total_daily_cap = len(daily_accounts) * 50
    ok_count = len(ok_accounts)
    needs_login = sum(1 for a in accounts if a["status"] == "needs_login")
    return {
        "accounts": accounts,
        "summary": {
            "total_credits": total_credits,
            "total_daily_left": total_daily_left,
            "total_daily_cap": total_daily_cap,
            "total_accounts": len(accounts),
            "enabled_accounts": sum(1 for a in accounts if a["enabled"]),
            "ok_count": ok_count,
            "needs_login_count": needs_login,
            "chrome_running": is_chrome_running(),
        },
        "settings": db.get_settings(),
        "scan": dict(_scan_state),
    }


@app.post("/api/accounts/discover")
def discover_accounts() -> dict[str, Any]:
    profiles = discover_chrome_profiles()
    added_or_updated = 0
    for prof in profiles:
        db.upsert_account(
            label=prof["label"],
            email=prof["email"],
            profile_dir=prof["profile_dir"],
            profile_mode="dedicated",
            enabled=False,
        )
        added_or_updated += 1
    return {"discovered": added_or_updated}


@app.post("/api/accounts")
def create_dedicated_account(payload: AccountCreate) -> dict[str, Any]:
    slug = re.sub(r"[^a-z0-9]+", "-", payload.label.lower()).strip("-") or "account"
    slug = f"{slug}-{int(time.time()) % 10000}"
    acc = db.upsert_account(
        label=payload.label.strip(),
        email=payload.email.strip(),
        profile_dir=slug,
        profile_mode="dedicated",
        enabled=True,
    )
    return acc


@app.patch("/api/accounts/{account_id}")
def patch_account(account_id: int, payload: AccountPatch) -> dict[str, Any]:
    updates = payload.model_dump(exclude_none=True)
    if "profile_mode" in updates and updates["profile_mode"] not in ("chrome_default", "dedicated"):
        raise HTTPException(status_code=400, detail="Invalid profile_mode")
    acc = db.update_account_fields(account_id, **updates)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    return acc


@app.delete("/api/accounts/{account_id}")
def remove_account(account_id: int) -> dict[str, bool]:
    db.delete_account(account_id)
    return {"ok": True}


@app.patch("/api/settings")
def patch_settings(payload: SettingsPatch) -> dict[str, str]:
    updates = {}
    if payload.flow_url is not None:
        updates["flow_url"] = payload.flow_url.strip()
    if payload.headless is not None:
        updates["headless"] = "true" if payload.headless else "false"
    if payload.cooldown_seconds is not None:
        updates["cooldown_seconds"] = str(max(0, min(30, payload.cooldown_seconds)))
    if payload.timeout_ms is not None:
        updates["timeout_ms"] = str(max(10000, min(60000, payload.timeout_ms)))
    return db.update_settings(updates)


def _run_scan_worker(targets: list[dict[str, Any]]) -> None:
    settings = db.get_settings()
    flow_url = settings.get("flow_url", "https://labs.google/fx/tools/flow")
    headless = settings.get("headless", "true").lower() == "true"
    cooldown = int(settings.get("cooldown_seconds", "2"))
    timeout_ms = int(settings.get("timeout_ms", "25000"))

    _scan_state["running"] = True
    _scan_state["current"] = 0
    _scan_state["total"] = len(targets)
    _scan_state["current_label"] = ""

    try:
        for idx, acc in enumerate(targets, start=1):
            if _cancel_event.is_set():
                break
            _scan_state["current"] = idx
            _scan_state["current_label"] = acc["label"]

            result = check_account_credits(
                acc,
                flow_url=flow_url,
                headless=headless,
                timeout_ms=timeout_ms,
            )
            db.record_scan_result(
                account_id=acc["id"],
                status=result["status"],
                credits=result["credits"],
                daily_credits_left=result.get("daily_credits_left"),
                daily_reset_at=result.get("daily_reset_at", ""),
                subscription_reset_at=result.get("subscription_reset_at", ""),
                family_group=result.get("family_group", ""),
                plan=result["plan"],
                error_message=result["error_message"],
            )

            if idx < len(targets) and not _cancel_event.is_set() and cooldown > 0:
                time.sleep(cooldown)
    finally:
        _scan_state["running"] = False
        _scan_state["current_label"] = ""
        _scan_state["last_finished_at"] = db.utc_now_iso()
        _cancel_event.clear()
        _scan_lock.release()


@app.post("/api/scan")
def start_scan(payload: ScanRequest | None = None) -> dict[str, Any]:
    if not _scan_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A scan is already running.")

    try:
        if payload and payload.account_id is not None:
            acc = db.get_account(payload.account_id)
            if not acc:
                _scan_lock.release()
                raise HTTPException(status_code=404, detail="Account not found")
            targets = [acc]
        else:
            targets = [a for a in db.list_accounts() if a["enabled"]]
            if not targets:
                _scan_lock.release()
                raise HTTPException(status_code=400, detail="No enabled accounts to scan.")

        _cancel_event.clear()
        thread = threading.Thread(target=_run_scan_worker, args=(targets,), daemon=True)
        thread.start()
        return {"started": True, "total": len(targets)}
    except HTTPException:
        raise
    except Exception as exc:
        _scan_lock.release()
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/scan/cancel")
def cancel_scan() -> dict[str, bool]:
    _cancel_event.set()
    return {"cancelling": True}


@app.get("/api/scan/status")
def scan_status() -> dict[str, Any]:
    return dict(_scan_state)


@app.post("/api/accounts/{account_id}/login")
def login_account(account_id: int) -> dict[str, Any]:
    acc = db.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    if acc["profile_mode"] != "dedicated":
        raise HTTPException(
            status_code=400,
            detail="Switch this account to Dedicated mode (or add a Dedicated account) to sign in via the tracker.",
        )
    with _login_lock:
        if account_id in _active_logins:
            raise HTTPException(
                status_code=409,
                detail="A Sign In window for this account is already open. Check your taskbar or close it first.",
            )
        _active_logins.add(account_id)

    settings = db.get_settings()
    flow_url = settings.get("flow_url", "https://labs.google/fx/tools/flow")

    def _run_login() -> None:
        try:
            open_login_window(acc, flow_url)
            # Automatically check credits once the user closes the Sign In window
            headless = settings.get("headless", "true").lower() == "true"
            timeout_ms = int(settings.get("timeout_ms", "25000"))
            result = check_account_credits(
                acc, flow_url=flow_url, headless=headless, timeout_ms=timeout_ms
            )
            db.record_scan_result(
                account_id=acc["id"],
                status=result["status"],
                credits=result["credits"],
                daily_credits_left=result.get("daily_credits_left"),
                daily_reset_at=result.get("daily_reset_at", ""),
                subscription_reset_at=result.get("subscription_reset_at", ""),
                family_group=result.get("family_group", ""),
                plan=result["plan"],
                error_message=result["error_message"],
            )
        finally:
            with _login_lock:
                _active_logins.discard(account_id)

    thread = threading.Thread(target=_run_login, daemon=True)
    thread.start()
    return {"launched": True}


@app.get("/api/history")
def get_history(limit: int = 50) -> dict[str, Any]:
    return {"history": db.list_history(limit=limit)}
