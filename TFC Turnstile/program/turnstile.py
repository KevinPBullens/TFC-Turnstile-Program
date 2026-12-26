"""
Tennis & Fitness Centre - Turnstile, version 2

What this program does:
  1. Downloads the member list from Club Automation every minute. A copy is saved on this PC,
     so the turnstile keeps working without internet.
  2. Watches the ACR1252U NFC reader. When a tag is tapped, it reads the text code on it.
  3. Checks the code against the member list (member status, payment method, Staff).
  4. If allowed, clicks the Waveshare network relay, which opens the turnstile.
  5. Sends a check-in to Club Automation in the background. The turnstile never waits for it.
  6. Sends phone alerts through ntfy when something goes wrong, and again when it is fixed.

It runs as SYSTEM from the "TFC Turnstile" scheduled task, with no window of its own.
Every message goes to logs\\program and to the live feed that the "Start Turnstile" window shows.
Settings live in settings.ini.
"""

import configparser
import csv
import datetime
import json
import os
import re
import socket
import sys
import threading
import time
import traceback
import urllib.request

import daxko
from daxko import CheckinSender, DaxkoClient, DaxkoError, fetch_members, rows_to_records

VERSION = "2"

# Folder layout (C:\TFC Turnstile, open to Administrators and SYSTEM only):
#   settings.ini                         <- the only file you edit
#   program\                             <- this code
#   data\                                <- saved member list, waiting check-ins, problems.csv
#   logs\taps, checkins, api, program    <- daily logs, deleted after keep_days
#   tools\                               <- tests and setup
#   viewer\                              <- live feed and Start/Restart files; the only part users can read
APP_DIR = os.path.dirname(os.path.abspath(__file__))          # TFC Turnstile\program
ROOT_DIR = os.path.dirname(APP_DIR)                           # TFC Turnstile
DATA_DIR = os.path.join(ROOT_DIR, "data")
LOG_DIR = os.path.join(ROOT_DIR, "logs")
LOG_SUBFOLDERS = ("taps", "checkins", "api", "program")
SETTINGS_FILE = os.path.join(ROOT_DIR, "settings.ini")
VIEWER_DIR = os.path.join(ROOT_DIR, "viewer")


def make_folders():
    for sub in LOG_SUBFOLDERS:
        os.makedirs(os.path.join(LOG_DIR, sub), exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

# Used when a line is missing from settings.ini. These match TFC's setup.
DEFAULTS = {
    "members": {
        "allowed_statuses": "Active, Staff",
        "allowed_payment_methods": "credit card, bank account, mail bill, trade",
        "payment_exempt_statuses": "Staff",
        "always_allow_statuses": "Staff",
        "sync_minutes": "1",
        "staff_group_keyword": "staff",
        "sync_pause": "",
    },
    "relay": {
        "practice_mode": "no",
        "port": "4196",
        "relay_number": "2",
        "pulse_ms": "300",
        "protocol": "rtu",
    },
    "reader": {
        "name_contains": "",
        "repeat_tap_seconds": "10",
        "feedback": "on",
        "reader_idle_light": "yes",
    },
    "logs": {
        "keep_days": "90",
    },
    "alerts": {
        "topic": "",
        "server": "https://ntfy.sh",
        "send_start_alert": "yes",
    },
    "daxko": {
        "scope": "CA_tfc",
        "api_url": "https://api.partners.daxko.com",
        "report_id": "1",
        "send_checkins": "yes",
    },
}

# No safe guess exists for these, so the program stops with a clear message if one is missing.
REQUIRED = [("relay", "ip"), ("daxko", "client_id"), ("daxko", "client_secret"), ("daxko", "location_id")]


def load_settings():
    """Returns (settings, list of missing required settings)."""
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_dict(DEFAULTS)
    if os.path.exists(SETTINGS_FILE):
        cfg.read(SETTINGS_FILE, encoding="utf-8-sig")
    missing = [f"{section} > {key}" for section, key in REQUIRED
               if not cfg.get(section, key, fallback="").strip()]
    return cfg, missing


def now_text():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Messages: one line each, to the program log and to the live feed
# ---------------------------------------------------------------------------

class Messages:
    FEED_MAX_BYTES = 512 * 1024      # the feed is trimmed to its last lines past this size
    FEED_KEEP_LINES = 300

    def __init__(self):
        self.lock = threading.Lock()
        self.feed_file = None

    def use_feed(self, folder, fresh=True):
        """The feed lives outside the locked folder, so the Check In account can read it."""
        try:
            os.makedirs(folder, exist_ok=True)
            self.feed_file = os.path.join(folder, "feed.txt")
            if fresh:
                with open(self.feed_file, "w", encoding="utf-8"):
                    pass                            # start each run with an empty feed
        except OSError as e:
            self.feed_file = None
            self.write(f"Could not create the live feed in {folder} ({e}). Messages still go to logs\\program.")

    def write(self, message):
        now = datetime.datetime.now()
        line = f"[{now:%H:%M:%S}] {message}"
        with self.lock:
            print(line, flush=True)                 # only visible when run by hand for testing
            self._append(os.path.join(LOG_DIR, "program", f"program-{now:%Y-%m-%d}.log"),
                         f"{now:%Y-%m-%d} {line}")
            if self.feed_file:
                self._append(self.feed_file, line)
                self._trim_feed()

    @staticmethod
    def _append(path, line):
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def _trim_feed(self):
        try:
            if os.path.getsize(self.feed_file) > self.FEED_MAX_BYTES:
                with open(self.feed_file, encoding="utf-8", errors="replace") as f:
                    keep = f.readlines()[-self.FEED_KEEP_LINES:]
                with open(self.feed_file, "w", encoding="utf-8") as f:
                    f.writelines(keep)
        except OSError:
            pass


messages = Messages()
log = messages.write
daxko.set_logger(log)


# ---------------------------------------------------------------------------
# Phone alerts through ntfy (the same free app the watchdog uses)
# ---------------------------------------------------------------------------

class Alerts:
    """Each problem sends one alert when it starts and one when it is fixed, never a stream.
    A problem can have a wait: it only alerts if it lasts that long (so a 1-minute internet
    blip doesn't wake anyone). Sending happens in the background, so a tap never waits."""

    def __init__(self):
        self.topic = ""
        self.server = "https://ntfy.sh"
        self.lock = threading.Lock()
        self.open = {}                  # key -> {"text", "since", "wait", "sent"}
        self.last_error = ""

    def setup(self, cfg):
        self.topic = cfg.get("alerts", "topic").strip()
        self.server = (cfg.get("alerts", "server").strip() or "https://ntfy.sh").rstrip("/")
        if not self.topic:
            log("Phone alerts are off: add your ntfy topic under [alerts] in settings.ini.")
            return
        threading.Thread(target=self._check_waiting, daemon=True, name="alerts").start()

    # ---- what the rest of the program calls ----
    def problem(self, key, text, wait_minutes=0):
        """Something is wrong. Alerts once, after it has lasted wait_minutes."""
        with self.lock:
            item = self.open.get(key)
            if item:
                item["text"] = text             # keep the newest reason for the alert
                return
            item = {"text": text, "since": time.time(), "wait": wait_minutes * 60, "sent": False}
            self.open[key] = item
        if wait_minutes == 0:
            self._send_problem(key)

    def fixed(self, key, text):
        """The problem is over. Sends an "OK" alert only if the problem alert was sent."""
        with self.lock:
            item = self.open.pop(key, None)
        if item and item["sent"]:
            minutes = max(1, round((time.time() - item["since"]) / 60))
            self.send("Turnstile OK", f"{text} (the problem lasted about {minutes} min)", 3, "white_check_mark")

    def send(self, title, text, priority=3, tags="", wait=False):
        """priority: 1 (min) to 5 (max). wait=True sends before returning (used when the program stops)."""
        if not self.topic:
            return
        if wait:
            self._post(title, text, priority, tags)
        else:
            threading.Thread(target=self._post, args=(title, text, priority, tags), daemon=True,
                             name="alert send").start()

    # ---- inside ----
    def _send_problem(self, key):
        with self.lock:
            item = self.open.get(key)
            if not item or item["sent"]:
                return
            item["sent"] = True
            text = item["text"]
        self.send("Turnstile problem", text, 4, "warning")

    def _check_waiting(self):
        while True:
            time.sleep(15)
            now = time.time()
            with self.lock:
                due = [k for k, v in self.open.items() if not v["sent"] and now - v["since"] >= v["wait"]]
            for key in due:
                self._send_problem(key)

    def _post(self, title, text, priority, tags):
        req = urllib.request.Request(f"{self.server}/{self.topic}", data=text.encode("utf-8"), method="POST",
                                     headers={"Title": title, "Priority": str(priority), "Tags": tags})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                r.read()
            if self.last_error:
                self.last_error = ""
                log("Phone alerts are working again.")
        except Exception as e:
            reason = f"{type(e).__name__}: {e}"
            if reason != self.last_error:       # log each new reason once, not every try
                self.last_error = reason
                log(f"Could not send a phone alert ({reason}).")


alerts = Alerts()
daxko.set_alerts(alerts.problem, alerts.fixed)


def mask(code):
    """Show only the last 2 characters of a code on screen, like ****56. The log files keep it whole."""
    code = str(code or "")
    return "****" + code[-2:] if len(code) > 2 else "****"


def delete_old_logs(keep_days):
    """Delete log files older than keep_days. Runs at start and once a day."""
    cutoff = time.time() - keep_days * 86400
    removed = 0
    for sub in LOG_SUBFOLDERS:
        folder = os.path.join(LOG_DIR, sub)
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            path = os.path.join(folder, name)
            try:
                if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                    os.remove(path)
                    removed += 1
            except OSError:
                pass
    if removed:
        log(f"Deleted {removed} log files older than {keep_days} days.")


# ---------------------------------------------------------------------------
# Member codes
# ---------------------------------------------------------------------------

# A normal code is an optional letter N followed by 5-7 digits, e.g. 123456 or N123456.
CODE_PATTERN = re.compile(r"(?<![A-Za-z0-9])([Nn]?\d{5,7})(?!\d)")
NORMAL_CODE = re.compile(r"[Nn]?\d{5,7}")
# A single word with no spaces (4+ letters or digits) also counts as a code, e.g. "Nomoretag".
SINGLE_WORD_CODE = re.compile(r"[A-Za-z0-9]{4,}")


def normalize(code):
    return (code or "").strip().upper()


def extract_codes(text):
    """Codes found inside a field with notes around them. Only used for Staff."""
    return [normalize(c) for c in CODE_PATTERN.findall(text or "")]


def is_single_word_code(field):
    # A note glued to a number (e.g. "signcontract010487") is not a code; it goes on the fix list.
    return bool(SINGLE_WORD_CODE.fullmatch(field)) and (field.isdigit() or not re.search(r"\d{5,}", field))


# ---------------------------------------------------------------------------
# Member list and entry rules
# ---------------------------------------------------------------------------

class MemberList:
    """The live list of codes. The tag must match a member's whole Access Card Number field.
    Adding anything to the field (e.g. 123456x) blocks that member on purpose. Staff are the exception:
    a code found inside their field also works, so a note can never lock out Staff."""

    def __init__(self, allowed_statuses, allowed_payment_methods, payment_exempt_statuses, always_allow_statuses):
        split = lambda text: {x.strip().lower() for x in text.split(",") if x.strip()}
        self.allowed_payments = split(allowed_payment_methods)      # empty = no payment rule
        self.always = split(always_allow_statuses)                   # Staff: always let in
        self.payment_exempt = split(payment_exempt_statuses) | self.always
        self.allowed = split(allowed_statuses) | self.always
        self.lock = threading.Lock()
        self.by_code = {}
        self.allowed_codes = 0

    def apply_records(self, records, source, has_payment=True):
        """Apply the entry rules and make this the live list.
        records: [{"name", "status", "card", "payment", "user_id"}] from Club Automation.
        Raises ValueError (and keeps the current list) if the new list looks wrong."""
        payment_rule = bool(self.allowed_payments) and has_payment
        by_code, problems = {}, []
        payment_denied = 0

        for rec in records:
            name = (rec.get("name") or "").strip() or "(no name)"
            status = (rec.get("status") or "").strip()
            card_field = (rec.get("card") or "").strip()
            payment = (rec.get("payment") or "").strip()
            user_id = str(rec.get("user_id") or "").strip()
            reason = ""
            is_allowed = status.lower() in self.allowed
            if not is_allowed:
                reason = f"Member status is {status or 'blank'}"
            elif payment_rule and status.lower() not in self.payment_exempt \
                    and payment.lower() not in self.allowed_payments:
                is_allowed = False
                reason = f"Payment method not allowed ({payment or 'blank'})"
                if card_field:
                    payment_denied += 1

            if status.lower() in self.always:
                codes = list(dict.fromkeys(([normalize(card_field)] if card_field else []) +
                                           extract_codes(card_field)))
                if card_field and not extract_codes(card_field) and not is_single_word_code(card_field):
                    problems.append({"name": name, "status": status, "card_field": card_field,
                                     "problem": "Staff member with no usable code in the field. "
                                                "Only a tag with exactly this text will work."})
            else:
                codes = [normalize(card_field)] if card_field else []
                looks_normal = bool(NORMAL_CODE.fullmatch(card_field)) or is_single_word_code(card_field)
                if is_allowed and card_field and not looks_normal:
                    problems.append({"name": name, "status": status, "card_field": card_field,
                                     "problem": "Not a normal code (has notes, or was blocked on purpose). "
                                                "Only a tag with exactly this text will work."})
            for code in codes:
                by_code.setdefault(code, []).append({"name": name, "status": status, "allowed": is_allowed,
                                                     "reason": reason,
                                                     "user_id": int(user_id) if user_id.isdigit() else None})

        allowed_codes = 0
        for code, recs in by_code.items():
            allowed_recs = [x for x in recs if x["allowed"]]
            if allowed_recs:
                allowed_codes += 1
            if len(allowed_recs) > 1:
                for x in allowed_recs:
                    problems.append({"name": x["name"], "status": x["status"], "card_field": code,
                                     "problem": f"Code is shared by {len(allowed_recs)} Active/Staff members"})

        if allowed_codes == 0:
            raise ValueError("it has no usable member codes")
        # Safety check: refuse a list that would suddenly lock out most members.
        if self.allowed_codes and allowed_codes < self.allowed_codes * 0.5:
            raise ValueError(f"it only has {allowed_codes} usable codes, down from {self.allowed_codes}")

        with self.lock:
            self.by_code = by_code
            self.allowed_codes = allowed_codes
        self._write_problem_report(problems)
        log(f"Member list from {source}: {allowed_codes} codes let in, {payment_denied} denied for payment "
            f"method, {len(problems)} records to fix (data\\problems.csv).")
        if self.allowed_payments and not has_payment:
            log("WARNING: the member list has no payment method column, so the payment rule is NOT checked.")

    @staticmethod
    def _write_problem_report(problems):
        path = os.path.join(DATA_DIR, "problems.csv")
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=["name", "status", "card_field", "problem"])
                w.writeheader()
                w.writerows(problems)
        except OSError as e:
            log(f"Could not write problems.csv: {e}")

    def lookup(self, text):
        code = normalize(text)
        with self.lock:
            recs = self.by_code.get(code)
        if not recs:
            return {"allowed": False, "code": code, "name": "", "status": "",
                    "reason": "Code not found among Active/Staff members"}
        allowed_recs = [x for x in recs if x["allowed"]]
        if allowed_recs:
            return {"allowed": True, "code": code,
                    "name": " / ".join(x["name"] for x in allowed_recs),
                    "status": allowed_recs[0]["status"], "reason": "",
                    "user_id": allowed_recs[0].get("user_id")}
        return {"allowed": False, "code": code, "name": recs[0]["name"], "status": recs[0]["status"],
                "reason": recs[0].get("reason") or f"Member status is {recs[0]['status'] or 'blank'}"}


# ---------------------------------------------------------------------------
# Waveshare network relay
# ---------------------------------------------------------------------------

def crc16_modbus(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, crc >> 8])


class Relay:
    def __init__(self, cfg):
        self.practice = cfg.getboolean("relay", "practice_mode")
        self.ip = cfg.get("relay", "ip").strip()
        self.port = cfg.getint("relay", "port")
        self.index = max(0, cfg.getint("relay", "relay_number") - 1)
        self.pulse_ms = cfg.getint("relay", "pulse_ms")
        self.protocol = cfg.get("relay", "protocol").strip().lower()
        self.lock = threading.Lock()

    def frame(self):
        # Waveshare "flash on" command: the relay closes, then opens again by itself
        # after the set time (in 100 ms steps). If the PC froze, the relay still releases.
        steps = max(1, min(0x7FFF, round(self.pulse_ms / 100)))
        pdu = bytes([0x01, 0x05, 0x02, self.index, steps >> 8, steps & 0xFF])
        if self.protocol == "tcp":
            return bytes([0, 0, 0, 0, 0, 6]) + pdu
        return pdu + crc16_modbus(pdu)

    def describe(self):
        if self.practice:
            return "PRACTICE MODE (the relay is not clicked)"
        return f"relay {self.index + 1} at {self.ip}:{self.port}"

    def pulse(self):
        """Returns (ok, note)."""
        if self.practice:
            return True, "Practice mode: would have opened"
        with self.lock:
            try:
                with socket.create_connection((self.ip, self.port), timeout=1.5) as s:
                    s.settimeout(1.5)
                    s.sendall(self.frame())
                    reply = s.recv(64)
            except OSError as e:
                return False, f"Could not reach the relay at {self.ip}:{self.port} ({e})"
        if not reply:
            return False, "Relay did not answer (it may still have clicked)"
        function_code = reply[7] if self.protocol == "tcp" and len(reply) > 7 else reply[1] if len(reply) > 1 else None
        if function_code == 0x85:
            return False, "Relay rejected the command (check relay_number in settings.ini)"
        return True, "Relay clicked"


# ---------------------------------------------------------------------------
# NFC tag reading (NTAG213 with a plain-text record)
# ---------------------------------------------------------------------------

def find_ndef_message(mem):
    """Find the NDEF message inside the tag's memory. Returns (message, finished)."""
    i = 0
    while i < len(mem):
        tlv_type = mem[i]
        if tlv_type == 0x00:          # padding
            i += 1
            continue
        if tlv_type == 0xFE:          # end of data
            return None, True
        if i + 1 >= len(mem):
            return None, False
        length, header = mem[i + 1], 2
        if length == 0xFF:
            if i + 3 >= len(mem):
                return None, False
            length, header = (mem[i + 2] << 8) | mem[i + 3], 4
        if tlv_type == 0x03:          # NDEF message
            if i + header + length > len(mem):
                return None, False
            return bytes(mem[i + header:i + header + length]), True
        i += header + length
    return None, False


def text_from_ndef(msg):
    """Return the text from the first text record in an NDEF message."""
    try:
        i = 0
        while i < len(msg):
            head = msg[i]
            i += 1
            short_record, has_id, tnf = head & 0x10, head & 0x08, head & 0x07
            type_len = msg[i]
            i += 1
            if short_record:
                payload_len = msg[i]
                i += 1
            else:
                payload_len = int.from_bytes(msg[i:i + 4], "big")
                i += 4
            id_len = 0
            if has_id:
                id_len = msg[i]
                i += 1
            rtype = bytes(msg[i:i + type_len])
            i += type_len + id_len
            payload = bytes(msg[i:i + payload_len])
            i += payload_len
            if tnf == 0x01 and rtype == b"T" and payload:
                status = payload[0]
                lang_len = status & 0x3F
                encoding = "utf-16" if status & 0x80 else "utf-8"
                return payload[1 + lang_len:].decode(encoding, errors="replace").strip()
            if tnf == 0x02 and rtype.lower().startswith(b"text/"):
                return payload.decode("utf-8", errors="replace").strip()
            if head & 0x40:           # last record
                break
    except IndexError:
        pass
    return None


class TagReadError(Exception):
    """The tag left the reader before all of its data was read."""


def read_tag_text(conn):
    """Read user memory from an NTAG21x tag (pages 4+) and return its text record.
    Returns None if the tag was read completely but has no text on it.
    Raises TagReadError if the tag was pulled away before the read finished."""
    mem = bytearray()
    page = 4
    while page < 45:
        data, sw1, _ = conn.transmit([0xFF, 0xB0, 0x00, page, 0x10])
        if sw1 != 0x90 or not data:
            data, sw1, _ = conn.transmit([0xFF, 0xB0, 0x00, page, 0x04])
            if sw1 != 0x90 or not data:
                raise TagReadError("read stopped early")
        mem += bytes(data)
        page += max(1, len(data) // 4)
        msg, finished = find_ndef_message(mem)
        if finished:
            return text_from_ndef(msg) if msg else None
    msg, _ = find_ndef_message(mem)
    return text_from_ndef(msg) if msg else None


# ---------------------------------------------------------------------------
# ACR1252U reader: light and beep commands
# ---------------------------------------------------------------------------

# While a tag is on the reader: FF 00 40 [LED control] 04 [on time] [off time] [repeats] [beep]
# Times are in 100 ms steps. The final light state is "off" (5C), because the idle light is a green blink.
SIGNAL_NO = [0xFF, 0x00, 0x40, 0x5C, 0x04, 0x02, 0x02, 0x02, 0x01]      # denied: 2 x (red + beep 0.2 s)
SIGNAL_RETRY = [0xFF, 0x00, 0x40, 0x5C, 0x04, 0x03, 0x01, 0x01, 0x01]   # tap again: red + one beep 0.3 s
# Allowed: no light or beep. The turnstile opening is the signal.

# With no tag present, the reader only takes its own "escape" commands, so patterns are timed here.
ESC_LED = [0xE0, 0x00, 0x00, 0x29, 0x01]           # + LED status byte (bit 0 = red, bit 1 = green)
ESC_BUZZER = [0xE0, 0x00, 0x00, 0x28, 0x01]        # + duration in 10 ms steps
ESC_READ_BEHAVIOR = [0xE0, 0x00, 0x00, 0x21, 0x00]
ESC_SET_BEHAVIOR = [0xE0, 0x00, 0x00, 0x21, 0x01]  # + behavior byte (saved inside the reader)
# Behavior byte: nothing beeps or lights up by itself when a tag arrives or is read.
#   0x42 = only the slow green "ready" blink while waiting for a tag.   0x00 = reader stays dark.
BEHAVIOR_IDLE_LIGHT = 0x42
BEHAVIOR_DARK = 0x00
DIRECT_PATTERNS = {"no": (2, 20), "retry": (1, 30)}   # (number of beeps, beep length in 10 ms steps)


class ReaderWatcher(threading.Thread):
    def __init__(self, cfg, on_tag):
        super().__init__(daemon=True, name="reader")
        self.on_tag = on_tag
        self.name_filter = cfg.get("reader", "name_contains").strip().lower()
        self.feedback_on = cfg.get("reader", "feedback").strip().lower() not in ("off", "no")
        self.idle_light = cfg.getboolean("reader", "reader_idle_light")
        self.feedback = False
        self.current_reader = None
        self.status = ""
        self.direct_problem = None

    def set_status(self, text, ok=False):
        """Log reader changes once, not over and over. Problems alert after 1 minute,
        so unplugging and replugging the reader doesn't send an alert."""
        if text != self.status:
            self.status = text
            log(text)
            if ok:
                alerts.fixed("reader", "The reader is working again.")
            else:
                alerts.problem("reader", text, wait_minutes=1)

    def pick_reader(self, all_readers):
        names = [str(r) for r in all_readers]
        if self.name_filter:
            for r, n in zip(all_readers, names):
                if self.name_filter in n.lower():
                    return r
        for r, n in zip(all_readers, names):   # ACS readers list a "PICC" (contactless) slot
            if "picc" in n.lower():
                return r
        return all_readers[0]

    def run(self):
        try:
            from smartcard.System import readers
            from smartcard.CardRequest import CardRequest
            from smartcard.Exceptions import CardRequestTimeoutException, SmartcardException
        except ImportError:
            self.set_status("Reader software missing. Run the installer again (it installs pyscard).")
            return
        self.SmartcardException = SmartcardException

        while True:
            try:
                available = readers()
                if not available:
                    self.set_status("No reader found. Check the USB cable.")
                    time.sleep(2)
                    continue
                reader = self.pick_reader(available)
                self.current_reader = reader
                is_acr1252u = "acr1252" in str(reader).lower()
                self.feedback = self.feedback_on and is_acr1252u
                if is_acr1252u:
                    self.setup_reader()
                    self.set_status(f"Reader ready: {reader}", ok=True)
                else:
                    self.set_status(f"Reader ready: {reader}. It is not an ACR1252U, so the light and beeps are off.",
                                    ok=True)

                # Windows tells us the instant a tag arrives.
                request = CardRequest(readers=[reader], timeout=2, newcardonly=True)
                recheck = False
                while True:
                    if recheck:
                        # The last tap wasn't read. If the member already tapped again while the
                        # beep was playing, their tag is sitting there now: read it right away.
                        recheck = False
                        try:
                            service = CardRequest(readers=[reader], timeout=1, newcardonly=False).waitforcard()
                            self.handle_card(service.connection)
                            continue
                        except CardRequestTimeoutException:
                            pass
                    try:
                        service = request.waitforcard()
                    except CardRequestTimeoutException:
                        if str(reader) not in [str(r) for r in readers()]:
                            self.set_status("Reader was unplugged. Waiting for it to come back.")
                            break
                        continue
                    recheck = self.handle_card(service.connection) is False
            except Exception as e:
                self.set_status(f"Reader error: {e}")
                time.sleep(0.5)

    def handle_card(self, conn):
        """Returns True if the tag was read, False if it wasn't (so we should look again soon)."""
        try:
            conn.connect()
        except self.SmartcardException:
            # Detected, but gone before it could be read (a very quick swipe, or a phone): ask for a re-tap.
            entry = self.on_tag(None, "unknown", read_failed=True)
            if self.feedback and entry:
                self.signal_direct("retry")
            return False
        try:
            return self.process(conn)
        finally:
            self.disconnect(conn)

    def process(self, conn):
        """Read the tag (3 quick tries), decide, then signal. Returns True on a good read."""
        text, read_ok = None, False
        for _ in range(3):
            try:
                text = read_tag_text(conn)
                read_ok = True
                break
            except (TagReadError, self.SmartcardException):
                time.sleep(0.03)
        # The tag ID is only needed to log a problem tap, so a good read skips this exchange.
        uid = self.read_uid(conn) if (not read_ok or text is None) else ""
        entry = self.on_tag(text, uid, read_failed=not read_ok)
        if self.feedback and entry and entry["result"] != "Allowed":
            kind = "retry" if entry["result"] == "Tap again" else "no"
            if not self.send(conn, SIGNAL_RETRY if kind == "retry" else SIGNAL_NO):
                # The tag already left, so the reader can't be reached through it. Talk to it directly.
                self.disconnect(conn)
                self.signal_direct(kind)
        return read_ok

    @staticmethod
    def read_uid(conn):
        try:
            data, sw1, _ = conn.transmit([0xFF, 0xCA, 0x00, 0x00, 0x00])
            return "".join(f"{b:02X}" for b in data) if sw1 == 0x90 else "unknown"
        except Exception:
            return "unknown"

    @staticmethod
    def send(conn, apdu):
        """Send a light/beep command through the tag connection. Returns False if it didn't go through."""
        try:
            _, sw1, _ = conn.transmit(apdu)
            return sw1 == 0x90
        except Exception:
            return False                            # light/beep is a nice-to-have; never let it stop a read

    def direct_commands(self, steps):
        """Send reader commands over the "escape" channel (no tag needed). steps = [(command, pause_s)].
        Returns the last reply, or None if it didn't work. Windows' built-in reader driver blocks this
        unless it's switched on (see 'Enable reader beeps.bat')."""
        try:
            from smartcard import scard
        except ImportError:
            return None
        hcontext = hcard = None
        try:
            result, hcontext = scard.SCardEstablishContext(scard.SCARD_SCOPE_USER)
            if result != scard.SCARD_S_SUCCESS:
                raise RuntimeError(scard.SCardGetErrorMessage(result))
            result, hcard, _ = scard.SCardConnect(hcontext, str(self.current_reader), scard.SCARD_SHARE_DIRECT, 0)
            if result != scard.SCARD_S_SUCCESS:
                raise RuntimeError("connect: " + scard.SCardGetErrorMessage(result))
            reply = []
            for apdu, pause in steps:
                result, reply = scard.SCardControl(hcard, scard.SCARD_CTL_CODE(3500), list(apdu))
                if result != scard.SCARD_S_SUCCESS:
                    raise RuntimeError("escape command: " + scard.SCardGetErrorMessage(result))
                if pause:
                    time.sleep(pause)
            self.direct_problem = None
            return list(reply or [])
        except Exception as e:
            if self.direct_problem != str(e):       # only log each different problem once
                self.direct_problem = str(e)
                log(f"Could not send a command straight to the reader ({e}). "
                    f"Run 'Enable reader beeps.bat' once, then unplug and replug the reader.")
            return None
        finally:
            try:
                if hcard is not None:
                    scard.SCardDisconnect(hcard, scard.SCARD_LEAVE_CARD)
                if hcontext is not None:
                    scard.SCardReleaseContext(hcontext)
            except Exception:
                pass

    def setup_reader(self):
        """Stop the ACR1252U from beeping or lighting up on its own when a tag arrives.
        The setting is stored inside the reader, so it's only written when it needs to change."""
        wanted = BEHAVIOR_IDLE_LIGHT if self.idle_light else BEHAVIOR_DARK
        reply = self.direct_commands([(ESC_READ_BEHAVIOR, 0)])
        if reply is None or (len(reply) >= 6 and reply[0] == 0xE1 and reply[5] == wanted):
            return
        if self.direct_commands([(ESC_SET_BEHAVIOR + [wanted], 0)]) is not None:
            log("Reader set up: no automatic beeps or lights on tags.")

    def signal_direct(self, kind):
        """Red light + beeps after the tag has already left."""
        beeps, length = DIRECT_PATTERNS[kind]
        steps = []
        for _ in range(beeps):
            steps.append((ESC_LED + [0x01], 0))                   # red on
            steps.append((ESC_BUZZER + [length], length / 100))   # beep (and wait for it)
            steps.append((ESC_LED + [0x00], 0.2))                 # red off, pause
        self.direct_commands(steps)

    @staticmethod
    def disconnect(conn):
        try:
            conn.disconnect()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Member sync: downloads the member list from Club Automation every minute
# ---------------------------------------------------------------------------

class MemberSync(threading.Thread):
    """Club Automation's list is the live list. A copy is saved on this PC, so a restart
    without internet still lets members in. The copy is only rewritten when the list changes."""

    REMIND_MINUTES = 30            # while syncs keep failing, log a reminder this often

    def __init__(self, controller, cfg):
        super().__init__(daemon=True, name="member sync")
        self.ctl = controller
        self.interval = max(1.0, cfg.getfloat("members", "sync_minutes")) * 60
        self.report_id = cfg.get("daxko", "report_id").strip() or "1"
        wanted = cfg.get("members", "allowed_statuses") + "," + cfg.get("members", "always_allow_statuses")
        self.statuses = list(dict.fromkeys(x.strip() for x in wanted.split(",") if x.strip()))
        self.cache_file = os.path.join(DATA_DIR, "members_cache.json")
        # Anyone with a user group containing this word (e.g. "Staff") counts as Staff.
        self.staff_keyword = cfg.get("members", "staff_group_keyword").strip()
        # Quiet hours: no member downloads during this window (e.g. 22:45-05:15), to save API calls.
        self.pause = self._parse_pause(cfg.get("members", "sync_pause"))
        self.last_records = None       # the last list applied, to spot "no change"
        self.failing_since = None
        self.last_reminder = 0

    # ---- saved copy ----
    def load_saved_copy(self):
        """Use the last good list until the first sync finishes."""
        try:
            with open(self.cache_file, encoding="utf-8") as f:
                data = json.load(f)
            self.ctl.members.apply_records(data["records"], source=f"the saved copy from {data['saved_at']}",
                                           has_payment=data.get("has_payment", True))
            self.last_records = data["records"]
            return True
        except FileNotFoundError:
            log("No saved member list yet. Members will be let in after the first download.")
        except (OSError, ValueError, KeyError, TypeError) as e:
            log(f"Could not use the saved member list: {e}")
        return False

    def _save_copy(self, records, has_payment):
        try:
            tmp = self.cache_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"saved_at": now_text(), "has_payment": has_payment, "records": records}, f)
            os.replace(tmp, self.cache_file)
        except OSError as e:
            log(f"Could not save a copy of the member list: {e}")

    # ---- quiet hours ----
    @staticmethod
    def _parse_pause(text):
        """'22:45-05:15' -> (1365, 315) in minutes after midnight. Blank or invalid -> None."""
        text = (text or "").strip()
        if not text:
            return None
        m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", text)
        if not m or int(m[1]) > 23 or int(m[3]) > 23 or int(m[2]) > 59 or int(m[4]) > 59:
            log(f"Ignoring sync_pause = {text}: use 24-hour times like 22:45-05:15.")
            return None
        start, end = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
        return (start, end) if start != end else None

    @staticmethod
    def _minutes_now():
        now = datetime.datetime.now()
        return now.hour * 60 + now.minute + now.second / 60

    def paused(self):
        if not self.pause:
            return False
        start, end, now = self.pause[0], self.pause[1], self._minutes_now()
        return start <= now < end if start < end else (now >= start or now < end)

    def _seconds_until_resume(self):
        return max(30.0, ((self.pause[1] - self._minutes_now()) % 1440) * 60 + 5)

    # ---- syncing ----
    def run(self):
        first, was_paused = True, False
        while True:
            paused = self.paused()
            if paused != was_paused and not first:
                log("Quiet hours: member downloads paused." if paused else "Quiet hours over: member downloads resumed.")
            was_paused = paused
            if first or not paused:                 # always sync once at start, even in quiet hours
                self.sync_once()
            first = False
            time.sleep(self._seconds_until_resume() if self.paused() else self.interval)

    def sync_once(self):
        try:
            rows = fetch_members(self.ctl.daxko, self.report_id, self.statuses)
            records, has_payment, _ = rows_to_records(rows, self.staff_keyword)
            records = self._mark_staff(records)
            if records != self.last_records:        # only rebuild and save when something changed
                self.ctl.members.apply_records(records, source="Club Automation", has_payment=has_payment)
                self._save_copy(records, has_payment)
                self.last_records = records
            if self.failing_since:
                log("Member download working again.")
                alerts.fixed("members", "Member downloads from Club Automation are working again.")
            self.failing_since = None
        except Exception as e:                      # any error: keep the current list, try again next time
            reason = str(e) if isinstance(e, (DaxkoError, ValueError)) else f"{type(e).__name__}: {e}"
            now = time.time()
            alerts.problem("members", f"Member downloads have failed for 10 minutes: {reason}. "
                                      "Members still get in with the saved list.", wait_minutes=10)
            if self.failing_since is None:
                self.failing_since = now
                self.last_reminder = now
                log(f"Member download failed: {reason}. Still using the current list.")
            elif now - self.last_reminder >= self.REMIND_MINUTES * 60:
                self.last_reminder = now
                minutes = round((now - self.failing_since) / 60)
                log(f"Member download still failing after {minutes} minutes: {reason}. Still using the current list.")

    def _mark_staff(self, records):
        """Anyone with a staff user group counts as Staff (let in no matter what),
        even if their Member Status says Active."""
        staff_label = next(iter(sorted(self.ctl.members.always)), "staff").title()
        for rec in records:
            if rec.pop("is_staff", False) and rec["status"].lower() not in self.ctl.members.always:
                rec["status"] = staff_label
        return records


# ---------------------------------------------------------------------------
# The decider: ties members, reader, relay and check-ins together
# ---------------------------------------------------------------------------

class Controller:
    def __init__(self, cfg):
        self.cfg = cfg
        self.members = MemberList(cfg.get("members", "allowed_statuses"),
                                  cfg.get("members", "allowed_payment_methods"),
                                  cfg.get("members", "payment_exempt_statuses"),
                                  cfg.get("members", "always_allow_statuses"))
        self.relay = Relay(cfg)
        self.repeat_seconds = cfg.getfloat("reader", "repeat_tap_seconds")
        self.keep_days = max(1, cfg.getint("logs", "keep_days"))
        self.last_let_in = {}
        self.lock = threading.Lock()
        self.reader = ReaderWatcher(cfg, self.handle_tag)
        self.daxko = DaxkoClient(cfg, ROOT_DIR)
        self.checkins = CheckinSender(self.daxko, cfg, ROOT_DIR)
        self.sync = MemberSync(self, cfg)

    def start(self):
        self.sync.load_saved_copy()                 # members get in right away, even without internet
        self.reader.start()
        self.checkins.start()
        self.sync.start()
        threading.Thread(target=self._daily_cleanup, daemon=True, name="log cleanup").start()

    def _daily_cleanup(self):
        while True:
            try:
                delete_old_logs(self.keep_days)
            except Exception as e:
                log(f"Log cleanup failed: {e}")
            time.sleep(86400)

    def handle_tag(self, text, uid, read_failed=False):
        if read_failed:
            return self._record({"code": f"UID {uid}", "name": "", "status": "", "result": "Tap again",
                                 "reason": "Tag could not be read. Tap again and hold it flat until the beep.",
                                 "relay": ""})
        if text is None:
            return self._record({"code": f"UID {uid}", "name": "", "status": "", "result": "Denied",
                                 "reason": "No text code found on this tag", "relay": ""})
        return self.handle_code(text)

    def handle_code(self, text):
        code = normalize(text)
        with self.lock:
            last = self.last_let_in.get(code)
        if last and time.time() - last < self.repeat_seconds:
            return None                             # this tag was just let in: don't open twice
        decision = self.members.lookup(code)
        relay_note, result = "", "Denied"
        if decision["allowed"]:
            with self.lock:
                self.last_let_in[code] = time.time()
            ok, relay_note = self.relay.pulse()
            result = "Allowed" if ok else "Relay problem"
            if ok:
                alerts.fixed("relay", "The relay is clicking again.")
            else:
                alerts.problem("relay", f"The turnstile did not open for an allowed member. {relay_note}")
            if ok and not self.relay.practice:
                # Tell Club Automation in the background, so the turnstile never waits.
                self.checkins.add(decision["name"], decision["code"], decision.get("user_id"))
        return self._record({"code": decision["code"], "name": decision["name"], "status": decision["status"],
                             "result": result, "reason": decision["reason"], "relay": relay_note})

    def _record(self, entry):
        entry["time"] = now_text()
        who = entry["name"] or (entry["code"] if entry["code"].startswith("UID") else mask(entry["code"]))
        extra = entry["reason"] or ("" if entry["relay"] == "Relay clicked" else entry["relay"])
        log(f"{entry['result'].upper():8} {who}  {extra}".rstrip())
        path = os.path.join(LOG_DIR, "taps", f"taps-{datetime.date.today():%Y-%m-%d}.csv")
        fields = ["time", "code", "name", "status", "result", "reason", "relay"]
        try:
            new_file = not os.path.exists(path)
            with open(path, "a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                if new_file:
                    w.writeheader()
                w.writerow({k: entry.get(k, "") for k in fields})
        except OSError as e:
            log(f"Could not write the tap log: {e}")
        return entry


# ---------------------------------------------------------------------------

def already_running():
    """True if another copy of the program is running. Two copies would open the gate and send
    check-ins twice per tap, so the second copy stops. Uses a Windows named mutex (no port needed)."""
    if os.name != "nt":
        return False
    import ctypes
    kernel32 = ctypes.windll.kernel32
    already_running.handle = kernel32.CreateMutexW(None, False, "Global\\TFC_Turnstile")
    return kernel32.GetLastError() == 183      # ERROR_ALREADY_EXISTS


def log_thread_crash(args):
    part = args.thread.name if args.thread else "program"
    log(f"ERROR in the {part} part: {args.exc_type.__name__}: {args.exc_value}")
    alerts.send("Turnstile error", f"The {part} part stopped: {args.exc_type.__name__}: {args.exc_value}. "
                "Click Restart Turnstile.", 5, "rotating_light")
    log("".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)).strip())


def main():
    make_folders()
    cfg, missing = load_settings()
    running = already_running()
    messages.use_feed(VIEWER_DIR, fresh=not running)
    if running:
        log("The turnstile is already running. A second copy was started and stopped, so taps aren't handled twice.")
        return 0
    log(f"Turnstile version {VERSION} starting.")
    alerts.setup(cfg)
    if missing:
        text = ("Missing from settings.ini: " + ", ".join(missing) + ". The turnstile cannot start. "
                "Fix settings.ini, then click Restart Turnstile.")
        log(text)
        alerts.send("Turnstile not started", text, 5, "rotating_light", wait=True)
        return 1
    threading.excepthook = log_thread_crash
    controller = Controller(cfg)
    controller.start()
    log(f"Turnstile is running. Relay: {controller.relay.describe()}. "
        f"Members download every {controller.sync.interval / 60:g} minute(s).")
    if cfg.getboolean("alerts", "send_start_alert"):
        alerts.send("Turnstile started", "The turnstile program started.", 2, "door")
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
    except Exception as e:
        log("The turnstile stopped because of an error:\n" + traceback.format_exc().strip())
        alerts.send("Turnstile stopped", f"The turnstile program stopped because of an error: "
                    f"{type(e).__name__}: {e}. Click Restart Turnstile.", 5, "rotating_light", wait=True)
        sys.exit(1)
