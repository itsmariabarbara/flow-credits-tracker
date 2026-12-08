from __future__ import annotations

import time

import db
from scraper import check_account_credits


def main() -> None:
    db.init_db()
    settings = db.get_settings()
    flow_url = settings.get("flow_url", "https://labs.google/fx/tools/flow")
    headless = settings.get("headless", "true").lower() == "true"
    cooldown = int(settings.get("cooldown_seconds", "2"))
    timeout_ms = int(settings.get("timeout_ms", "25000"))

    targets = [a for a in db.list_accounts() if a["enabled"]]
    if not targets:
        print("No enabled accounts found. Enable accounts in the dashboard first.")
        return

    print(f"Scanning {len(targets)} enabled account(s) sequentially...")
    for idx, acc in enumerate(targets, start=1):
        print(f"[{idx}/{len(targets)}] Checking {acc['label']}...", end=" ", flush=True)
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
        if result["status"] == "ok":
            print(f"OK -> {result['credits']} credits ({result['plan'] or 'Unknown plan'})")
        else:
            print(f"{result['status'].upper()} -> {result['error_message']}")

        if idx < len(targets) and cooldown > 0:
            time.sleep(cooldown)

    print("Done.")


if __name__ == "__main__":
    main()
