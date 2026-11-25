"""
Tennis & Fitness Centre - Turnstile Controller (test version)

What this program does:
  1. Loads the newest member CSV export from the "members" folder.
  2. Watches the USB NFC reader. When a tag is tapped, it reads the text code on it.
  3. Looks the code up in the member list (Active and Staff are let in by default).
  4. If allowed, tells the Waveshare network relay to click, which opens the turnstile.
  5. Shows everything on a status page at http://localhost:8080

Settings live in settings.ini (open it with Notepad). You should never need to edit this file.
"""

import configparser
import csv
import datetime
import glob
import json
import os
import re
import socket
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from daxko import CheckinSender, DaxkoClient, DaxkoError, fetch_members, rows_to_records

# Folder layout:
#   turnstile\Start Turnstile.bat, settings.ini   <- the only files you touch
#   turnstile\program\                            <- this code and the status pages
#   turnstile\data\                               <- saved member list, check-in queue, API counter
#   turnstile\logs\taps, logs\checkins, logs\api  <- daily logs
#   turnstile\tools\                              <- tests and one-time setup
APP_DIR = os.path.dirname(os.path.abspath(__file__))          # turnstile\program
ROOT_DIR = os.path.dirname(APP_DIR)                           # turnstile
DATA_DIR = os.path.join(ROOT_DIR, "data")
LOG_DIR = os.path.join(ROOT_DIR, "logs")
SETTINGS_FILE = os.path.join(ROOT_DIR, "settings.ini")
STATUS_PAGE_FILE = os.path.join(APP_DIR, "status.html")
API_PAGE_FILE = os.path.join(APP_DIR, "api.html")


def tidy_folders():
    """Create the folders, and move files left over from the old one-folder layout into place."""
    for sub in ("taps", "checkins", "api"):
        os.makedirs(os.path.join(LOG_DIR, sub), exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    for name in ("members_cache.json", "checkin_queue.json", "daxko_usage.json",
                 "problems.csv", "learned_tag_ids.json"):
        old, new = os.path.join(ROOT_DIR, name), os.path.join(DATA_DIR, name)
        if os.path.exists(old) and not os.path.exists(new):
            try:
                os.replace(old, new)
            except OSError:
                pass
    for name in os.listdir(LOG_DIR):
        sub = ("taps" if name.startswith("taps-") else
               "checkins" if name.startswith("checkins-") else
               "api" if name.startswith("daxko-api-") else None)
        if sub:
            try:
                os.replace(os.path.join(LOG_DIR, name), os.path.join(LOG_DIR, sub, name))
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

DEFAULTS = {
    "members": {
        "folder": "members",
        "allowed_statuses": "Active, Staff",
        "match_mode": "exact",
        "allowed_payment_methods": "credit card, bank account",
        "payment_exempt_statuses": "Staff",
        "always_allow_statuses": "Staff",
        "member_source": "csv",
        "sync_minutes": "5",
        "staff_group_keyword": "staff",
        "sync_pause": "",
    },
    "relay": {
        "practice_mode": "yes",
        "ip": "192.168.1.200",
        "port": "4196",
        "relay_number": "1",
        "pulse_ms": "300",
        "protocol": "rtu",
    },
    "reader": {
        "name_contains": "",
        "repeat_tap_seconds": "1.5",
        "feedback": "auto",
        "reader_idle_light": "yes",
        "detection": "events",
        "learn_tag_ids": "no",

    },
    "status_page": {
        "port": "8080",
        "open_browser_on_start": "yes",
    },
}


def load_settings():
    cfg = configparser.ConfigParser()
    cfg.read_dict(DEFAULTS)
    if os.path.exists(SETTINGS_FILE):
        cfg.read(SETTINGS_FILE, encoding="utf-8")
    return cfg


def now_text():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(message):
    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {message}", flush=True)


# ---------------------------------------------------------------------------
# Member list (from the Club Automation CSV export)
# ---------------------------------------------------------------------------

# A code is an optional letter N followed by 5-7 digits, e.g. 123456 or N123456.
# Front desk notes in the same field ("bday pls 123456") are ignored.
CODE_PATTERN = re.compile(r"(?<![A-Za-z0-9])([Nn]?\d{5,7})(?!\d)")
# If the field has no number code, a single word with no spaces (4+ letters/digits) is used as-is.
# Fields with spaces ("photo pls") are treated as notes, not codes.
SINGLE_WORD_CODE = re.compile(r"[A-Za-z0-9]{4,}")
NORMAL_CODE = re.compile(r"[Nn]?\d{5,7}")


def is_single_word_code(field):
    # Skip words with a note glued to a number (e.g. "signcontract010487"); those go on the fix list.
    return bool(SINGLE_WORD_CODE.fullmatch(field)) and (field.isdigit() or not re.search(r"\d{5,}", field))


def normalize(code):
    return (code or "").strip().upper()


def extract_codes(text):
    return [normalize(c) for c in CODE_PATTERN.findall(text or "")]


def read_csv_rows(path):
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            with open(path, newline="", encoding=encoding) as f:
                return list(csv.reader(f))
        except UnicodeDecodeError:
            continue
    raise ValueError("Could not read the file's text encoding")


class MemberList:
    def __init__(self, folder, allowed_statuses, match_mode="exact",
                 allowed_payment_methods="", payment_exempt_statuses="", always_allow_statuses=""):
        self.folder = folder
        self.exact = match_mode.strip().lower() != "flexible"
        split = lambda text: {x.strip().lower() for x in text.split(",") if x.strip()}
        self.allowed_payments = split(allowed_payment_methods)      # empty = no payment rule
        # Always-allowed statuses (Staff): let in no matter what, as long as the tag matches their code.
        self.always = split(always_allow_statuses)
        self.payment_exempt = split(payment_exempt_statuses) | self.always
        self.allowed = {s.strip().lower() for s in allowed_statuses.split(",") if s.strip()} | self.always
        self.lock = threading.Lock()
        self.by_code = {}
        self.file_name = None
        self.file_mtime = None
        self.source = None          # where the live list came from, shown on the status page
        self.kind = None            # "csv", "api" or "saved"
        self.rejected = (None, None)
        self.loaded_at = None
        self.summary = {}
        self.problems = []
        self.message = "No member file loaded yet"

    def newest_file(self):
        files = glob.glob(os.path.join(self.folder, "*.csv"))
        return max(files, key=os.path.getmtime) if files else None

    def reload_if_changed(self, force=False):
        path = self.newest_file()
        if not path:
            self.message = f"No CSV file found in the '{os.path.basename(self.folder)}' folder"
            return
        mtime = os.path.getmtime(path)
        if not force and (path, mtime) in ((self.file_name, self.file_mtime), self.rejected):
            return
        try:
            self._load(path, mtime)
            self.rejected = (None, None)
        except Exception as e:  # keep the old list if the new file is bad
            self.rejected = (path, mtime)
            still = " Still using the previous list." if self.by_code else ""
            self.message = f"Could not load {os.path.basename(path)}: {e}.{still}"
            log(self.message)

    def _load(self, path, mtime):
        """Read a Club Automation CSV export and turn it into member records."""
        rows = read_csv_rows(path)
        header_index = next(
            (i for i, r in enumerate(rows[:20]) if any(c.strip() == "Access Card Number" for c in r)),
            None,
        )
        if header_index is None:
            raise ValueError("no 'Access Card Number' column found")
        header = [c.strip() for c in rows[header_index]]

        def col(name):
            return header.index(name) if name in header else None

        c_first, c_last = col("First name"), col("Last name")
        c_card, c_status = col("Access Card Number"), col("Member Status")
        c_payment = col("EFT Payment Method")
        # Club Automation's user ID, needed to send check-ins. Add it to the report if it's missing.
        c_user_id = next((col(n) for n in ("System ID", "User ID", "UserId", "User Id", "Member ID",
                                           "Member Id", "ID", "Id") if col(n) is not None), None)
        if c_status is None:
            raise ValueError("no 'Member Status' column found")

        records = []
        for r in rows[header_index + 1:]:
            if not any(cell.strip() for cell in r):
                continue
            get = lambda i: r[i].strip() if i is not None and i < len(r) else ""
            records.append({"name": f"{get(c_first)} {get(c_last)}".strip(), "status": get(c_status),
                            "card": get(c_card), "payment": get(c_payment), "user_id": get(c_user_id)})
        self.apply_records(records, source=os.path.basename(path), kind="csv",
                           has_payment=c_payment is not None, has_user_ids=c_user_id is not None)
        with self.lock:
            self.file_name = path
            self.file_mtime = mtime

    def apply_records(self, records, source, kind, has_payment=True, has_user_ids=True, write_report=True):
        """Apply the entry rules to a list of members and make it the live list.
        records: [{"name", "status", "card", "payment", "user_id"}] from the CSV or from Club Automation.
        Raises ValueError (and keeps the current list) if the new list looks wrong."""
        payment_rule = bool(self.allowed_payments) and has_payment
        payment_warning = ""
        if self.allowed_payments and not has_payment:
            # Never lock everyone out because a column is missing: skip the rule and say so.
            payment_warning = ("The member list has no 'EFT Payment Method' column, so the payment rule "
                               "is NOT being checked.")

        by_code, problems = {}, []
        people = allowed_people = allowed_without_card = payment_denied = 0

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
                reason = f"No credit card or bank account on file (payment method: {payment or 'blank'})"
                if card_field:
                    payment_denied += 1
            people += 1
            if is_allowed:
                allowed_people += 1

            staff = status.lower() in self.always
            if self.exact and staff:
                # Staff always get in: their tag matches the whole field OR a code found inside it,
                # so notes in the field can't lock them out (and extra characters don't block them).
                codes = list(dict.fromkeys(([normalize(card_field)] if card_field else []) +
                                           extract_codes(card_field)))
                if card_field and not extract_codes(card_field) and not is_single_word_code(card_field):
                    problems.append({"name": name, "status": status, "card_field": card_field,
                                     "problem": "Staff member with no usable code in the field. "
                                                "Only a tag with exactly this text will work."})
            elif self.exact:
                # Exact mode: the whole field is the code. "123456" only matches a tag reading 123456,
                # so adding anything to the field (e.g. "123456x") blocks that member on purpose.
                codes = [normalize(card_field)] if card_field else []
                looks_normal = bool(NORMAL_CODE.fullmatch(card_field)) or is_single_word_code(card_field)
                if is_allowed and card_field and not looks_normal:
                    problems.append({"name": name, "status": status, "card_field": card_field,
                                     "problem": "Not a normal code (has notes, or was blocked on purpose). "
                                                "Only a tag with exactly this text will work."})
            else:
                codes = extract_codes(card_field)
                if not codes and is_single_word_code(card_field):
                    codes = [normalize(card_field)]  # a one-word code like "Nomoretag"
                if is_allowed and card_field and not codes:
                    problems.append({"name": name, "status": status, "card_field": card_field,
                                     "problem": "No usable code in the Access Card Number field"})
            if is_allowed and not card_field:
                allowed_without_card += 1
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
        old_count = self.summary.get("allowed_codes", 0)
        if old_count and allowed_codes < old_count * 0.5:
            raise ValueError(f"it only has {allowed_codes} usable codes, down from {old_count}")

        with self.lock:
            self.by_code = by_code
            self.problems = problems
            self.source = source
            self.kind = kind
            self.loaded_at = now_text()
            self.summary = {
                "people": people,
                "allowed_people": allowed_people,
                "allowed_codes": allowed_codes,
                "allowed_without_card": allowed_without_card,
                "problems": len(problems),
                "payment_denied": payment_denied,
                "has_user_ids": has_user_ids,
            }
            self.message = payment_warning or "OK"
        if write_report:
            self._write_problem_report()
            log(f"Loaded {source}: {allowed_codes} codes will be let in "
                f"({len(problems)} records need fixing, see data\\problems.csv; "
                f"{payment_denied} denied for no credit card or bank account)")
            if payment_warning:
                log(payment_warning)

    def _write_problem_report(self):
        path = os.path.join(DATA_DIR, "problems.csv")
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=["name", "status", "card_field", "problem"])
                w.writeheader()
                w.writerows(self.problems)
        except OSError as e:
            log(f"Could not write problems.csv: {e}")

    def names_for(self, code):
        with self.lock:
            return [x["name"] for x in self.by_code.get(normalize(code), [])]

    def lookup(self, text):
        code = normalize(text)
        with self.lock:
            recs = self.by_code.get(code)
            if not recs and not self.exact:
                found = extract_codes(code)
                if found:
                    code = found[0]
                    recs = self.by_code.get(code)
        if not recs:
            reason = ("Code not found among Active/Staff members" if self.kind in ("api", "saved")
                      else "Code not found in the member list")
            return {"allowed": False, "code": code, "name": "", "status": "", "reason": reason}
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
        self.last_result = "Not used yet"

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
            return "Practice mode (relay is not clicked)"
        return f"Relay {self.index + 1} at {self.ip}:{self.port}"

    def pulse(self):
        if self.practice:
            self.last_result = "Practice mode: would have opened"
            return True, self.last_result
        frame = self.frame()
        with self.lock:
            try:
                with socket.create_connection((self.ip, self.port), timeout=1.5) as s:
                    s.settimeout(1.5)
                    s.sendall(frame)
                    reply = s.recv(64)
            except OSError as e:
                self.last_result = f"Could not reach the relay at {self.ip}:{self.port} ({e})"
                return False, self.last_result
        if not reply:
            self.last_result = "Relay did not reply"
            return False, self.last_result
        function_code = reply[7] if self.protocol == "tcp" and len(reply) > 7 else reply[1] if len(reply) > 1 else None
        if function_code == 0x85:
            self.last_result = "Relay rejected the command (check relay_number in settings)"
            return False, self.last_result
        self.last_result = "Relay clicked"
        return True, self.last_result


# ---------------------------------------------------------------------------
# NFC tag reading (NTAG213 with a plain-text NDEF record)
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


def is_member_tag(atr):
    """True for simple NFC sticker/fob tags (like NTAG213). False for phones, watches, and bank cards.
    Readers describe a tag with an "ATR". Simple tags get a standard one containing A0 00 00 03 06
    followed by 03 (ISO 14443-3, a plain memory tag). Phone wallets and bank cards don't."""
    atr = bytes(atr or [])
    marker = bytes([0xA0, 0x00, 0x00, 0x03, 0x06])
    i = atr.find(marker)
    return i != -1 and len(atr) > i + 5 and atr[i + 5] == 0x03


class TagReadError(Exception):
    """The tag left the reader before all of its data was read."""


class FastReadUnsupported(Exception):
    """The reader didn't understand the one-exchange read; use normal reads instead."""


# NTAG "FAST_READ" sent through the ACR122U's radio chip: reads pages 4-11 (32 bytes) in one exchange.
ACR122U_FAST_READ = [0xFF, 0x00, 0x00, 0x00, 0x05, 0xD4, 0x42, 0x3A, 0x04, 0x0B]


def read_tag_text(conn, fast_read=False):
    """Read user memory from an NTAG21x tag (pages 4+) and return its text record.
    Returns None if the tag was read completely but has no text on it.
    Raises TagReadError if the tag was pulled away before the read finished."""
    mem = bytearray()
    page = 4
    if fast_read:
        data, sw1, _ = conn.transmit(ACR122U_FAST_READ)
        if sw1 != 0x90 or len(data) < 3 or data[0] != 0xD5 or data[1] != 0x43:
            raise FastReadUnsupported()
        if data[2] != 0x00:
            raise TagReadError("tag left during fast read")
        mem += bytes(data[3:])
        page = 4 + len(mem) // 4
        msg, finished = find_ndef_message(mem)
        if finished:
            return text_from_ndef(msg) if msg else None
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


# ACR122U commands for the reader's own light and beeper.
# LED command layout: FF 00 40 [LED control] 04 [on time] [off time] [repeats] [beep during on time]
# Times are in 100 ms steps. Each flash and its beep share the same "on time", so they start and stop together.
ACR122U_NO_AUTO_BEEP = [0xFF, 0x00, 0x52, 0x00, 0x00]                          # don't beep the moment a tag is seen
ACR122U_SIGNAL_NO = [0xFF, 0x00, 0x40, 0x5D, 0x04, 0x02, 0x02, 0x02, 0x01]     # denied: 2 x (red + beep 0.2 s, pause 0.2 s)
ACR122U_SIGNAL_RETRY = [0xFF, 0x00, 0x40, 0x5D, 0x04, 0x03, 0x01, 0x01, 0x01]  # tap again: red + one beep 0.3 s
# Allowed: no light or beep. The turnstile opening is the signal.

# ACR1252U. It understands the same FF 00 40 light/beep command while a tag is on the reader.
# The final light state is "off" (5C instead of 5D) because this reader's idle light is not solid red.
ACR1252U_SIGNAL_NO = [0xFF, 0x00, 0x40, 0x5C, 0x04, 0x02, 0x02, 0x02, 0x01]    # denied: 2 x (red + beep 0.2 s)
ACR1252U_SIGNAL_RETRY = [0xFF, 0x00, 0x40, 0x5C, 0x04, 0x03, 0x01, 0x01, 0x01] # tap again: red + one beep 0.3 s
# With no tag present, the ACR1252U only takes its own "escape" commands, so patterns are timed here.
ACR1252U_ESC_LED = [0xE0, 0x00, 0x00, 0x29, 0x01]          # + LED status byte (bit 0 = red, bit 1 = green)
ACR1252U_ESC_BUZZER = [0xE0, 0x00, 0x00, 0x28, 0x01]       # + duration in 10 ms steps
ACR1252U_ESC_READ_BEHAVIOR = [0xE0, 0x00, 0x00, 0x21, 0x00]
ACR1252U_ESC_SET_BEHAVIOR = [0xE0, 0x00, 0x00, 0x21, 0x01] # + behavior byte (saved inside the reader)
# Behavior byte: nothing beeps or lights up by itself when a tag arrives or is read.
#   0x42 = only the slow green "ready" blink while waiting for a tag.   0x00 = reader stays dark.
ACR1252U_BEHAVIOR_IDLE_LIGHT = 0x42
ACR1252U_BEHAVIOR_DARK = 0x00
ACR1252U_DIRECT_PATTERNS = {   # (number of beeps, beep length in 10 ms steps)
    "no": (2, 20),
    "retry": (1, 30),
}


class ReaderWatcher(threading.Thread):
    def __init__(self, cfg, on_tag, on_ignored=None):
        super().__init__(daemon=True)
        self.on_ignored = on_ignored or (lambda brief=False: None)
        self.name_filter = cfg.get("reader", "name_contains").strip().lower()
        self.feedback_setting = cfg.get("reader", "feedback").strip().lower()
        self.idle_light = cfg.getboolean("reader", "reader_idle_light")
        self.model = None
        self.detection = cfg.get("reader", "detection").strip().lower()
        self.active_conn = None
        self.direct_problem = None
        self.fast_read = False
        self.auto_beep_off = False
        self.need_uid = False
        self.on_tag = on_tag
        self.status = "Starting"
        self.connected = False
        self.feedback = False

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
            self.status = "Reader software missing. Run 'Install (one time).bat' first."
            log(self.status)
            return
        self.SmartcardException = SmartcardException

        while True:
            try:
                available = readers()
                if not available:
                    self.connected = False
                    self.status = "No reader found. Check the USB cable."
                    time.sleep(2)
                    continue
                reader = self.pick_reader(available)
                self.current_reader = reader
                self.connected = True
                self.status = f"Ready: {reader}"
                name = str(reader).lower()
                self.model = "acr1252u" if "acr1252" in name else "acr122u" if "acr122" in name else None
                if self.feedback_setting in ("acr122u", "acr1252u"):
                    self.model = self.feedback_setting
                self.feedback = self.feedback_setting != "off" and self.model is not None
                self.fast_read = self.model == "acr122u"       # the one-exchange read is ACR122U-only
                if self.model == "acr1252u":
                    # Tell the reader not to beep or light up on its own; it remembers this.
                    self.auto_beep_off = self.setup_acr1252u()
                else:
                    # Silence the reader's own "tag seen" beep once, up front, so taps don't wait on it.
                    self.auto_beep_off = (not self.feedback) or self.send_direct(ACR122U_NO_AUTO_BEEP, quiet=True)

                if self.detection == "polling":
                    self._poll(reader, readers)
                    continue

                # Event mode: Windows tells us the instant a tag arrives (no polling gaps).
                request = CardRequest(readers=[reader], timeout=2, newcardonly=True)
                recheck = False
                while True:
                    if recheck:
                        # The last tap wasn't read. If the member already tapped again while the
                        # beep was playing, their tag is sitting there now: read it right away
                        # instead of waiting for them to lift it and tap a third time.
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
                            break                   # reader was unplugged
                        continue
                    recheck = self.handle_card(service.connection) is False
            except Exception as e:
                self.connected = False
                self.status = f"Reader error: {e}"
                time.sleep(0.5)

    def _poll(self, reader, readers):
        """Fallback mode: check for a tag every 50 ms."""
        last_uid = None
        while True:
            conn = reader.createConnection()
            try:
                conn.connect()
            except self.SmartcardException:
                last_uid = None
                time.sleep(0.05)
                if not readers():
                    return
                continue
            self.active_conn = conn
            try:
                uid = self.read_uid(conn)
                if uid != last_uid:
                    last_uid = uid
                    if not self.process(conn, uid):
                        last_uid = None             # read failed: try again right away if it's still there
            finally:
                self.disconnect(conn)
                self.disconnect(self.active_conn)
            time.sleep(0.05)

    def handle_card(self, conn):
        """Returns True if the tag was read, False if it wasn't (so we should look again soon)."""
        try:
            conn.connect()
        except self.SmartcardException:
            # Detected, but gone before it could be read (a very quick swipe, or a phone): ask for a re-tap.
            entry = self.on_tag(None, "unknown", read_failed=True)
            if self.feedback and entry:
                self.signal_retry_direct()
            return False
        self.active_conn = conn
        try:
            return self.process(conn)
        finally:
            self.disconnect(conn)
            self.disconnect(self.active_conn)

    def process(self, conn, uid=None):
        """Read the tag (retrying briefly), make the decision, then signal. Returns True on a good read.
        Kept to as few exchanges with the tag as possible, so quick taps have the best chance."""
        text, read_ok = None, False
        for _ in range(3):                          # three quick tries, then ask for a re-tap
            try:
                text = read_tag_text(conn, fast_read=self.fast_read)
                read_ok = True
                break
            except FastReadUnsupported:
                self.fast_read = False              # this reader can't do it: use normal reads from now on
            except (TagReadError, self.SmartcardException):
                time.sleep(0.03)
        if uid is None:
            # The tag ID is only needed for logging problem taps (or for learned IDs, if switched on),
            # so a good read goes straight to the decision without this extra exchange.
            uid = self.read_uid(conn) if (not read_ok or text is None or self.need_uid) else "not read"
        self.active_conn = conn
        entry = self.on_tag(text, uid, read_failed=not read_ok)
        if self.feedback and not self.auto_beep_off and self.model == "acr122u":
            self.auto_beep_off = self.send(conn, ACR122U_NO_AUTO_BEEP)
        if self.feedback and entry and entry["result"] != "Allowed":
            kind = "retry" if entry["result"] == "Tap again" else "no"
            if self.model == "acr1252u":
                signal = ACR1252U_SIGNAL_RETRY if kind == "retry" else ACR1252U_SIGNAL_NO
            else:
                signal = ACR122U_SIGNAL_RETRY if kind == "retry" else ACR122U_SIGNAL_NO
            if not self.send(conn, signal):
                # The tag already left, so the reader can't be reached through it. Talk to it directly.
                self.disconnect(conn)
                if self.model == "acr1252u":
                    self.signal_direct_acr1252u(kind)
                else:
                    self.send_direct(signal)
        return read_ok

    def signal_retry_direct(self):
        """'Tap again' signal sent straight to the reader, for when there's no tag connection."""
        if self.model == "acr1252u":
            self.signal_direct_acr1252u("retry")
        else:
            self.send_direct(ACR122U_SIGNAL_RETRY)

    def read_uid(self, conn):
        try:
            data, sw1, _ = conn.transmit([0xFF, 0xCA, 0x00, 0x00, 0x00])
            return "".join(f"{b:02X}" for b in data) if sw1 == 0x90 else "unknown"
        except Exception:
            return "unknown"

    def send(self, conn, apdu):
        """Send a light/beep command through the tag connection. Returns False if it didn't go through."""
        try:
            _, sw1, _ = conn.transmit(apdu)
            return sw1 == 0x90
        except Exception:
            return False                            # light/beep is a nice-to-have; never let it stop a read

    def send_direct(self, apdu, quiet=False):
        """Send one light/beep command straight to the reader, with no tag present."""
        return self.direct_commands([(apdu, 0)], quiet=quiet) is not None

    def direct_commands(self, steps, quiet=False):
        """Send reader commands over the "escape" channel (no tag needed). steps = [(command, pause_s)].
        Returns the last reply, or None if it didn't work. Windows' built-in reader driver blocks this
        unless it's switched on (see 'Enable reader beeps.bat'); ACS's own driver usually allows it."""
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
            if not quiet and self.direct_problem != str(e):   # only log each different problem once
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

    def setup_acr1252u(self):
        """Stop the ACR1252U from beeping or lighting up on its own when a tag arrives.
        The setting is stored inside the reader, so it's only written when it needs to change."""
        wanted = ACR1252U_BEHAVIOR_IDLE_LIGHT if self.idle_light else ACR1252U_BEHAVIOR_DARK
        reply = self.direct_commands([(ACR1252U_ESC_READ_BEHAVIOR, 0)])
        if reply is None:
            return False
        if len(reply) >= 6 and reply[0] == 0xE1 and reply[5] == wanted:
            return True
        reply = self.direct_commands([(ACR1252U_ESC_SET_BEHAVIOR + [wanted], 0)])
        if reply is None:
            return False
        log("ACR1252U set up: no automatic beeps or lights on tags.")
        return True

    def signal_direct_acr1252u(self, kind):
        """Red light + beeps on the ACR1252U after the tag has already left."""
        beeps, length = ACR1252U_DIRECT_PATTERNS[kind]
        steps = []
        for _ in range(beeps):
            steps.append((ACR1252U_ESC_LED + [0x01], 0))                   # red on
            steps.append((ACR1252U_ESC_BUZZER + [length], length / 100))   # beep (and wait for it)
            steps.append((ACR1252U_ESC_LED + [0x00], 0.2))                 # red off, pause
        return self.direct_commands(steps) is not None

    @staticmethod
    def disconnect(conn):
        try:
            conn.disconnect()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Member sync: pulls the member list from Club Automation every few minutes
# ---------------------------------------------------------------------------

class MemberSync(threading.Thread):
    """member_source = api:     Club Automation's list is the live list. A copy is saved on this PC so a
                                restart without internet still lets members in.
       member_source = compare: pull from Club Automation but keep using the CSV, and report differences."""

    STALE_MINUTES = 30

    def __init__(self, controller, cfg):
        super().__init__(daemon=True)
        self.ctl = controller
        self.mode = cfg.get("members", "member_source").strip().lower()
        self.interval = max(1.0, cfg.getfloat("members", "sync_minutes")) * 60
        self.report_id = (cfg.get("daxko", "report_id", fallback="1") or "1").strip()
        wanted = cfg.get("members", "allowed_statuses") + "," + cfg.get("members", "always_allow_statuses")
        self.statuses = list(dict.fromkeys(x.strip() for x in wanted.split(",") if x.strip()))
        self.cache_file = os.path.join(DATA_DIR, "members_cache.json")
        self.wake = threading.Event()
        self.last_ok = None             # time.time() of the last good sync
        self.last_ok_text = ""
        self.problem = ""
        self.compare = None             # summary of the last comparison (compare mode)
        # Anyone with a user group containing this word (e.g. "Staff") counts as Staff.
        self.staff_keyword = cfg.get("members", "staff_group_keyword").strip()
        self.staff_count = None
        # Quiet hours: no member pulls during this window (e.g. 22:45-05:15), to save API calls.
        self.pause = self._parse_pause(cfg.get("members", "sync_pause"))
        self.resumed_at = time.time()

    # ---- saved copy ----
    def load_saved_copy(self):
        """Use the last good list from Club Automation until the first sync finishes."""
        try:
            with open(self.cache_file, encoding="utf-8") as f:
                data = json.load(f)
            self.ctl.members.apply_records(data["records"], source=f"saved copy from {data['saved_at']}",
                                           kind="saved", has_payment=data.get("has_payment", True),
                                           has_user_ids=data.get("has_user_ids", True))
            return True
        except (OSError, ValueError, KeyError, TypeError) as e:
            if not isinstance(e, FileNotFoundError):
                log(f"Could not use the saved member list: {e}")
            return False

    def _save_copy(self, records, has_payment, has_user_ids):
        try:
            tmp = self.cache_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"saved_at": now_text(), "has_payment": has_payment, "has_user_ids": has_user_ids,
                           "records": records}, f)
            os.replace(tmp, self.cache_file)
        except OSError as e:
            log(f"Could not save a copy of the member list: {e}")

    # ---- syncing ----
    def sync_now(self):
        self.wake.set()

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

    def _minutes_now(self):
        now = datetime.datetime.now()
        return now.hour * 60 + now.minute + now.second / 60

    def paused(self):
        if not self.pause:
            return False
        start, end, now = self.pause[0], self.pause[1], self._minutes_now()
        return start <= now < end if start < end else (now >= start or now < end)

    def _seconds_until_resume(self):
        end, now = self.pause[1], self._minutes_now()
        return max(30.0, ((end - now) % 1440) * 60 + 5)

    def run(self):
        first, forced, was_paused = True, False, False
        while True:
            paused = self.paused()
            if was_paused and not paused:
                self.resumed_at = time.time()
                log("Quiet hours over: member syncing resumed.")
            elif paused and not was_paused and not first:
                log("Quiet hours: member syncing paused to save API calls.")
            was_paused = paused
            # Sync once at startup and whenever 'Reload members' is pressed, even during quiet hours.
            if first or forced or not paused:
                self.sync_once()
            first = False
            timeout = self._seconds_until_resume() if self.paused() else self.interval
            forced = self.wake.wait(timeout)
            self.wake.clear()

    def sync_once(self):
        try:
            rows = fetch_members(self.ctl.daxko, self.report_id, self.statuses)
            records, has_payment, has_user_ids = rows_to_records(rows, self.staff_keyword)
            records = self._mark_staff(records)
            if self.mode == "api":
                self.ctl.members.apply_records(records, source="Club Automation", kind="api",
                                               has_payment=has_payment, has_user_ids=has_user_ids)
                self._save_copy(records, has_payment, has_user_ids)
            else:
                self._compare(records, has_payment, has_user_ids)
            self.last_ok = time.time()
            self.last_ok_text = now_text()
            self.problem = ""
        except (DaxkoError, ValueError) as e:
            self.problem = f"Member sync failed: {e}"
            log(self.problem + (". Still using the current list." if self.ctl.members.by_code else ""))

    def _mark_staff(self, records):
        """Anyone with a staff user group counts as Staff (let in no matter what),
        even if their Member Status says Active."""
        staff_label = next(iter(sorted(self.ctl.members.always)), "staff").title()
        count = 0
        for rec in records:
            if rec.pop("is_staff", False):
                count += 1
                if rec["status"].lower() not in self.ctl.members.always:
                    rec["status"] = staff_label
            elif rec["status"].lower() in self.ctl.members.always:
                count += 1
        self.staff_count = count
        return records

    def _compare(self, records, has_payment, has_user_ids):
        """Compare mode: build the Club Automation list on the side and report how it differs from the CSV."""
        m = self.ctl.members
        test = MemberList(m.folder, ",".join(self.statuses), "exact" if m.exact else "flexible",
                          ",".join(m.allowed_payments), ",".join(m.payment_exempt), ",".join(m.always))
        test.apply_records(records, source="Club Automation", kind="api", has_payment=has_payment,
                           has_user_ids=has_user_ids, write_report=False)

        def allowed(lst):
            with lst.lock:
                return {code: next(r for r in recs if r["allowed"])["name"]
                        for code, recs in lst.by_code.items() if any(r["allowed"] for r in recs)}
        csv_ok, api_ok = allowed(m), allowed(test)
        only_csv = sorted(set(csv_ok) - set(api_ok))
        only_api = sorted(set(api_ok) - set(csv_ok))
        path = os.path.join(LOG_DIR, f"compare-{datetime.date.today():%Y-%m-%d}.csv")
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["code", "name", "CSV says", "Club Automation says"])
                for code in only_csv:
                    rec = (test.by_code.get(code) or [{}])[0]
                    w.writerow([code, csv_ok[code], "let in", rec.get("reason") or "not an Active/Staff code"])
                for code in only_api:
                    rec = (m.by_code.get(code) or [{}])[0]
                    w.writerow([code, api_ok[code], rec.get("reason") or "not in the CSV", "let in"])
        except OSError as e:
            log(f"Could not write the comparison file: {e}")
        self.compare = {"same": len(set(csv_ok) & set(api_ok)), "only_csv": len(only_csv),
                        "only_api": len(only_api), "api_codes": len(api_ok), "csv_codes": len(csv_ok),
                        "file": os.path.basename(path)}
        log(f"Compare: {self.compare['same']} codes match. Only in the CSV: {len(only_csv)}. "
            f"Only in Club Automation: {len(only_api)}. Details in logs\\{os.path.basename(path)}")

    def state(self):
        paused = self.paused()
        since = max(self.last_ok or 0, self.resumed_at)
        stale = not paused and (self.last_ok is None and time.time() - self.resumed_at > 120
                                or time.time() - since > self.STALE_MINUTES * 60)
        resume = ""
        if paused:
            resume = f"{self.pause[1] // 60:02d}:{self.pause[1] % 60:02d}"
        return {"mode": self.mode, "last_ok": self.last_ok_text, "problem": self.problem,
                "paused_until": resume,
                "staff_count": self.staff_count,
                "stale": stale, "interval_minutes": round(self.interval / 60, 1), "compare": self.compare}


# ---------------------------------------------------------------------------
# The decider: ties members, reader, and relay together
# ---------------------------------------------------------------------------

class Controller:
    def __init__(self, cfg):
        self.cfg = cfg
        self.members = MemberList(os.path.join(ROOT_DIR, cfg.get("members", "folder")),
                                  cfg.get("members", "allowed_statuses"),
                                  cfg.get("members", "match_mode"),
                                  cfg.get("members", "allowed_payment_methods"),
                                  cfg.get("members", "payment_exempt_statuses"),
                                  cfg.get("members", "always_allow_statuses"))
        self.relay = Relay(cfg)
        self.repeat_seconds = cfg.getfloat("reader", "repeat_tap_seconds")
        self.recent = deque(maxlen=100)
        self.last_seen = {}
        self.lock = threading.Lock()
        self.learn_tag_ids = cfg.getboolean("reader", "learn_tag_ids")
        self.tag_id_file = os.path.join(DATA_DIR, "learned_tag_ids.json")
        self.tag_ids = self.load_tag_ids()
        self.reader = ReaderWatcher(cfg, self.handle_tag, self.handle_phone)
        self.reader.need_uid = self.learn_tag_ids
        tidy_folders()
        self.daxko = DaxkoClient(cfg, ROOT_DIR)
        self.checkins = CheckinSender(self.daxko, cfg, ROOT_DIR)
        self.source = cfg.get("members", "member_source").strip().lower()
        if self.source not in ("csv", "api", "compare"):
            log(f"Unknown member_source '{self.source}' in settings.ini; using csv.")
            self.source = "csv"
        if self.source != "csv" and not self.daxko.configured:
            log("member_source needs the Daxko credentials in settings.ini; using the CSV instead.")
            self.source = "csv"
        self.sync = MemberSync(self, cfg) if self.source != "csv" else None

    def start(self):
        if self.source == "api":
            # Start from the saved copy (or the CSV if there's no copy yet); the first sync replaces it.
            if not self.sync.load_saved_copy():
                self.members.reload_if_changed(force=True)
            log(f"Members come from Club Automation, synced every {self.sync.state()['interval_minutes']:g} minutes.")
        else:
            self.members.reload_if_changed(force=True)
            threading.Thread(target=self._watch_member_file, daemon=True).start()
        self.reader.start()
        self.checkins.start()
        if self.sync:
            self.sync.start()                       # logs in as part of the first sync
        elif self.daxko.configured:
            threading.Thread(target=self._daxko_login, daemon=True).start()

    def reload_members(self):
        """Status page 'Reload' button."""
        if self.source == "api":
            self.sync.sync_now()
            return "Syncing with Club Automation now"
        self.members.reload_if_changed(force=True)
        if self.sync:
            self.sync.sync_now()
        return self.members.message

    def _daxko_login(self):
        try:
            self.daxko.login()
            log("Daxko: logged in.")
        except DaxkoError as e:
            log(f"Daxko: {e}")

    def _watch_member_file(self):
        while True:
            time.sleep(10)
            self.members.reload_if_changed()

    def handle_phone(self, brief=False):
        with self.lock:
            last = self.recent[0] if self.recent else None
        if last and last["result"] == "Ignored" and time.time() - last.get("_t", 0) < 5:
            return                                  # don't fill the list while a phone sits on the reader
        if brief:
            reason = "Something was detected but could not be read. Usually a phone, or a very fast swipe."
        else:
            reason = "Phone or bank card, not a member tag. Move the phone away and tap the tag."
        self._record({"source": "Reader", "code": "", "name": "", "status": "", "result": "Ignored",
                      "reason": reason, "relay": "", "_t": time.time()})

    def handle_tag(self, text, uid, read_failed=False):
        known_uid = uid and uid != "unknown"
        if read_failed and known_uid and self.learn_tag_ids:
            learned = self.tag_ids.get(uid)
            # Too quick to read the code, but the reader caught the tag's ID and we've read this tag before.
            # Only trust it if that code still belongs to the same person it did when we learned it.
            if learned and learned.get("name") in self.members.names_for(learned["code"]):
                return self.handle_code(learned["code"], source="Tag", open_turnstile=True,
                                        note="Fast tap: recognized by tag ID")
        if read_failed:
            entry = {"source": "Tag", "code": f"UID {uid}", "name": "", "status": "",
                     "result": "Tap again", "reason": "Tag could not be read. Tap again and hold it flat until the beep.",
                     "relay": ""}
            self._record(entry)
            return entry
        if text is None:
            if known_uid:
                self.forget_tag_id(uid)             # tag was read in full and is blank: drop what we learned
            entry = {"source": "Tag", "code": f"UID {uid}", "name": "", "status": "",
                     "result": "Denied", "reason": "No text code found on this tag", "relay": ""}
            self._record(entry)
            return entry
        entry = self.handle_code(text, source="Tag", open_turnstile=True)
        if known_uid and self.learn_tag_ids and entry and entry.get("name"):
            self.remember_tag_id(uid, entry["code"], entry["name"])
        elif known_uid and self.learn_tag_ids and entry and not entry.get("name"):
            self.forget_tag_id(uid)                 # code isn't in the member list: don't keep an old match
        return entry

    # Tag ID memory: every clean read teaches the program which tag ID carries which code.
    def load_tag_ids(self):
        try:
            with open(self.tag_id_file, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        return {uid: v for uid, v in data.items() if isinstance(v, dict) and v.get("code") and v.get("name")}

    def remember_tag_id(self, uid, code, name):
        with self.lock:
            if self.tag_ids.get(uid) == {"code": code, "name": name}:
                return
            self.tag_ids[uid] = {"code": code, "name": name}
        self._save_tag_ids()

    def forget_tag_id(self, uid):
        with self.lock:
            if uid not in self.tag_ids:
                return
            del self.tag_ids[uid]
        self._save_tag_ids()

    def _save_tag_ids(self):
        with self.lock:
            data = dict(self.tag_ids)
        try:
            tmp = self.tag_id_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, self.tag_id_file)
        except OSError as e:
            log(f"Could not save learned tag IDs: {e}")

    def handle_code(self, text, source, open_turnstile, note=""):
        code = normalize(text)
        if source == "Tag":
            with self.lock:
                last_let_in = self.last_seen.get(code)
            if last_let_in and time.time() - last_let_in < self.repeat_seconds:
                return None                         # this tag was just let in: don't open twice
        decision = self.members.lookup(code)
        if source == "Tag" and decision["allowed"]:
            with self.lock:
                self.last_seen[code] = time.time()
        relay_note = ""
        result = "Allowed" if decision["allowed"] else "Denied"
        if decision["allowed"] and open_turnstile:
            ok, relay_note = self.relay.pulse()
            if not ok:
                result = "Relay problem"
            elif source == "Tag" and not self.relay.practice:
                # Tell Club Automation right away (in the background, so the turnstile never waits).
                self.checkins.add(decision["name"], decision["code"], decision.get("user_id"))
        elif decision["allowed"]:
            relay_note = "Checked only, turnstile not opened"
        entry = {"source": source, "code": decision["code"], "name": decision["name"],
                 "status": decision["status"], "result": result,
                 "reason": ". ".join(x for x in (note, decision["reason"]) if x),
                 "relay": relay_note}
        self._record(entry)
        return entry

    def open_once(self):
        ok, note = self.relay.pulse()
        entry = {"source": "Staff button", "code": "", "name": "", "status": "",
                 "result": "Allowed" if ok else "Relay problem", "reason": "", "relay": note}
        self._record(entry)
        return entry

    def _record(self, entry):
        entry["time"] = now_text()
        with self.lock:
            self.recent.appendleft(entry)
        who = entry["name"] or entry["code"] or entry["source"]
        extra = entry["reason"] or entry["relay"]
        log(f"{entry['result'].upper():8} {who}  {extra}")
        path = os.path.join(LOG_DIR, "taps", f"taps-{datetime.date.today():%Y-%m-%d}.csv")
        fields = ["time", "source", "code", "name", "status", "result", "reason", "relay"]
        try:
            new_file = not os.path.exists(path)
            with open(path, "a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                if new_file:
                    w.writeheader()
                w.writerow({k: entry.get(k, "") for k in fields})
        except OSError as e:
            log(f"Could not write the tap log: {e}")

    def state(self):
        m = self.members
        with self.lock:
            recent = list(self.recent)[:50]
        return {
            "reader": {"ok": self.reader.connected, "text": self.reader.status},
            "relay": {"practice": self.relay.practice, "text": self.relay.describe(),
                      "last": self.relay.last_result},
            "members": {"file": m.source, "kind": m.kind,
                        "loaded_at": m.loaded_at, "message": m.message, **m.summary},
            "sync": self.sync.state() if self.sync else None,
            "daxko": {"configured": self.daxko.configured, "ok": self.daxko.ok, "text": self.daxko.status,
                      "calls_today": self.daxko.calls_today, "daily_limit": self.daxko.daily_limit,
                      "checkins": self.checkins.describe(), "checkins_on": self.checkins.enabled,
                      "checkins_waiting": self.checkins.waiting,
                      "user_ids_missing": self.checkins.enabled and not m.summary.get("has_user_ids", False)},
            "recent": recent,
        }


# ---------------------------------------------------------------------------
# Status page (http://localhost:8080)
# ---------------------------------------------------------------------------

def make_handler(controller):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, body, content_type="application/json"):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(API_PAGE_FILE, "rb") as f:          # main page: API calls left today
                    self.send(200, f.read(), "text/html")
            elif self.path in ("/details", "/status"):
                with open(STATUS_PAGE_FILE, "rb") as f:       # full status page (taps, buttons, warnings)
                    self.send(200, f.read(), "text/html")
            elif self.path == "/api/state":
                self.send(200, json.dumps(controller.state()))
            elif self.path == "/problems":
                self.send(200, problems_page(controller.members.problems), "text/html")
            else:
                self.send(404, json.dumps({"error": "not found"}))

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                body = {}
            if self.path == "/api/open":
                self.send(200, json.dumps(controller.open_once()))
            elif self.path == "/api/check":
                entry = controller.handle_code(str(body.get("code", "")), source="Typed", open_turnstile=False)
                self.send(200, json.dumps(entry or {}))
            elif self.path == "/api/reload":
                self.send(200, json.dumps({"message": controller.reload_members()}))
            else:
                self.send(404, json.dumps({"error": "not found"}))

    return Handler


def problems_page(problems):
    import html
    rows = "".join(
        f"<tr><td>{html.escape(p['name'])}</td><td>{html.escape(p['status'])}</td>"
        f"<td>{html.escape(p['card_field'])}</td><td>{html.escape(p['problem'])}</td></tr>"
        for p in problems
    ) or "<tr><td colspan='4'>No problems found.</td></tr>"
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Records to fix</title>
<style>body{{font-family:"Segoe UI",system-ui,sans-serif;margin:32px;color:#1b2733}}
table{{border-collapse:collapse;width:100%}}td,th{{text-align:left;padding:8px 10px;border-bottom:1px solid #d9dfe3}}
th{{color:#5e6b76;font-weight:600}}a{{color:#2d5d86}}</style></head><body>
<p><a href="/details">Back to status</a></p><h1>Records to fix in Club Automation</h1>
<p>These Active or Staff members have an Access Card Number that won't match a normal tag.
Fix the ones that are mistakes (notes typed into the field). Leave any you blocked on purpose.
The same list is saved as problems.csv in the data folder.</p>
<table><tr><th>Name</th><th>Status</th><th>Access Card Number field</th><th>Problem</th></tr>{rows}</table>
</body></html>"""


# ---------------------------------------------------------------------------

def main():
    cfg = load_settings()
    controller = Controller(cfg)
    controller.start()

    port = cfg.getint("status_page", "port")
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(controller))
    except OSError:
        log(f"Port {port} is already in use. Is the program already running in another window?")
        input("Press Enter to close.")
        return

    url = f"http://localhost:{port}"
    log("Turnstile controller is running.")
    log(f"Relay: {controller.relay.describe()}")
    log(f"API calls page: {url}   Full status page: {url}/details")
    log("Leave this window open. Close it to stop the program.")
    if cfg.getboolean("status_page", "open_browser_on_start"):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
