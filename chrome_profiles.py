from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any


def get_chrome_user_data_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    return Path(local_app_data) / "Google" / "Chrome" / "User Data"


def discover_chrome_profiles() -> list[dict[str, Any]]:
    """Read Chrome's Local State to list existing profiles without launching Chrome."""
    user_data_dir = get_chrome_user_data_dir()
    local_state_path = user_data_dir / "Local State"
    if not local_state_path.exists():
        return []

    try:
        data = json.loads(local_state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    info_cache = data.get("profile", {}).get("info_cache", {})
    profiles: list[dict[str, Any]] = []
    for profile_dir, meta in info_cache.items():
        if not isinstance(meta, dict):
            continue
        name = (meta.get("name") or profile_dir).strip()
        email = (meta.get("user_name") or "").strip()
        label = f"{name} ({email})" if email else name
        profiles.append(
            {
                "profile_dir": profile_dir,
                "name": name,
                "email": email,
                "label": label,
            }
        )
    profiles.sort(key=lambda p: (p["profile_dir"] != "Default", p["profile_dir"]))
    return profiles


def is_chrome_running() -> bool:
    """Check whether any chrome.exe process is currently running on Windows."""
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH"],
            text=True,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return "chrome.exe" in out.lower()
    except Exception:
        return False
