from __future__ import annotations

from datetime import datetime
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page, Route, sync_playwright

from chrome_profiles import get_chrome_user_data_dir, is_chrome_running
from db import TRACKER_PROFILES_DIR

LIGHTWEIGHT_CHROME_ARGS = [
    "--disable-gpu",
    "--disable-extensions",
    "--disable-background-mode",
    "--disable-background-networking",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-sync",
    "--no-first-run",
    "--no-default-browser-check",
    "--mute-audio",
    "--window-size=1280,800",
]

HEAVY_RESOURCE_TYPES = {"media", "font", "image"}
HEAVY_EXTENSIONS = (".mp4", ".webm", ".mov", ".avi", ".gif", ".png", ".jpg", ".jpeg", ".webp", ".woff", ".woff2")


def _block_heavy_assets(route: Route) -> None:
    req = route.request
    if req.resource_type in HEAVY_RESOURCE_TYPES:
        route.abort()
        return
    url_lower = req.url.lower().split("?")[0]
    if url_lower.endswith(HEAVY_EXTENSIONS):
        route.abort()
        return
    route.continue_()


def _parse_family_manager(text: str) -> str:
    """Extract Google Family manager name from myaccount.google.com/family/details."""
    m = re.search(r"([^\n\r]{1,60})\r?\n\s*Family manager\b", text, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    m2 = re.search(r"([^\n\r]{1,60})\s+is sharing this plan with your family", text, re.IGNORECASE)
    if m2:
        return m2.group(1).strip()
    if "create a family group" in text.lower() or "start a family group" in text.lower():
        return "None"
    return ""


def _fetch_family_group(page: Page) -> str:
    try:
        page.goto("https://myaccount.google.com/family/details", wait_until="domcontentloaded", timeout=12000)
        try:
            page.wait_for_load_state("networkidle", timeout=4000)
        except Exception:
            pass
        if "accounts.google.com" in page.url.lower():
            return ""
        return _parse_family_manager(page.inner_text("body"))
    except Exception:
        return ""


def _format_clock_time(raw_time: str) -> str:
    """Normalize '21:48', '01:07', or '9:48 PM' into '9:48 PM' / '1:07 AM'."""
    t = raw_time.strip().upper()
    if not t:
        return ""
    for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M"):
        try:
            dt = datetime.strptime(t, fmt)
            return dt.strftime("%I:%M %p").lstrip("0")
        except ValueError:
            continue
    return t


def _parse_reset_times(text: str) -> tuple[str, str]:
    """
    Distinguish daily reset (today/tomorrow, e.g. 'Nov 30 at 9:48 PM' or 'on 30 Nov at 21:48')
    from subscription reset (>1 day ahead, e.g. 'Dec 6 at 1:07 AM' or 'on 6 Dec at 01:07').
    """
    daily_reset = ""
    sub_reset = ""
    today = datetime.now().date()

    for line in (ln.strip() for ln in text.splitlines() if ln.strip()):
        low = line.lower()
        if any(k in low for k in ("renews", "billing", "subscription", "monthly")):
            m = re.search(r"((?:resets|renews|refreshes|next billing).*)", line, re.IGNORECASE)
            if m and not sub_reset:
                sub_reset = m.group(1).strip()[:80]
                continue

        if low.startswith("resets") or "resets " in low:
            # Match either "Resets Nov 30 at 9:48 PM" or "Resets on 30 Nov at 21:48"
            m_md = re.search(
                r"resets\s+(?:on\s+)?([A-Za-z]{3,9})\s+(\d{1,2})(?:\s+at\s+(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?))?",
                line,
                re.IGNORECASE,
            )
            m_dm = re.search(
                r"resets\s+(?:on\s+)?(\d{1,2})\s+([A-Za-z]{3,9})(?:\s+at\s+(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?))?",
                line,
                re.IGNORECASE,
            )

            mon_str, day_str, raw_time = "", "", ""
            if m_md:
                mon_str, day_str, raw_time = m_md.group(1), m_md.group(2), m_md.group(3) or ""
            elif m_dm:
                day_str, mon_str, raw_time = m_dm.group(1), m_dm.group(2), m_dm.group(3) or ""

            if mon_str and day_str:
                time_str = _format_clock_time(raw_time)
                delta_days = None
                for fmt in ("%b %d %Y", "%B %d %Y"):
                    try:
                        parsed = datetime.strptime(
                            f"{mon_str[:3] if fmt == '%b %d %Y' else mon_str} {day_str} {today.year}",
                            fmt,
                        ).date()
                        if (parsed - today).days < -180:
                            parsed = parsed.replace(year=today.year + 1)
                        delta_days = (parsed - today).days
                        break
                    except ValueError:
                        continue

                if delta_days is not None and delta_days > 1:
                    if not sub_reset:
                        mmdd = parsed.strftime("%m.%d")
                        sub_reset = f"{mmdd} {time_str}".strip()
                    continue
                if time_str and not daily_reset:
                    daily_reset = time_str
                    continue

            tm = re.search(r"\b(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?)\b", line, re.IGNORECASE)
            if tm and not daily_reset:
                daily_reset = _format_clock_time(tm.group(1))

    return daily_reset, sub_reset


def _parse_credits_and_plan(text: str) -> tuple[int | None, int | None, str]:
    """Extract remaining credits, daily credits left (out of 50), and plan name."""
    plan = ""
    plan_map = [
        ("Google AI Ultra", "Google AI Ultra"),
        ("Google AI Pro", "Google AI Pro"),
        ("Google AI Plus", "Google AI Plus"),
        ("AI Ultra", "AI Ultra"),
        ("AI Pro", "AI Pro"),
        ("AI Plus", "AI Plus"),
        ("ULTRA", "Google AI Ultra"),
        ("PRO", "Google AI Pro"),
        ("PLUS", "Google AI Plus"),
        ("Free", "Free"),
    ]
    for pattern, label in plan_map:
        if re.search(rf"\b{re.escape(pattern)}\b", text, re.IGNORECASE if len(pattern) > 5 else 0):
            plan = label
            break

    daily_left: int | None = None
    daily_patterns = [
        r"(\d[\d,]*)\s*/\s*50\s*(?:daily|today)?",
        r"(\d[\d,]*)\s*daily\s*credits?\s*(?:left|remaining|available)?",
        r"daily\s*(?:AI\s*)?credits?\s*[:\-]?\s*(\d[\d,]*)",
    ]
    for pat in daily_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            try:
                val = int(m.group(1).replace(",", ""))
                if 0 <= val <= 50:
                    daily_left = val
                    break
            except ValueError:
                pass

    credits: int | None = None
    patterns = [
        r"(\d[\d,]*)\s*Google\s*Flow\s*credits?\b",
        r"(\d[\d,]*)\s*(?:AI\s*)?credits?\s*(?:left|remaining|available)?",
        r"(?:Google\s*Flow\s*|AI\s*)?credits?\s*(?:left|remaining|available)?\s*[:\-]?\s*(\d[\d,]*)",
    ]
    for pat in patterns:
        match = re.search(pat, text, re.IGNORECASE)
        if match:
            raw_num = match.group(1).replace(",", "")
            try:
                credits = int(raw_num)
                break
            except ValueError:
                pass

    if daily_left is None and credits is not None and (plan.lower() == "free" or credits <= 50):
        daily_left = min(credits, 50)

    return credits, daily_left, plan


def _is_login_required(page: Page, body_text: str) -> bool:
    url = page.url.lower()
    if "accounts.google.com" in url or "servicelogin" in url or "/about" in url:
        return True
    if re.search(r"\bsign in\b", body_text, re.IGNORECASE) and "credits" not in body_text.lower():
        return True
    if "create with google flow" in body_text.lower() and "credits" not in body_text.lower():
        return True
    return False


def _dismiss_walkthrough(page: Page) -> None:
    """Dismiss any new-homepage walkthrough or overlay shield before clicking header buttons."""
    for sel in (
        '.cdk-overlay-container button:has-text("Skip")',
        '.cdk-overlay-container button:has-text("Got it")',
        '.cdk-overlay-container button:has-text("Dismiss")',
    ):
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible(timeout=500):
                loc.click(timeout=1500)
                page.wait_for_timeout(400)
        except Exception:
            pass
    try:
        shield = page.locator(".walkthrough-click-shield")
        if shield.count() > 0:
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
    except Exception:
        pass


def _open_account_panel(page: Page) -> None:
    """Click the top-right Account details / user button to reveal credits & plan."""
    _dismiss_walkthrough(page)
    selectors = [
        '.header-user-button',
        'button[aria-label="Account details"]',
        'button[aria-label*="Account details" i]',
        'button[aria-label*="Account" i]',
        'button[aria-label*="Profile" i]',
        'a[aria-label*="Google Account" i]',
        'a[aria-label*="Account" i]',
        'header button:has(img)',
        'header [role="button"]:last-of-type',
    ]
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible(timeout=1000):
                loc.click(timeout=2500)
                try:
                    page.locator('text=/Google Flow credits/i').first.wait_for(state="visible", timeout=4000)
                except Exception:
                    page.wait_for_timeout(1500)
                return
        except Exception:
            continue


def _build_launch_options(account: dict[str, Any], headless: bool) -> tuple[Path, list[str]]:
    mode = account.get("profile_mode", "chrome_default")
    profile_dir = account["profile_dir"]
    args = list(LIGHTWEIGHT_CHROME_ARGS)

    if mode == "dedicated":
        user_data_dir = TRACKER_PROFILES_DIR / profile_dir
        user_data_dir.mkdir(parents=True, exist_ok=True)
    else:
        user_data_dir = get_chrome_user_data_dir()
        args.append(f"--profile-directory={profile_dir}")

    return user_data_dir, args


def check_account_credits(
    account: dict[str, Any],
    flow_url: str = "https://labs.google/fx/tools/flow",
    headless: bool = True,
    timeout_ms: int = 25000,
) -> dict[str, Any]:
    """
    Open a single Chrome profile, check Flow credits, and ALWAYS close the browser
    before returning so memory/CPU stay minimal.
    """
    mode = account.get("profile_mode", "chrome_default")
    if mode == "chrome_default" and is_chrome_running():
        return {
            "status": "locked",
            "credits": None,
            "plan": "",
            "error_message": "Chrome is currently open. Close Chrome to scan default profiles, or use a Dedicated profile.",
        }

    user_data_dir, args = _build_launch_options(account, headless=headless)
    context: BrowserContext | None = None
    page: Page | None = None

    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(user_data_dir),
                channel="chrome",
                headless=headless,
                args=args,
                timeout=timeout_ms,
                ignore_default_args=["--enable-automation"],
            )
            context.route("**/*", _block_heavy_assets)
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(timeout_ms)

            page.goto(flow_url, wait_until="domcontentloaded", timeout=max(timeout_ms, 35000))
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass

            body_text = page.inner_text("body")
            if _is_login_required(page, body_text):
                return {
                    "status": "needs_login",
                    "credits": None,
                    "plan": "",
                    "error_message": "Google account is not signed in for this profile.",
                }

            _open_account_panel(page)
            body_text = page.inner_text("body")
            credits, daily_left, plan = _parse_credits_and_plan(body_text)

            if credits is None:
                page.wait_for_timeout(1500)
                _open_account_panel(page)
                body_text = page.inner_text("body")
                credits, daily_left, plan = _parse_credits_and_plan(body_text)

            daily_reset_at, subscription_reset_at = _parse_reset_times(body_text)

            if credits is None:
                return {
                    "status": "error",
                    "credits": None,
                    "daily_credits_left": None,
                    "daily_reset_at": "",
                    "subscription_reset_at": "",
                    "family_group": "",
                    "plan": plan,
                    "error_message": "Signed in, but could not locate credits readout on the Flow page.",
                }

            family_group = _fetch_family_group(page)

            return {
                "status": "ok",
                "credits": credits,
                "daily_credits_left": daily_left,
                "daily_reset_at": daily_reset_at,
                "subscription_reset_at": subscription_reset_at,
                "family_group": family_group,
                "plan": plan,
                "error_message": "",
            }
    except Exception as exc:
        msg = str(exc)
        if "ProcessSingleton" in msg or "profile appears to be in use" in msg.lower():
            return {
                "status": "locked",
                "credits": None,
                "plan": "",
                "error_message": "Profile is locked by another Chrome instance.",
            }
        if "target page, context or browser has been closed" in msg.lower():
            return {
                "status": "locked",
                "credits": None,
                "plan": "",
                "error_message": "Close the Sign In Chrome window for this account first, wait 2 seconds, then click Check.",
            }
        return {
            "status": "error",
            "credits": None,
            "plan": "",
            "error_message": msg[:240],
        }
    finally:
        # Always close page and browser context so nothing stays open or leaks RAM.
        if page is not None:
            try:
                page.close()
            except Exception:
                pass
        if context is not None:
            try:
                context.close()
            except Exception:
                pass


def _find_chrome_exe() -> str:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return "chrome.exe"


def open_login_window(
    account: dict[str, Any],
    flow_url: str = "https://labs.google/fx/tools/flow",
    max_wait_seconds: int = 300,
) -> dict[str, Any]:
    """
    Launch a normal (un-instrumented) Chrome window for a dedicated profile so
    Google Sign-In works cleanly. Waits until the user closes the window.
    """
    user_data_dir, _ = _build_launch_options(account, headless=False)
    chrome_exe = _find_chrome_exe()
    cmd = [
        chrome_exe,
        f"--user-data-dir={user_data_dir}",
        "--disable-background-mode",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        flow_url,
    ]
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 1  # SW_SHOWNORMAL
    try:
        proc = subprocess.Popen(cmd, startupinfo=si)
        proc.wait(timeout=max_wait_seconds)
        return {"ok": True}
    except subprocess.TimeoutExpired:
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:240]}
