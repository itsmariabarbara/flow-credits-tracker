from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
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
        defaults = {
            "flow_url": "https://labs.google/fx/tools/flow",
            "headless": "true",
            "cooldown_seconds": "2",
            "timeout_ms": "25000",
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


def list_accounts() -> list[dict[str, Any]]:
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
    allowed = {"label", "email", "enabled", "profile_mode", "family_group", "daily_reset_at", "subscription_reset_at"}
    clean = {k: v for k, v in fields.items() if k in allowed}
    if not clean:
        return get_account(account_id)
    if "enabled" in clean:
        clean["enabled"] = 1 if clean["enabled"] else 0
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
