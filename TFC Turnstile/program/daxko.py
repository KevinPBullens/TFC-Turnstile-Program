"""
Talks to Daxko's Club Automation API.

  - Logs in with the client ID / secret / scope from settings.ini and keeps the access token fresh.
  - Logs every API call to logs\\api\\daxko-api-DATE.log (Daxko recommends keeping your own logs).
  - Downloads the member list (the User Details report).
  - CheckinSender: sends each turnstile entry to Club Automation right away, and keeps it in a
    waiting list (data\\checkin_queue.json) until Daxko confirms it, so nothing is lost if the internet drops.

Uses only Python's built-in tools, so there is nothing extra to install.
"""

import base64
import csv
import datetime
import json
import os
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_API_URL = "https://api.partners.daxko.com"
CHECKIN_PATH = "/user-checkins"


def _print(message):
    print(f"[{datetime.datetime.now():%H:%M:%S}] {message}", flush=True)


_log = _print


def set_logger(function):
    """turnstile.py sends this file's messages to its own log and live feed."""
    global _log
    _log = function


def _no_alert(*args, **kwargs):
    pass


_alert_problem = _alert_fixed = _no_alert


def set_alerts(problem, fixed):
    """turnstile.py passes its phone alert functions, so check-in problems reach the phone too."""
    global _alert_problem, _alert_fixed
    _alert_problem, _alert_fixed = problem, fixed


def decode_token(token):
    """Read the (unencrypted) contents of a JWT access token: which client it's for and its scopes."""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part))
    except Exception:
        return {}


class DaxkoError(Exception):
    pass


class DaxkoClient:
    def __init__(self, cfg, app_dir):
        get = lambda key, default="": (cfg.get("daxko", key, fallback=default) or default).strip()
        self.client_id = get("client_id")
        self.client_secret = get("client_secret")
        self.scope = get("scope", "CA_tfc")
        self.api_url = get("api_url", DEFAULT_API_URL).rstrip("/")
        # Accept a pasted login or API address too: keep only the server part.
        for tail in ("/auth/token", "/api/v1", "/api/v2", "/api"):
            if self.api_url.lower().endswith(tail):
                self.api_url = self.api_url[: -len(tail)].rstrip("/")
        # app_dir is the top turnstile folder: logs go in logs\api.
        self.log_dir = os.path.join(app_dir, "logs", "api")
        os.makedirs(self.log_dir, exist_ok=True)
        self.lock = threading.Lock()
        self.access_token = None
        self.refresh_token = None
        self.expires_at = 0
        self.token_info = {}
        self.calls = 0                  # calls made since start, for the connection test tool

    @property
    def configured(self):
        return bool(self.client_id and self.client_secret and self.scope)

    # ---- raw HTTP + logging --------------------------------------------------
    def _http(self, method, url, body=None, token=None, log_path=None):
        """One HTTP request. Returns (status, parsed_json_or_text, headers). Raises DaxkoError with no connection."""
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json", "User-Agent": "TFC-Turnstile/2"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        started = time.time()
        status, raw, resp_headers, error = None, b"", {}, ""
        try:
            with urllib.request.urlopen(request, timeout=20) as resp:
                status, raw, resp_headers = resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as e:
            status, resp_headers = e.code, dict(e.headers or {})
            try:
                raw = e.read()
            except Exception:
                raw = b""
        except Exception as e:                      # no internet, DNS, timeout, TLS...
            error = str(e) or type(e).__name__
        self.calls += 1
        text = raw.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(text) if text else None
        except ValueError:
            parsed = text
        self._write_log(method, log_path or url, status, time.time() - started, resp_headers, text, error)
        if status is None:
            raise DaxkoError(f"Could not reach Daxko ({error})")
        return status, parsed, resp_headers

    def _write_log(self, method, path, status, seconds, headers, text, error):
        # Never log tokens or the secret. Reply text (member data) is only logged for errors.
        lower = {k.lower(): v for k, v in (headers or {}).items()}
        parts = [datetime.datetime.now().isoformat(timespec="seconds"), method, path,
                 str(status if status is not None else "NO-CONNECTION"), f"{seconds * 1000:.0f}ms"]
        for key in ("x-request-id", "x-ratelimiting-remaining", "x-ratelimit-remaining"):
            if lower.get(key):
                parts.append(f"{key}={lower[key]}")
        if error:
            parts.append(f"error={error}")
        elif status is not None and status >= 400:
            parts.append("body=" + text[:500].replace("\n", " "))
        try:
            path = os.path.join(self.log_dir, f"daxko-api-{datetime.date.today():%Y-%m-%d}.log")
            with open(path, "a", encoding="utf-8") as f:
                f.write(" | ".join(parts) + "\n")
        except OSError:
            pass

    # ---- login ----------------------------------------------------------------
    def _token_request(self, body):
        url = f"{self.api_url}/auth/token"
        status, data, _ = self._http("POST", url, body=body, log_path=url)
        if status == 200 and isinstance(data, dict) and data.get("access_token"):
            self.access_token = data["access_token"]
            self.refresh_token = data.get("refresh_token") or self.refresh_token
            self.expires_at = time.time() + float(data.get("expires_in") or 3600)
            self.token_info = decode_token(self.access_token)
            return True
        return False

    def login(self, force=False):
        """Make sure we have a valid access token. Raises DaxkoError if we can't get one."""
        if not self.configured:
            raise DaxkoError("Daxko credentials are not in settings.ini")
        with self.lock:
            # Renew 10 minutes early. The 1-minute member download then always renews it,
            # so a check-in never has to wait for a login.
            if not force and self.access_token and time.time() < self.expires_at - 600:
                return self.access_token
            ok = False
            if self.refresh_token and not force:
                ok = self._token_request({"client_id": self.client_id, "refresh_token": self.refresh_token,
                                          "grant_type": "refresh_token"})
            if not ok:
                ok = self._token_request({"client_id": self.client_id, "client_secret": self.client_secret,
                                          "scope": self.scope, "grant_type": "client_credentials"})
            if not ok:
                self.access_token = None
                raise DaxkoError("Login failed: check client_id, client_secret and scope in settings.ini")
            return self.access_token

    @property
    def scopes(self):
        """The token's permissions. Only the connection test tool uses this."""
        scopes = self.token_info.get("scopes") or self.token_info.get("scope") or []
        if isinstance(scopes, str):
            scopes = scopes.split()
        return list(scopes)

    # ---- API calls --------------------------------------------------------------
    def request(self, method, path, params=None, body=None):
        """Call the Club Automation API. path is like '/locations' (V1 is assumed) or '/api/v2/...'.
        Returns (status, data). Retries once with a fresh login if the token was rejected."""
        if not path.startswith("/api/"):
            path = "/api/v1" + (path if path.startswith("/") else "/" + path)
        query = ("?" + urllib.parse.urlencode(params, doseq=True)) if params else ""
        status, data = None, None
        for attempt in (1, 2):
            token = self.login(force=(attempt == 2))
            status, data, _ = self._http(method, self.api_url + path + query, body=body, token=token,
                                         log_path=path + query)
            if status in (401, 403) and attempt == 1:
                continue                            # token expired or revoked: log in again once
            break
        return status, data


# ---------------------------------------------------------------------------
# Member list: the User Details Report
# ---------------------------------------------------------------------------

MEMBER_COLUMNS = ["SystemId", "FirstName", "LastName", "AccessCardNumber", "Status", "EftPaymentMethod",
                  "UserGroupName", "MembershipStatus"]
ENDED_GROUP_STATUSES = {"canceled", "cancelled", "inactive", "expired", "suspended"}


def _squash(text):
    return "".join(c for c in str(text).lower() if c.isalnum())


def fetch_members(client, report_id, statuses, page_size=5000, max_pages=10):
    """Run the User Details Report for the given member statuses. Returns the raw rows.
    Raises DaxkoError if anything looks wrong, so the caller keeps its current list."""
    rows = []
    for page in range(1, max_pages + 1):            # Daxko's pages start at 1
        body = {"id": int(report_id), "outputFields": MEMBER_COLUMNS,
                "criteriaFields": {"user": {"memberstatus": list(statuses)}},
                "pageSize": page_size, "pageNumber": page}
        status, data = client.request("POST", f"/reports/{report_id}", body=body)
        if status is None or status >= 400 or not isinstance(data, dict) or data.get("success") is False:
            detail = data.get("error") if isinstance(data, dict) else data
            raise DaxkoError(f"member report failed (HTTP {status}): {str(detail)[:200]}")
        batch = data.get("data")
        if not isinstance(batch, list):
            raise DaxkoError("member report came back in an unexpected format")
        rows.extend(batch)
        if len(batch) < page_size:
            return rows
    raise DaxkoError(f"member report has more than {max_pages * page_size} rows; this needs a code change")


def rows_to_records(rows, staff_keyword="staff"):
    """Turn report rows into the turnstile's member records (one per person).
    A person whose user group name contains staff_keyword (e.g. "Staff Membership") gets is_staff = True.
    Accepts columns named by key or by label, and people listed on several rows (one per user group)."""
    wanted = {
        "user_id": ("SystemId", "System ID"),
        "first": ("FirstName", "First name"),
        "last": ("LastName", "Last name"),
        "card": ("AccessCardNumber", "Access Card Number"),
        "status": ("Status", "Member Status"),
        "payment": ("EftPaymentMethod", "EFT Payment Method"),
        "group": ("UserGroupName", "User Group Name"),
        "group_status": ("MembershipStatus", "User Group Status"),
    }
    if not rows:
        raise DaxkoError("member report returned no members")
    keys = {_squash(k): k for k in rows[0].keys()}
    col = {field: next((keys[_squash(n)] for n in names if _squash(n) in keys), None)
           for field, names in wanted.items()}
    if not col["status"] or not col["card"]:
        raise DaxkoError(f"member report is missing columns (got: {', '.join(rows[0].keys())})")
    value = lambda row, field: "" if not col[field] or row.get(col[field]) is None else str(row.get(col[field])).strip()
    keyword = (staff_keyword or "").strip().lower()

    people = {}
    for i, r in enumerate(rows):
        key = value(r, "user_id") or f"row{i}"
        rec = people.get(key)
        if rec is None:
            rec = people[key] = {"name": f"{value(r, 'first')} {value(r, 'last')}".strip(),
                                 "status": value(r, "status"), "card": value(r, "card"),
                                 "payment": value(r, "payment"), "user_id": value(r, "user_id"),
                                 "is_staff": False}
        for field in ("card", "payment", "status"):        # fill gaps from the person's other rows
            if not rec[field]:
                rec[field] = value(r, field)
        group, group_status = value(r, "group").lower(), value(r, "group_status").lower()
        if keyword and keyword in group and group_status not in ENDED_GROUP_STATUSES:
            rec["is_staff"] = True
    return list(people.values()), col["payment"] is not None, col["user_id"] is not None


# ---------------------------------------------------------------------------
# Check-ins: send each entry to Club Automation right away, never lose one
# ---------------------------------------------------------------------------

class CheckinSender(threading.Thread):
    """Waiting list of turnstile entries to send to Club Automation.
    The list is saved to disk after every change, so entries survive a restart or a power cut."""

    RETRY_DELAYS = [5, 15, 60, 120, 300]           # seconds between retries when Daxko can't be reached
    LOG_FIELDS = ["tap_time", "sent_time", "name", "code", "user_id", "result"]

    def __init__(self, client, cfg, app_dir):
        super().__init__(daemon=True, name="check-ins")
        self.client = client
        get = lambda key, default="": (cfg.get("daxko", key, fallback=default) or default).strip()
        self.enabled = get("send_checkins", "yes").lower() in ("yes", "true", "1", "on")
        self.location_id = get("location_id")
        self.queue_file = os.path.join(app_dir, "data", "checkin_queue.json")
        self.log_dir = os.path.join(app_dir, "logs", "checkins")
        for folder in (self.log_dir, os.path.dirname(self.queue_file)):
            os.makedirs(folder, exist_ok=True)
        self.lock = threading.Lock()
        self.save_lock = threading.Lock()          # one save at a time: a tap and a send can overlap
        self.wake = threading.Event()
        self.queue = self._load_queue()
        self.last_problem = ""

    # ---- waiting list file ----
    def _load_queue(self):
        try:
            with open(self.queue_file, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save_queue(self):
        with self.save_lock:
            with self.lock:
                data = list(self.queue)
            try:
                tmp = self.queue_file + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f)
                os.replace(tmp, self.queue_file)
            except OSError as e:
                _log(f"Could not save the check-in waiting list: {e}")

    def _append_csv(self, name, item, result):
        path = os.path.join(self.log_dir, f"{name}-{datetime.date.today():%Y-%m-%d}.csv")
        try:
            new_file = not os.path.exists(path)
            with open(path, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new_file:
                    w.writerow(self.LOG_FIELDS)
                w.writerow([item.get("time", ""), datetime.datetime.now().isoformat(timespec="seconds"),
                            item.get("name", ""), item.get("code", ""), item.get("user_id") or "", result])
        except OSError:
            pass

    def _problem(self, text):
        """Log a problem once, not on every retry."""
        if text != self.last_problem:
            self.last_problem = text
            _log(text)

    # ---- public ----
    def add(self, name, code, user_id):
        """Called right after the turnstile opens."""
        if not self.enabled:
            return
        item = {"id": uuid.uuid4().hex, "time": datetime.datetime.now().isoformat(timespec="seconds"),
                "tapped_at": time.time(), "name": name, "code": code, "user_id": user_id,
                "attempts": 0, "next_try": 0}
        with self.lock:
            self.queue.append(item)
        self._save_queue()
        self.wake.set()                             # send it now

    def build_body(self, item):
        """The check-in, in Daxko's V1 format (POST /user-checkins)."""
        return [{"userId": int(item["user_id"]), "checkinLocationId": int(self.location_id)}]

    # ---- sending loop ----
    def run(self):
        if not self.enabled:
            _log("Check-ins to Club Automation are off (send_checkins in settings.ini).")
            return
        if not self.location_id.isdigit():
            _log("Check-ins to Club Automation are OFF: location_id in settings.ini is not a number.")
            return
        with self.lock:
            waiting = len(self.queue)
        if waiting:
            _log(f"{waiting} check-ins were waiting from before. Sending them now.")
        while True:
            self.wake.wait(timeout=5)
            self.wake.clear()
            try:
                while True:
                    with self.lock:
                        due = [x for x in self.queue if x.get("next_try", 0) <= time.time()]
                    if not due or not self._send(due[0]):
                        break                       # nothing due, or Daxko unreachable: wait
            except Exception as e:                  # never let one bad check-in stop the sender
                _log(f"Check-in sender error: {type(e).__name__}: {e}")
                _log(traceback.format_exc().strip())
                time.sleep(5)

    def _finish(self, item):
        with self.lock:
            self.queue = [x for x in self.queue if x["id"] != item["id"]]
        self._save_queue()

    def _send(self, item):
        """Returns False if Daxko couldn't be reached (so the loop should pause)."""
        name = item.get("name") or "(no name)"
        if not str(item.get("user_id") or "").isdigit():
            self._append_csv("checkins-failed", item, "No Club Automation user ID for this member")
            _log(f"Check-in NOT sent for {name}: no Club Automation user ID.")
            self._finish(item)
            return True
        try:
            status, data = self.client.request("POST", CHECKIN_PATH, body=self.build_body(item))
        except DaxkoError as e:
            status, data = None, str(e)
        if status is not None and 200 <= status < 300 and isinstance(data, dict) and data.get("success") is False:
            # Club Automation answers "200 OK" but says the check-in failed inside the reply.
            detail = str(data.get("error") or data)[:300]
            self._append_csv("checkins-failed", item, f"Rejected: {detail}")
            _log(f"Check-in REJECTED by Club Automation for {name}: {detail[:120]}")
            self._finish(item)
            return True
        if status is not None and 200 <= status < 300:
            delay = time.time() - item.get("tapped_at", time.time())
            self._append_csv("checkins-sent", item, f"OK {status}, sent {delay:.1f} seconds after the tap")
            if self.last_problem:
                self.last_problem = ""
                _log("Club Automation reachable again. Sending waiting check-ins.")
                _alert_fixed("checkins", "Check-ins are reaching Club Automation again.")
            _log(f"Check-in sent to CA: {name}" + (f" ({delay:.0f} s after the tap)" if delay >= 10 else ""))
            self._finish(item)
            return True
        if status is not None and 400 <= status < 500 and status not in (401, 403, 408, 429):
            # Daxko rejected this one (bad data). Retrying won't help: log it and move on.
            detail = json.dumps(data)[:300] if not isinstance(data, str) else data[:300]
            self._append_csv("checkins-failed", item, f"Rejected {status}: {detail}")
            _log(f"Check-in REJECTED by Club Automation for {name} (HTTP {status}). See logs\\checkins.")
            self._finish(item)
            return True
        # Network problem, Daxko down, or rate limited: keep it and retry later.
        item["attempts"] = item.get("attempts", 0) + 1
        item["next_try"] = time.time() + self.RETRY_DELAYS[min(item["attempts"] - 1, len(self.RETRY_DELAYS) - 1)]
        self._save_queue()
        reason = "can't reach Club Automation" if status is None else f"Club Automation answered {status}"
        self._problem(f"Check-ins waiting: {reason}. They are saved and will keep retrying.")
        _alert_problem("checkins", f"Check-ins have been waiting for 10 minutes: {reason}. "
                                   "They are saved and will be sent when it's back.", wait_minutes=10)
        return False
