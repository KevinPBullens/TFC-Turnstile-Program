"""
Turnstile watchdog - alerts you when the turnstile stops. It watches only the turnstile.

The "TFC Turnstile Watchdog" scheduled task runs this as SYSTEM every 5 minutes. Each run:
  1. Asks Windows if the "TFC Turnstile" task is running.
  2. If it isn't, waits a moment and asks again, so a normal restart doesn't cause an alert.
  3. Alerts once when the turnstile stops, and once when it is running again.
     Alerts go to phones with the free ntfy app, and by email if an email account is set up.

It never starts, stops or changes the turnstile.

    python watchdog.py          One check, as Task Scheduler runs it.
    python watchdog.py --test   One check, showing every step, and sends a test alert.
"""
import configparser
import json
import smtplib
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

WATCHDOG_DIR = Path(__file__).resolve().parent         # C:\TFC Turnstile\watchdog
APP_DIR = WATCHDOG_DIR.parent                           # C:\TFC Turnstile
SETTINGS_FILE = WATCHDOG_DIR / "watchdog_settings.ini"
STATE_FILE = APP_DIR / "data" / "watchdog_state.json"
LOG_DIR = APP_DIR / "logs" / "watchdog"                 # the turnstile deletes old logs here too
TASK = "TFC Turnstile"
RECHECK_SECONDS = 20                                    # Restart Turnstile takes about 5 seconds
CREATE_NO_WINDOW = 0x08000000
VERBOSE = "--test" in sys.argv


def log(message):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
    if VERBOSE:
        print(line)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / f"watchdog-{datetime.now():%Y-%m-%d}.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_settings():
    cfg = configparser.ConfigParser(interpolation=None)
    if not SETTINGS_FILE.exists():
        sys.exit(f"{SETTINGS_FILE} is missing.")
    cfg.read(SETTINGS_FILE, encoding="utf-8-sig")

    e = lambda k, d="": cfg.get("email", k, fallback=d).strip()
    email = {"server": e("smtp_server", "smtp.gmail.com"), "port": int(e("smtp_port", "587") or 587),
             "from": e("from_address"), "password": e("app_password").replace(" ", ""),
             "to": [x.strip() for x in e("send_to").replace(";", ",").split(",") if x.strip()]}
    n = lambda k, d="": cfg.get("ntfy", k, fallback=d).strip()
    push = {"server": (n("server", "https://ntfy.sh") or "https://ntfy.sh").rstrip("/"), "topic": n("topic")}
    return {"email": email, "push": push,
            "pc": cfg.get("email", "pc_name", fallback="").strip() or socket.gethostname()}


def turnstile_running():
    """Running = Windows says the "TFC Turnstile" task is running."""
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command",
                                 f"(Get-ScheduledTask -TaskName '{TASK}' -ErrorAction Stop).State"],
                                capture_output=True, text=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        return result.returncode == 0 and result.stdout.strip() == "Running"
    except Exception as e:
        log(f"  Could not ask Windows about the task: {e}")
        return False


def send_push(s, subject, text):
    """Send a phone alert through ntfy. Phones subscribed to the topic in the ntfy app get it."""
    p = s["push"]
    req = urllib.request.Request(f"{p['server']}/{p['topic']}", method="POST",
                                 data=f"{text}\n\n{s['pc']}, {datetime.now():%b %d at %I:%M %p}".encode("utf-8"),
                                 headers={"Title": subject.encode("utf-8").decode("latin-1", "replace"),
                                          "Priority": "high" if subject.startswith("DOWN") else "default",
                                          "Tags": "rotating_light" if subject.startswith("DOWN") else "white_check_mark"})
    try:
        with urllib.request.urlopen(req, timeout=30):
            pass
        log(f"  Phone alert sent: {subject}")
        return True
    except Exception as e:
        log(f"  Phone alert: couldn't send ({e})")
        return False


def email_on(s):
    m = s["email"]
    return bool(m["from"] and m["password"] and m["to"])


def send_email(s, subject, text):
    m = s["email"]
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, m["from"], ", ".join(m["to"])
    msg.set_content(text + f"\n\n- Turnstile watchdog on {s['pc']}, {datetime.now():%b %d, %Y at %I:%M %p}")
    try:
        with smtplib.SMTP(m["server"], m["port"], timeout=30) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(m["from"], m["password"])
            smtp.send_message(msg)
        log(f"  Email sent: {subject}")
        return True
    except smtplib.SMTPAuthenticationError:
        log("  Email: the email account refused the login. Check from_address and app_password.")
    except Exception as e:
        log(f"  Email: couldn't send ({e})")
    return False


def main():
    s = load_settings()
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}

    up = turnstile_running()
    if not up:
        log(f"  Turnstile: not running. Checking again in {RECHECK_SECONDS} seconds.")
        time.sleep(RECHECK_SECONDS)
        up = turnstile_running()
    was_down = state.get("down", False)             # True once we have alerted about this outage
    if VERBOSE or up == was_down:
        log(f"  Turnstile: {'running' if up else 'DOWN'}")

    new = []                                        # alerts from this run
    if not up and not was_down:
        new.append([f"DOWN: Turnstile on the {s['pc']}",
                    f"The turnstile program is not running on the {s['pc']}. Tags will not open the gate.\n\n"
                    "Double-click Start Turnstile on the Check In PC."])
    elif up and was_down:
        new.append([f"Running again: Turnstile on the {s['pc']}", "The turnstile is running again."])
    if VERBOSE:
        new.append(["Turnstile watchdog test", "This is a test alert from the turnstile watchdog. Real alerts "
                                               "will look like this."])

    # Each way of alerting keeps its own list of alerts that failed, tried again next run.
    channels = []
    if s["push"]["topic"]:
        channels.append(("unsent_push", send_push))
    if email_on(s):
        channels.append(("unsent", send_email))
    if channels:
        state["down"] = not up
    else:                                           # not marked as alerted, so the alert goes out once a topic is set
        log("  No alerts can be sent: fill in the topic under [ntfy] in watchdog_settings.ini.")
    for key, send in channels:
        queue = state.get(key, []) + new
        state[key] = [m for m in queue if not send(s, *m)][-20:]
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


if __name__ == "__main__":
    main()
