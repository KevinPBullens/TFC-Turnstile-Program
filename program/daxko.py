"""
Talks to Daxko's Club Automation API.

  - Logs in with the client ID / secret / scope from settings.ini and keeps the access token fresh.
  - Logs every API call to logs\\api\\daxko-api-DATE.log (Daxko recommends keeping your own logs).
  - Counts calls per day so we stay inside the plan's daily limit.
  - CheckinSender: sends each turnstile entry to Club Automation right away, and keeps it in a
    queue file (checkin_queue.json) until Daxko confirms it, so nothing is lost if the internet drops.

Uses only Python's built-in libraries, so there is nothing extra to install.
"""

import base64
import datetime
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_API_URL = "https://api.partners.daxko.com"


def _log(message):
    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {message}", flush=True)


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
        self.daily_limit = int(get("daily_call_limit", "1000") or 1000)
        self.app_dir = app_dir
        # app_dir is the top turnstile folder: logs go in logs\api, the call counter in data.
        self.log_dir = os.path.join(app_dir, "logs", "api")
        self.usage_file = os.path.join(app_dir, "data", "daxko_usage.json")
        for folder in (self.log_dir, os.path.dirname(self.usage_file)):
            os.makedirs(folder, exist_ok=True)
        self.lock = threading.Lock()
        self.access_token = None
        self.refresh_token = None
        self.expires_at = 0
        self.token_info = {}
        self.status = "Not set up (add the Daxko credentials to settings.ini)" if not self.configured \
            else "Not connected yet"
        self.ok = False
        self.usage = self._load_usage()
        os.makedirs(self.log_dir, exist_ok=True)

    @property
    def configured(self):
        return bool(self.client_id and self.client_secret and self.scope)

    # ---- daily call counter -------------------------------------------------
    def _load_usage(self):
        try:
            with open(self.usage_file, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("date") == str(datetime.date.today()):
                return data
        except (OSError, ValueError):
            pass
        return {"date": str(datetime.date.today()), "calls": 0}

    def _count_call(self):
        today = str(datetime.date.today())
        if self.usage.get("date") != today:
            self.usage = {"date": today, "calls": 0}
        self.usage["calls"] += 1
        try:
            tmp = self.usage_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.usage, f)
            os.replace(tmp, self.usage_file)
        except OSError:
            pass

    @property
    def calls_today(self):
        if self.usage.get("date") != str(datetime.date.today()):
            return 0
        return self.usage.get("calls", 0)

    # ---- raw HTTP + logging --------------------------------------------------
    def _http(self, method, url, body=None, token=None, log_path=None):
        """One HTTP request. Returns (status, parsed_json_or_text, headers). status None = no connection."""
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json", "User-Agent": "TFC-Turnstile/1.0"}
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
            error = str(e)
        self._count_call()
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
        # Never log tokens or the secret. Response bodies (member data) are only logged for errors.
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
        line = " | ".join(parts)
        try:
            path = os.path.join(self.log_dir, f"daxko-api-{datetime.date.today():%Y-%m-%d}.log")
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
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
            # Renew 10 minutes early. The 5-minute member sync then always renews the badge,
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
                self.ok = False
                self.status = "Login failed: check client_id, client_secret and scope in settings.ini"
                raise DaxkoError(self.status)
            self.ok = True
            self.status = "Connected"
            return self.access_token

    @property
    def scopes(self):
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
        for attempt in (1, 2):
            token = self.login(force=(attempt == 2))
            status, data, _ = self._http(method, self.api_url + path + query, body=body, token=token,
                                         log_path=path + query)
            if status in (401, 403) and attempt == 1:
                continue                            # token expired or revoked: log in again once
            if status == 429:
                self.status = "Daxko rate limit reached (too many calls)"
            elif status is not None and status < 500:
                self.status = "Connected"
            return status, data
        return status, data


# ---------------------------------------------------------------------------
# Member list: the User Details Report, the same report the CSV export comes from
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
    """Queue of turnstile entries waiting to be sent to Club Automation.
    The queue is saved to disk after every change, so entries survive a restart or a power cut."""

    RETRY_DELAYS = [5, 15, 60, 120, 300]           # seconds between retries when Daxko can't be reached

    def __init__(self, client, cfg, app_dir):
        super().__init__(daemon=True)
        self.client = client
        get = lambda key, default="": (cfg.get("daxko", key, fallback=default) or default).strip()
        self.enabled = get("send_checkins", "no").lower() in ("yes", "true", "1", "on")
        self.location_id = get("location_id")
        self.path = get("checkin_path", "/user-checkins")
        self.body_template = get("checkin_body", '[{"userId": {user_id}, "checkinLocationId": {location_id}}]')
        self.queue_file = os.path.join(app_dir, "data", "checkin_queue.json")
        self.log_dir = os.path.join(app_dir, "logs", "checkins")
        for folder in (self.log_dir, os.path.dirname(self.queue_file)):
            os.makedirs(folder, exist_ok=True)
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.queue = self._load_queue()
        self.sent_today = 0
        self.last_problem = ""
        self.last_delay = None

    # ---- queue file ----
    def _load_queue(self):
        try:
            with open(self.queue_file, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save_queue(self):
        with self.lock:
            data = list(self.queue)
        try:
            tmp = self.queue_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, self.queue_file)
        except OSError as e:
            _log(f"Could not save the check-in queue: {e}")

    def _append_csv(self, name, item, result):
        path = os.path.join(self.log_dir, f"{name}-{datetime.date.today():%Y-%m-%d}.csv")
        new_file = not os.path.exists(path)
        try:
            with open(path, "a", encoding="utf-8") as f:
                if new_file:
                    f.write("tap_time,sent_time,name,code,user_id,result\n")
                cells = [item.get("time", ""), datetime.datetime.now().isoformat(timespec="seconds"),
                         item.get("name", ""), item.get("code", ""), str(item.get("user_id") or ""), result]
                f.write(",".join('"' + c.replace('"', "'") + '"' for c in cells) + "\n")
        except OSError:
            pass

    # ---- public ----
    def add(self, name, code, user_id):
        """Called right after the turnstile opens."""
        if not self.enabled:
            return
        if not self.location_id.isdigit():
            self.last_problem = "location_id is not set in settings.ini"
            return
        item = {"id": uuid.uuid4().hex, "time": datetime.datetime.now().isoformat(timespec="seconds"),
                "tapped_at": time.time(),
                "name": name, "code": code, "user_id": user_id, "attempts": 0, "next_try": 0}
        with self.lock:
            self.queue.append(item)
        self._save_queue()
        self.wake.set()                             # send it now

    @property
    def waiting(self):
        with self.lock:
            return len(self.queue)

    def describe(self):
        if not self.enabled:
            return "Check-ins to Club Automation: off"
        if not self.location_id.isdigit():
            return "Check-ins to Club Automation: on, but location_id is not set in settings.ini"
        text = f"Check-ins sent today: {self.sent_today}"
        if self.last_delay is not None:
            text += f" (last one sent {self.last_delay:.1f}s after the tap)"
        if self.waiting:
            text += f", waiting to send: {self.waiting}"
        if self.last_problem:
            text += f" ({self.last_problem})"
        return text

    def build_body(self, item):
        values = {
            "user_id": json.dumps(item.get("user_id")),
            "location_id": self.location_id if self.location_id.lstrip("-").isdigit()
            else json.dumps(self.location_id or None),
            "access_card": json.dumps(item.get("code", "")),
            "time": json.dumps(item.get("time", "")),
            "date": json.dumps(item.get("time", "")[:10]),
        }
        text = self.body_template
        for key, value in values.items():
            text = text.replace("{" + key + "}", value)
        return json.loads(text)

    # ---- sending loop ----
    def run(self):
        if not self.enabled:
            return
        if self.queue:
            _log(f"{len(self.queue)} check-ins were waiting from before; sending them now.")
        while True:
            self.wake.wait(timeout=5)
            self.wake.clear()
            while True:
                with self.lock:
                    due = [x for x in self.queue if x.get("next_try", 0) <= time.time()]
                if not due:
                    break
                if not self._send(due[0]):
                    break                           # Daxko unreachable: wait before trying the rest

    def _finish(self, item):
        with self.lock:
            self.queue = [x for x in self.queue if x["id"] != item["id"]]
        self._save_queue()

    def _send(self, item):
        """Returns False if Daxko couldn't be reached (so the loop should pause)."""
        if not item.get("user_id"):
            self._append_csv("checkins-failed", item, "No Club Automation user ID for this member")
            self.last_problem = "a member had no Club Automation user ID"
            self._finish(item)
            return True
        try:
            status, data = self.client.request("POST", self.path, body=self.build_body(item))
        except (DaxkoError, ValueError) as e:
            status, data = None, str(e)
        if status is not None and 200 <= status < 300 and isinstance(data, dict) and data.get("success") is False:
            # Club Automation answers "200 OK" but says the check-in failed inside the reply.
            detail = str(data.get("error") or data)[:300]
            self._append_csv("checkins-failed", item, f"Rejected: {detail}")
            self.last_problem = f"Club Automation rejected a check-in ({detail[:80]}); see logs"
            self._finish(item)
            return True
        if status is not None and 200 <= status < 300:
            self.sent_today += 1
            self.last_problem = ""
            delay = time.time() - item.get("tapped_at", time.time())
            self.last_delay = delay
            self._append_csv("checkins-sent", item, f"OK {status}, sent {delay:.1f} seconds after the tap")
            self._finish(item)
            return True
        if status is not None and 400 <= status < 500 and status not in (401, 403, 408, 429):
            # Daxko rejected this one (bad data). Retrying won't help: log it and move on.
            detail = json.dumps(data)[:300] if not isinstance(data, str) else data[:300]
            self._append_csv("checkins-failed", item, f"Rejected {status}: {detail}")
            self.last_problem = f"Club Automation rejected a check-in ({status}); see logs"
            self._finish(item)
            return True
        # Network problem, Daxko down, or rate limited: keep it and retry later.
        item["attempts"] = item.get("attempts", 0) + 1
        delay = self.RETRY_DELAYS[min(item["attempts"] - 1, len(self.RETRY_DELAYS) - 1)]
        item["next_try"] = time.time() + delay
        self._save_queue()
        self.last_problem = "can't reach Club Automation right now, will retry" if status is None \
            else f"Club Automation answered {status}, will retry"
        return False
