from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "credits.db"
TRACKER_PROFILES_DIR = BASE_DIR / "tracker_profiles"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    TRACKER_PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL,
                email TEXT DEFAULT '',
                profile_dir TEXT NOT NULL,
                profile_mode TEXT NOT NULL DEFAULT 'chrome_default',
                enabled INTEGER NOT NULL DEFAULT 1,
                plan TEXT DEFAULT '',
                credits INTEGER,
                daily_credits_left INTEGER,
                daily_reset_at TEXT DEFAULT '',
                daily_reset_locked INTEGER NOT NULL DEFAULT 0,
                subscription_reset_at TEXT DEFAULT '',
                family_group TEXT DEFAULT '',
                session_credits_used INTEGER NOT NULL DEFAULT 0,
                session_updated_at TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                error_message TEXT DEFAULT '',
                last_checked_at TEXT DEFAULT '',
                UNIQUE(profile_dir, profile_mode)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS credit_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                credits INTEGER,
                daily_credits_left INTEGER,
                plan TEXT DEFAULT '',
                recorded_at TEXT NOT NULL,
                FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        # Safe migrations for existing credits.db
        for table in ("accounts", "credit_history"):
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if "daily_credits_left" not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN daily_credits_left INTEGER")
            if table == "accounts":
                if "daily_reset_at" not in cols:
                    conn.execute("ALTER TABLE accounts ADD COLUMN daily_reset_at TEXT DEFAULT ''")
                if "daily_reset_locked" not in cols:
                    conn.execute("ALTER TABLE accounts ADD COLUMN daily_reset_locked INTEGER NOT NULL DEFAULT 0")
                if "subscription_reset_at" not in cols:
                    conn.execute("ALTER TABLE accounts ADD COLUMN subscription_reset_at TEXT DEFAULT ''")
                if "family_group" not in cols:
                    conn.execute("ALTER TABLE accounts ADD COLUMN family_group TEXT DEFAULT ''")
                if "session_credits_used" not in cols:
                    conn.execute("ALTER TABLE accounts ADD COLUMN session_credits_used INTEGER NOT NULL DEFAULT 0")
                if "session_updated_at" not in cols:
                    conn.execute("ALTER TABLE accounts ADD COLUMN session_updated_at TEXT DEFAULT ''")
        defaults = {
            "flow_url": "https://flow.google.com/?hl=en",
            "headless": "true",
            "cooldown_seconds": "2",
            "timeout_ms": "25000",
            "workflow_mode": "single",
            "active_account_id": "",
            "session_credits_limit": "50",
        }
        for k, v in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v)
            )


def get_settings() -> dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}


def update_settings(updates: dict[str, str]) -> dict[str, str]:
    with get_conn() as conn:
        for k, v in updates.items():
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, str(v)),
            )
    return get_settings()


def _most_recent_daily_reset(raw: str, now_local: datetime | None = None) -> datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    m = re.search(r"(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?)", s, re.IGNORECASE)
    if not m:
        return None
    t_str = re.sub(r"\s+", " ", m.group(1).strip().upper())
    cur = now_local or datetime.now()
    for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M"):
        try:
            parsed_t = datetime.strptime(t_str, fmt).time()
            candidate = datetime.combine(cur.date(), parsed_t)
            if candidate > cur:
                candidate -= timedelta(days=1)
            return candidate
        except ValueError:
            continue
    return None


def _parse_iso_local(raw: str) -> datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            return dt.astimezone().replace(tzinfo=None)
        return dt
    except ValueError:
        return None


def auto_reset_expired_sessions() -> int:
    """Reset session_credits_used to 0 for accounts whose daily_reset_at passed after their last spend."""
    now_local = datetime.now()
    now_utc = utc_now_iso()
    reset_ids: list[int] = []
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, daily_reset_at, session_credits_used, session_updated_at, last_checked_at "
            "FROM accounts WHERE COALESCE(session_credits_used, 0) > 0 AND daily_reset_at != ''"
        ).fetchall()
        for r in rows:
            last_reset = _most_recent_daily_reset(r["daily_reset_at"], now_local)
            if last_reset is None:
                continue
            ref_dt = _parse_iso_local(r["session_updated_at"])
            if ref_dt is None or last_reset > ref_dt:
                reset_ids.append(r["id"])
        if reset_ids:
            placeholders = ",".join("?" for _ in reset_ids)
            conn.execute(
                f"UPDATE accounts SET session_credits_used = 0, session_updated_at = ? WHERE id IN ({placeholders})",
                [now_utc, *reset_ids],
            )
    return len(reset_ids)


def sync_family_daily_usage() -> None:
    """
    For Google Family accounts on Pro/Ultra plans, Flow displays (family_pool + member_daily_left).
    When at least one family member has unused daily credits, max(family_credits) == family_pool + 50,
    so (fam_max - member_credits) reveals how many daily credits that member has already used today.
    Only applies when the member's last_checked_at is after its most recent daily_reset_at.
    """
    now_local = datetime.now()
    now_utc = utc_now_iso()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, family_group, credits, daily_credits_left, daily_reset_at, "
            "session_credits_used, last_checked_at "
            "FROM accounts WHERE enabled = 1 AND status = 'ok' AND credits IS NOT NULL AND credits > 50"
        ).fetchall()

        by_family: dict[str, list[sqlite3.Row]] = {}
        for r in rows:
            fam = (r["family_group"] or "").strip().lower()
            if not fam or fam == "none":
                continue
            lchk = _parse_iso_local(r["last_checked_at"])
            if lchk is None:
                continue
            last_reset = _most_recent_daily_reset(r["daily_reset_at"], now_local)
            if last_reset is not None and last_reset > lchk:
                # Account has already reset since its last scan; don't infer from stale scan data.
                continue
            by_family.setdefault(fam, []).append(r)

        updates: list[tuple[int, str, int]] = []
        for fam_rows in by_family.values():
            if len(fam_rows) < 2:
                continue
            fam_max = max(r["credits"] for r in fam_rows)
            for r in fam_rows:
                inferred = min(50, max(0, fam_max - r["credits"]))
                if inferred > (r["session_credits_used"] or 0):
                    updates.append((inferred, now_utc, r["id"]))
        if updates:
            conn.executemany(
                "UPDATE accounts SET session_credits_used = ?, session_updated_at = ? WHERE id = ?",
                updates,
            )


def list_accounts() -> list[dict[str, Any]]:
    auto_reset_expired_sessions()
    sync_family_daily_usage()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM accounts ORDER BY enabled DESC, id ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_account(account_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM accounts WHERE id = ?", (account_id,)
        ).fetchone()
        return dict(row) if row else None


def upsert_account(
    label: str,
    email: str,
    profile_dir: str,
    profile_mode: str = "chrome_default",
    enabled: bool = True,
) -> dict[str, Any]:
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM accounts WHERE profile_dir = ? AND profile_mode = ?",
            (profile_dir, profile_mode),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE accounts
                SET label = CASE WHEN label = '' THEN ? ELSE label END,
                    email = CASE WHEN ? != '' THEN ? ELSE email END
                WHERE id = ?
                """,
                (label, email, email, existing["id"]),
            )
            acc_id = existing["id"]
        else:
            cur = conn.execute(
                """
                INSERT INTO accounts (label, email, profile_dir, profile_mode, enabled)
                VALUES (?, ?, ?, ?, ?)
                """,
                (label, email, profile_dir, profile_mode, 1 if enabled else 0),
            )
            acc_id = cur.lastrowid
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
        return dict(row)


def update_account_fields(account_id: int, **fields: Any) -> dict[str, Any] | None:
    allowed = {"label", "email", "enabled", "profile_mode", "family_group", "daily_reset_at", "subscription_reset_at", "session_credits_used"}
    clean = {k: v for k, v in fields.items() if k in allowed}
    if not clean:
        return get_account(account_id)
    if "enabled" in clean:
        clean["enabled"] = 1 if clean["enabled"] else 0
    if "session_credits_used" in clean:
        clean["session_credits_used"] = max(0, int(clean["session_credits_used"]))
        clean["session_updated_at"] = utc_now_iso()
    if "daily_reset_at" in clean:
        clean["daily_reset_locked"] = 1 if str(clean["daily_reset_at"]).strip() else 0
    assignments = ", ".join(f"{k} = ?" for k in clean)
    values = list(clean.values()) + [account_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE accounts SET {assignments} WHERE id = ?", values)
    return get_account(account_id)


def record_scan_result(
    account_id: int,
    status: str,
    credits: int | None = None,
    daily_credits_left: int | None = None,
    daily_reset_at: str = "",
    subscription_reset_at: str = "",
    family_group: str = "",
    plan: str = "",
    error_message: str = "",
) -> None:
    now = utc_now_iso()
    with get_conn() as conn:
        if status == "ok":
            conn.execute(
                """
                UPDATE accounts
                SET status = ?, credits = ?, daily_credits_left = ?,
                    daily_reset_at = CASE WHEN daily_reset_locked = 0 AND ? != '' THEN ? ELSE daily_reset_at END,
                    subscription_reset_at = CASE WHEN ? != '' THEN ? ELSE subscription_reset_at END,
                    family_group = CASE WHEN ? != '' THEN ? ELSE family_group END,
                    plan = ?, error_message = '', last_checked_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    credits,
                    daily_credits_left,
                    daily_reset_at,
                    daily_reset_at,
                    subscription_reset_at,
                    subscription_reset_at,
                    family_group,
                    family_group,
                    plan,
                    now,
                    account_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO credit_history (account_id, credits, daily_credits_left, plan, recorded_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (account_id, credits, daily_credits_left, plan, now),
            )
        else:
            conn.execute(
                """
                UPDATE accounts
                SET status = ?, error_message = ?, last_checked_at = ?
                WHERE id = ?
                """,
                (status, error_message, now, account_id),
            )


def delete_account(account_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))


def list_history(limit: int = 100) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT h.id, h.account_id, a.label, a.email, h.credits, h.plan, h.recorded_at
            FROM credit_history h
            JOIN accounts a ON a.id = h.account_id
            ORDER BY h.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def _enrich_account(acc: dict[str, Any] | None) -> dict[str, Any] | None:
    if not acc:
        return None
    out = dict(acc)
    if out.get("profile_mode") == "dedicated" and out.get("profile_dir"):
        out["profile_path"] = str(TRACKER_PROFILES_DIR / out["profile_dir"])
    else:
        out["profile_path"] = ""
    return out


def _is_eligible(acc: dict[str, Any], limit: int) -> bool:
    if not acc.get("enabled") or acc.get("status") != "ok":
        return False
    if acc.get("profile_mode") != "dedicated":
        return False
    if acc.get("credits") is not None and acc["credits"] <= 0:
        return False
    if acc.get("daily_credits_left") is not None and acc["daily_credits_left"] <= 0:
        return False
    if (acc.get("session_credits_used") or 0) >= limit:
        return False
    return True


def get_workflow_state() -> dict[str, Any]:
    settings = get_settings()
    mode = settings.get("workflow_mode", "single")
    if mode not in ("single", "auto_switch"):
        mode = "single"
    try:
        limit = max(1, int(settings.get("session_credits_limit", "50")))
    except ValueError:
        limit = 50
    raw_id = settings.get("active_account_id", "").strip()
    active_id = int(raw_id) if raw_id.isdigit() else None
    active_acc = _enrich_account(get_account(active_id)) if active_id is not None else None
    if active_acc is None:
        active_id = None
    accounts = list_accounts()
    eligible = [_enrich_account(a) for a in accounts if _is_eligible(a, limit)]
    return {
        "workflow_mode": mode,
        "session_credits_limit": limit,
        "active_account_id": active_id,
        "active_account": active_acc,
        "eligible_count": len(eligible),
    }


def _seconds_until_daily_reset(raw: str, now: datetime | None = None) -> float:
    s = (raw or "").strip()
    if not s:
        return float("inf")
    m = re.search(r"(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?)", s, re.IGNORECASE)
    if not m:
        return float("inf")
    t_str = re.sub(r"\s+", " ", m.group(1).strip().upper())
    cur = now or datetime.now()
    for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M"):
        try:
            parsed_t = datetime.strptime(t_str, fmt).time()
            target = datetime.combine(cur.date(), parsed_t)
            if target <= cur:
                target += timedelta(days=1)
            return (target - cur).total_seconds()
        except ValueError:
            continue
    return float("inf")


def _seconds_until_sub_reset(raw: str, now: datetime | None = None) -> float:
    s = (raw or "").strip()
    if not s:
        return float("inf")
    cur = now or datetime.now()
    # Format from scraper: "MM.DD H:MM AM/PM" or "MM.DD"
    m = re.match(r"^(\d{1,2})\.(\d{1,2})(?:\s+(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?))?$", s, re.IGNORECASE)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        t_raw = (m.group(3) or "11:59 PM").strip().upper()
        t_raw = re.sub(r"\s+", " ", t_raw)
        parsed_t = None
        for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M"):
            try:
                parsed_t = datetime.strptime(t_raw, fmt).time()
                break
            except ValueError:
                continue
        if parsed_t is not None:
            for year_offset in (0, 1):
                try:
                    candidate = datetime(cur.year + year_offset, month, day, parsed_t.hour, parsed_t.minute)
                except ValueError:
                    continue
                if (candidate - cur).total_seconds() > -12 * 3600:
                    if candidate <= cur:
                        continue
                    return (candidate - cur).total_seconds()
            try:
                candidate = datetime(cur.year + 1, month, day, parsed_t.hour, parsed_t.minute)
                return max(0.0, (candidate - cur).total_seconds())
            except ValueError:
                return float("inf")
    # Fallback formats like "Dec 15, 2026"
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            return max(0.0, (dt - cur).total_seconds())
        except ValueError:
            continue
    return float("inf")


def _nearest_reset_sort_key(acc: dict[str, Any], now: datetime | None = None) -> tuple[float, float, float, int, int, int]:
    cur = now or datetime.now()
    d_sec = _seconds_until_daily_reset(acc.get("daily_reset_at", ""), cur)
    s_sec = _seconds_until_sub_reset(acc.get("subscription_reset_at", ""), cur)
    nearest = min(d_sec, s_sec)
    return (
        nearest,
        d_sec,
        s_sec,
        acc.get("session_credits_used") or 0,
        -(acc.get("credits") if acc.get("credits") is not None else 0),
        acc["id"],
    )


def select_next_account(
    exclude_account_id: int | None = None,
    exclude_account_ids: list[int] | None = None,
) -> dict[str, Any] | None:
    settings = get_settings()
    try:
        limit = max(1, int(settings.get("session_credits_limit", "50")))
    except ValueError:
        limit = 50
    excluded = set(exclude_account_ids or [])
    if exclude_account_id is not None:
        excluded.add(exclude_account_id)
    accounts = list_accounts()
    candidates = [
        a for a in accounts
        if _is_eligible(a, limit) and a["id"] not in excluded
    ]
    if not candidates:
        return None
    now = datetime.now()
    candidates.sort(key=lambda a: _nearest_reset_sort_key(a, now))
    chosen = _enrich_account(candidates[0])
    if chosen:
        update_settings({"active_account_id": str(chosen["id"])})
    return chosen


def record_session_spend(
    account_id: int,
    credits_spent: int,
    exclude_account_ids: list[int] | None = None,
) -> dict[str, Any]:
    auto_reset_expired_sessions()
    spent = max(0, int(credits_spent))
    now_utc = utc_now_iso()
    with get_conn() as conn:
        if spent > 0:
            conn.execute(
                """
                UPDATE accounts
                SET session_credits_used = COALESCE(session_credits_used, 0) + ?,
                    session_updated_at = ?,
                    credits = CASE WHEN credits IS NOT NULL THEN MAX(0, credits - ?) ELSE credits END,
                    daily_credits_left = CASE WHEN daily_credits_left IS NOT NULL THEN MAX(0, daily_credits_left - ?) ELSE daily_credits_left END
                WHERE id = ?
                """,
                (spent, now_utc, spent, spent, account_id),
            )
    acc = _enrich_account(get_account(account_id))
    wf = get_workflow_state()
    limit = wf["session_credits_limit"]
    exhausted = False
    if acc:
        if (acc.get("session_credits_used") or 0) >= limit:
            exhausted = True
        if acc.get("credits") is not None and acc["credits"] <= 0:
            exhausted = True
        if acc.get("daily_credits_left") is not None and acc["daily_credits_left"] <= 0:
            exhausted = True

    switched = False
    next_acc = acc
    if wf["workflow_mode"] == "auto_switch" and exhausted:
        candidate = select_next_account(
            exclude_account_id=account_id,
            exclude_account_ids=exclude_account_ids,
        )
        if candidate:
            switched = True
            next_acc = candidate

    return {
        "previous_account": acc,
        "switched": switched,
        "active_account": next_acc,
        "workflow_mode": wf["workflow_mode"],
        "session_credits_limit": limit,
        "exhausted": exhausted,
    }


def reset_session_usage(account_id: int | None = None) -> None:
    now_utc = utc_now_iso()
    with get_conn() as conn:
        if account_id is not None:
            conn.execute("UPDATE accounts SET session_credits_used = 0, session_updated_at = ? WHERE id = ?", (now_utc, account_id))
        else:
            conn.execute("UPDATE accounts SET session_credits_used = 0, session_updated_at = ?", (now_utc,))
