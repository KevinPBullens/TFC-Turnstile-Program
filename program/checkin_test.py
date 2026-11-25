"""
Test check-in

Sends ONE real check-in to Club Automation, in exactly the format the turnstile uses, so you can
confirm it shows up on the Club Automation check-in screen.

  1. You type a tag code (use your own or a staff member's).
  2. It finds that member in Club Automation and shows their name.
  3. You confirm, and it sends one check-in to the location in settings.ini (location_id).

Results are saved to tools\\checkin_test_results.txt. About 3 API calls.
"""

import configparser
import json
import os
import sys

from daxko import MEMBER_COLUMNS, CheckinSender, DaxkoClient, DaxkoError, rows_to_records

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the top turnstile folder
SETTINGS_FILE = os.path.join(APP_DIR, "settings.ini")
RESULTS_FILE = os.path.join(APP_DIR, "tools", "checkin_test_results.txt")
lines = []


def out(text=""):
    print(text, flush=True)
    lines.append(text)


def main():
    out("Test check-in")
    out("=" * 60)
    cfg = configparser.ConfigParser()
    cfg.read(SETTINGS_FILE, encoding="utf-8")
    if not cfg.has_section("daxko"):
        out("settings.ini has no [daxko] section. Run Test Daxko connection.bat first.")
        return
    client = DaxkoClient(cfg, APP_DIR)
    if not client.configured:
        out("The Daxko credentials aren't in settings.ini yet.")
        return
    report_id = (cfg.get("daxko", "report_id", fallback="1") or "1").strip()

    # The check-in sender reads the same settings the turnstile uses (location and format).
    test_cfg = configparser.ConfigParser()
    test_cfg.read_dict({"daxko": dict(cfg.items("daxko"))})
    test_cfg.set("daxko", "send_checkins", "yes")
    sender = CheckinSender(client, test_cfg, APP_DIR)
    if not sender.location_id.isdigit():
        out("location_id is blank in settings.ini. Set it (Front Desk is 1), save, and run this again.")
        return
    out(f"Check-in location: {sender.location_id}   Format: {sender.body_template}")

    code = input("\nType the tag code to test with (your own or a staff code): ").strip()
    if not code:
        out("No code typed. Nothing was sent.")
        return

    # Find the member by access card number.
    out(f"\nLooking up {code} in Club Automation...")
    body = {"id": int(report_id), "outputFields": MEMBER_COLUMNS,
            "criteriaFields": {"user": {"accesscardnumber": code}}, "pageSize": 50, "pageNumber": 1}
    try:
        status, data = client.request("POST", f"/reports/{report_id}", body=body)
    except DaxkoError as e:
        out(f"  FAILED: {e}")
        return
    if status is None or status >= 400 or not isinstance(data, dict) or data.get("success") is False:
        out(f"  FAILED: HTTP {status}: {json.dumps(data)[:300]}")
        return
    rows = data.get("data") or []
    try:
        records = rows_to_records(rows)[0] if rows else []
    except DaxkoError as e:
        out(f"  FAILED: {e}")
        return
    matches = [r for r in records if r["card"].strip().upper() == code.upper()]
    if not matches:
        out(f"  No member has exactly '{code}' as their Access Card Number. Nothing was sent.")
        return
    if len(matches) > 1:
        out(f"  {len(matches)} members share this code. Use a code that belongs to one person.")
        return
    member = matches[0]
    if not member["user_id"].isdigit():
        out("  Found the member, but Club Automation didn't return their user ID. Nothing was sent.")
        return
    out(f"  Found: {member['name']}   Status: {member['status']}   User ID: {member['user_id']}")

    answer = input(f"\nSend ONE real check-in for {member['name']} at location {sender.location_id}? (y/n): ")
    if answer.strip().lower() not in ("y", "yes"):
        out("Cancelled. Nothing was sent.")
        return

    # Send it exactly the way the turnstile will.
    payload = sender.build_body({"user_id": int(member["user_id"]), "code": code, "time": ""})
    out(f"\nSending: POST /api/v1{sender.path}  {json.dumps(payload)}")
    try:
        status, data = client.request("POST", sender.path, body=payload)
    except DaxkoError as e:
        out(f"  FAILED: {e}")
        return
    out(f"  Club Automation answered: HTTP {status}")
    out(f"  Reply: {json.dumps(data)[:600]}")
    if status is not None and 200 <= status < 300 and not (isinstance(data, dict) and data.get("success") is False):
        out("\nSent. Now check the Club Automation check-in screen for this member.")
        out("If it's there, check-ins are ready to turn on (send_checkins = yes).")
    else:
        out("\nClub Automation did not accept the check-in. Send these results to Claude.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        out(f"\nUnexpected error: {type(e).__name__}: {e}")
    try:
        with open(RESULTS_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print(f"\nSaved to {RESULTS_FILE}")
    except OSError:
        pass
    if sys.stdin.isatty():
        input("\nPress Enter to close.")
