"""
Test Daxko connection

Checks that the Club Automation API credentials work and finds what the turnstile sync needs:
  1. Logs in.
  2. Finds the "User Details" report and lists its columns.
  3. Lists your check-in locations.
  4. Runs the report once for Active and Staff members and shows COUNTS ONLY (no names).

It never prints your client secret or any member's name. Results are saved to
daxko_test_results.txt in the tools folder so you can send that file to Claude.
It uses about 5 API calls.
"""

import configparser
import getpass
import json
import os
import re
import sys
from collections import Counter

from daxko import DaxkoClient, DaxkoError

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the top turnstile folder
SETTINGS_FILE = os.path.join(APP_DIR, "settings.ini")
RESULTS_FILE = os.path.join(APP_DIR, "tools", "daxko_test_results.txt")

lines = []
calls = 0
calls_at_start = 0
client = None


def out(text=""):
    print(text, flush=True)
    lines.append(text)


def save_results():
    try:
        with open(RESULTS_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print(f"\nSaved to {RESULTS_FILE}")
    except OSError as e:
        print(f"\nCould not save results file: {e}")


def request(method, path, body=None):
    """Make one API call through the turnstile's Daxko connection. Returns (http_status, data)."""
    global calls
    calls += 1
    try:
        return client.request(method, path, body=body)
    except DaxkoError as e:
        return None, str(e)


def short(value, limit=300):
    text = value if isinstance(value, str) else json.dumps(value)
    return text if len(text) <= limit else text[:limit] + "..."


def api_ok(status, payload):
    if status is None or status >= 400:
        return False
    if isinstance(payload, dict) and payload.get("success") is False:
        return False
    return True


def explain_failure(step, status, payload):
    out(f"  FAILED: {step}")
    if status is None:
        out(f"  {payload}")
        return
    out(f"  HTTP {status}: {short(payload)}")
    if status in (401, 403):
        out("  -> Logged in, but this API account isn't allowed to use this. Ask Daxko API Support")
        out("     to enable it for your account (mention the endpoint shown above).")
    elif status == 429:
        out("  -> Too many calls right now. Wait a few minutes and try again.")


def flatten_fields(node, group=""):
    """Turn the report's outputFields (usually {group: {key: label}}) into [(group, key, label)]."""
    found = []
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, str):
                found.append((group, k, v))
            elif isinstance(v, (dict, list)):
                found.extend(flatten_fields(v, k if not group else f"{group}.{k}"))
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, str):
                found.append((group, item, item))
            else:
                found.extend(flatten_fields(item, group))
    return found


def pick(fields, *patterns):
    """Find the output field whose label or key matches a pattern (first pattern wins)."""
    for pattern in patterns:
        rx = re.compile(pattern, re.I)
        for group, key, label in fields:
            if rx.search(label) or rx.search(key):
                return key
    return None


def criteria_labels(node):
    """List the labels of the report's filter options, with their example format."""
    found = []
    if isinstance(node, dict):
        for group, items in node.items():
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        for label, info in item.items():
                            example = info.get("example") if isinstance(info, dict) else info
                            found.append((group, label, example))
            elif isinstance(items, dict):
                for label, info in items.items():
                    example = info.get("example") if isinstance(info, dict) else info
                    found.append((group, label, example))
    return found


def status_criteria(criteria, statuses):
    """Build the 'Member Status is Active or Staff' filter from the report's own example."""
    for group, label, example in criteria:
        if re.search(r"member\s*status", label, re.I) and isinstance(example, dict):
            for g, inner in example.items():
                if isinstance(inner, dict) and inner:
                    key = next(iter(inner))
                    return {g: {key: statuses}}
    return {"user": {"memberstatus": statuses}}


def shape(code):
    return re.sub(r"[A-Za-z]", "a", re.sub(r"\d", "9", code))


def main():
    out("Test Daxko connection")
    out("=" * 60)

    global client
    cfg = configparser.ConfigParser()
    cfg.read(SETTINGS_FILE, encoding="utf-8")
    if not cfg.has_section("daxko"):
        cfg.add_section("daxko")
    client_id = cfg.get("daxko", "client_id", fallback="").strip()
    client_secret = cfg.get("daxko", "client_secret", fallback="").strip()
    if not cfg.get("daxko", "scope", fallback="").strip():
        cfg.set("daxko", "scope", "CA_tfc")

    if not client_id or not client_secret:
        print("No Daxko credentials found in settings.ini. You can type them here for this test.")
        print("(They won't be saved. Add them to settings.ini when you're ready to use the sync.)\n")
        cfg.set("daxko", "client_id", client_id or input("Client ID: ").strip())
        cfg.set("daxko", "client_secret", client_secret or getpass.getpass("Client secret (hidden as you type): ").strip())
    client = DaxkoClient(cfg, APP_DIR)
    global calls_at_start
    calls_at_start = client.calls_today
    shown = client.client_id[:4] + "*" * max(0, len(client.client_id) - 4)
    out(f"Client ID: {shown}   Scope: {client.scope}   Server: {client.api_url}")

    # Catch copy-paste problems without ever showing the secret itself.
    def check_value(label, value):
        problems = []
        if any(ord(c) > 126 for c in value):
            problems.append("has hidden or special characters (often from copying out of a web page)")
        if any(c.isspace() for c in value):
            problems.append("has a space inside it")
        if value[:1] in "\"'" or value[-1:] in "\"'":
            problems.append("starts or ends with a quote mark (remove the quotes)")
        if problems:
            out(f"  WARNING: {label} {'; '.join(problems)}.")
        return f"{label}: {len(value)} characters"
    out("  " + "   ".join([check_value("Client ID", client.client_id),
                            check_value("Client secret", client.client_secret)]))

    # 1. Log in
    out("\n1. Logging in...")
    global calls
    calls += 1
    try:
        client.login()
    except DaxkoError as e:
        out(f"  FAILED: {e}")
        out("  The exact reply from Daxko is in logs\\api\\daxko-api-<today>.log.")
        return
    seconds = max(0, int(client.expires_at - __import__("time").time()))
    out(f"  OK. Logged in. Badge lasts about {seconds // 60} minutes.")
    if client.scopes:
        out(f"  This account is allowed: {', '.join(client.scopes)}")

    # 2. Find the User Details report
    out("\n2. Finding the User Details report...")
    status, payload = request("GET", "/available-reports")
    if not api_ok(status, payload):
        explain_failure("list reports (GET /available-reports)", status, payload)
        return
    reports = payload.get("data", []) if isinstance(payload, dict) else []
    out(f"  {len(reports)} reports available:")
    for r in reports:
        out(f"    ID {r.get('id')}: {r.get('name')}")
    report = next((r for r in reports if re.search(r"user\s*detail", str(r.get("name")), re.I)), None)
    if not report:
        out("  Could not find a report named 'User Details'. Send these results to Claude.")
        return
    report_id = report.get("id")
    out(f"  Using: ID {report_id} ({report.get('name')})")

    status, payload = request("GET", f"/available-reports/{report_id}")
    if not api_ok(status, payload):
        explain_failure(f"report details (GET /available-reports/{report_id})", status, payload)
        return
    info = payload.get("data", payload) if isinstance(payload, dict) else payload
    if isinstance(info, list):
        info = info[0] if info else {}
    fields = flatten_fields(info.get("outputFields", {}))
    criteria = criteria_labels(info.get("criteriaFields", {}))
    out(f"\n  Columns this report can return ({len(fields)}):")
    for group, key, label in fields:
        out(f"    {key}  =  {label}" + (f"   [{group}]" if group else ""))
    out(f"\n  Filters this report accepts ({len(criteria)}):")
    for group, label, example in criteria:
        out(f"    {label}: {short(example, 160)}")

    wanted = {
        "user ID": pick(fields, r"^system\s*id$", r"user\s*id", r"system\s*id"),
        "first name": pick(fields, r"^first\s*name$"),
        "last name": pick(fields, r"^last\s*name$"),
        "access card": pick(fields, r"access\s*card", r"card\s*number"),
        "member status": pick(fields, r"member\s*status", r"^status$"),
        "payment method": pick(fields, r"eft\s*payment", r"payment\s*method"),
    }
    out("\n  Columns the turnstile needs:")
    for need, key in wanted.items():
        out(f"    {need:15} -> {key or 'NOT FOUND'}")

    # 3. Check-in locations
    out("\n3. Check-in locations (needed later to send check-ins)...")
    status, payload = request("GET", "/user-checkins/checkin-locations")
    if api_ok(status, payload):
        locs = payload.get("data", []) if isinstance(payload, dict) else []
        if not locs:
            out("  None found. Check-in locations must be set to 'show online' in Club Automation.")
        for loc in locs:
            out(f"    ID {loc.get('id')}: {loc.get('name')}   enabled: {loc.get('enabled')}")
    else:
        explain_failure("check-in locations (GET /user-checkins/checkin-locations)", status, payload)

    # 4. Run the report for Active and Staff, counts only
    out("\n4. Running the report for Active and Staff members (counts only)...")
    output_keys = [k for k in wanted.values() if k]
    if not output_keys:
        out("  Skipped: none of the needed columns were found. Send these results to Claude.")
        return
    crit = status_criteria(criteria, ["Active", "Staff"])
    out(f"  Filter used: {json.dumps(crit)}")
    body = {"id": report_id, "outputFields": output_keys, "criteriaFields": crit,
            "pageSize": 5000, "pageNumber": 1}       # Daxko's pages start at 1
    status, payload = request("POST", f"/reports/{report_id}", body)
    if not api_ok(status, payload):
        explain_failure(f"run report (POST /reports/{report_id})", status, payload)
        return
    rows = payload.get("data", []) if isinstance(payload, dict) else []
    out(f"  OK. {len(rows)} members came back in one call.")
    if rows and isinstance(rows[0], dict):
        out(f"  Column names in the results: {', '.join(rows[0].keys())}")

        labels = {key: label for _, key, label in fields}
        squash = lambda text: re.sub(r"[^a-z0-9]", "", str(text).lower())

        def col(need):
            """The results may be labeled by the column's key or by its display name."""
            key = wanted[need]
            if not key:
                return None
            names = {squash(key), squash(labels.get(key, ""))}
            return next((k for k in rows[0].keys() if squash(k) in names), None)

        c_card, c_status, c_pay, c_id = col("access card"), col("member status"), col("payment method"), col("user ID")
        if c_status:
            out(f"  By member status: {dict(Counter(str(r.get(c_status) or 'blank') for r in rows))}")
        if c_pay:
            out(f"  By payment method: {dict(Counter(str(r.get(c_pay) or 'blank') for r in rows))}")
        if c_card:
            cards = [str(r.get(c_card) or "").strip() for r in rows]
            have = [c for c in cards if c]
            out(f"  With an access card number: {len(have)} of {len(rows)}")
            out(f"  Card number formats (digits shown as 9): {dict(Counter(shape(c) for c in have).most_common(8))}")
        if c_id:
            out(f"  User IDs present: {sum(1 for r in rows if r.get(c_id))} of {len(rows)}")
    if len(rows) >= 5000:
        out("  Note: 5,000 rows came back, so there may be more pages. Tell Claude.")

    out("\nAll done.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        out(f"\nUnexpected error: {type(e).__name__}: {e}")
    used = (client.calls_today - calls_at_start) if client else calls
    out(f"API calls used: {used}")
    save_results()
    if sys.stdin.isatty():
        input("\nPress Enter to close.")
