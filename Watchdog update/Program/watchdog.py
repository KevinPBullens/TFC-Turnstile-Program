"""
TFC watchdog - checks that the Check In PC's programs are running, and alerts you when one stops.

Task Scheduler runs this every 5 minutes. Each run:
  1. Checks each program in watchdog_settings.ini: either its scheduled task is running
     (the turnstile, version 2) or its local web page answers (the guest kiosk on port 8090).
  2. A program that doesn't answer counts as down.
     If restart is turned on for it, the watchdog starts it again with its own .bat file,
     in a normal visible window (one try per outage).
  3. Alerts once when a program goes down, and once when it's running again.
     Alerts go to phones with the free ntfy app, and by email if an email account is set up.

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
import urllib.error
import urllib.request
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

PROGRAM_DIR = Path(__file__).resolve().parent
APP_DIR = PROGRAM_DIR.parent
SETTINGS_FILE = APP_DIR / "watchdog_settings.ini"
STATE_FILE = APP_DIR / "logs" / "watchdog_state.json"
LOG_DIR = APP_DIR / "logs"
DOWN_AFTER = 1            # checks in a row before a program counts as down (1 = alert at the first missed check)
VERBOSE = "--test" in sys.argv


def log(message):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
    if VERBOSE:
        print(line)
    try:
        LOG_DIR.mkdir(exist_ok=True)
        with (LOG_DIR / f"watchdog_{datetime.now():%Y-%m}.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_settings():
    cfg = configparser.ConfigParser(interpolation=None)
    if not SETTINGS_FILE.exists():
        sys.exit(f"{SETTINGS_FILE} is missing.")
    cfg.read(SETTINGS_FILE, encoding="utf-8")

    e = lambda k, d="": cfg.get("email", k, fallback=d).strip()
    email = {"server": e("smtp_server", "smtp.gmail.com"), "port": int(e("smtp_port", "587") or 587),
             "from": e("from_address"), "password": e("app_password").replace(" ", ""),
             "to": [x.strip() for x in e("send_to").replace(";", ",").split(",") if x.strip()]}
    n = lambda k, d="": cfg.get("ntfy", k, fallback=d).strip()
    push = {"server": (n("server", "https://ntfy.sh") or "https://ntfy.sh").rstrip("/"), "topic": n("topic")}
    programs = []
    for section in cfg.sections():
        if not section.startswith("program:"):
            continue
        g = lambda k, d="": cfg.get(section, k, fallback=d).strip()
        programs.append({
            "name": section.split(":", 1)[1].strip(),
            "url": g("check_url"),
            "task": g("check_task"),
            "restart": g("restart", "no").lower() in ("yes", "true", "1"),
            "start_bat": g("start_bat"),
        })
    return {"email": email, "push": push, "programs": programs,
            "pc": cfg.get("email", "pc_name", fallback="").strip() or socket.gethostname()}


def is_up(url):
    """Running = its web page answers at all (any reply, even an error page)."""
    try:
        with urllib.request.urlopen(url, timeout=10):
            return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


CREATE_NO_WINDOW = 0x08000000


def task_running(name):
    """Running = Windows says the program's scheduled task is running (the turnstile runs as a task)."""
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command",
                                 f"(Get-ScheduledTask -TaskName '{name}' -ErrorAction Stop).State"],
                                capture_output=True, text=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        return result.returncode == 0 and result.stdout.strip() == "Running"
    except Exception:
        return False


def start_task(name):
    """Start a program's scheduled task again."""
    result = subprocess.run(["schtasks", "/run", "/tn", name], capture_output=True, text=True,
                            timeout=30, creationflags=CREATE_NO_WINDOW)
    if result.returncode != 0:
        log(f"  Can't restart the task {name}: {(result.stdout + result.stderr).strip()}")
        return False
    return True


def start(bat):
    """Start a program with its own .bat file, in a normal window, from its own folder."""
    path = Path(bat)
    if not path.exists():
        log(f"  Can't restart: {bat} doesn't exist. Fix start_bat in watchdog_settings.ini.")
        return False
    subprocess.Popen(f'start "" "{path}"', cwd=str(path.parent), shell=True)
    return True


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
    msg.set_content(text + f"\n\n- TFC watchdog on {s['pc']}, {datetime.now():%b %d, %Y at %I:%M %p}")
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

    alerted = state.setdefault("alerted", {})      # programs we've already alerted about as down
    new = []                                        # alerts from this run
    for p in s["programs"]:
        name = p["name"]
        up = task_running(p["task"]) if p["task"] else is_up(p["url"]) if p["url"] else False
        misses = 0 if up else state.get(name, 0) + 1
        state[name] = misses
        if VERBOSE or not up:
            log(f"  {name}: {'running' if up else ('not answering' if misses < DOWN_AFTER else 'DOWN')}")
        if misses == DOWN_AFTER:                    # just counted as down: one restart try, one alert
            note = ""
            if p["restart"] and (p["task"] or p["start_bat"]):
                if start_task(p["task"]) if p["task"] else start(p["start_bat"]):
                    log(f"  {name}: restarted with {p['task'] or p['start_bat']}")
                    note = "\n\nThe watchdog started it again. You'll get another alert when it's running."
                else:
                    note = "\n\nThe watchdog tried to start it again but couldn't. See the watchdog log."
            else:
                note = "\n\nPlease start it again on the Check In PC."
            alerted[name] = True
            new.append([f"DOWN: {name} on the {s['pc']}",
                           f"{name} stopped answering on the {s['pc']} in the last 5 minutes.{note}"])
        elif up and alerted.pop(name, False):
            new.append([f"Running again: {name} on the {s['pc']}", f"{name} is running again."])

    if VERBOSE:
        new.append(["TFC watchdog test", "This is a test alert from the TFC watchdog. Alerts about the "
                                         "turnstile and guest kiosk will look like this."])
    # Each way of alerting keeps its own list of alerts that failed, tried again next run.
    channels = []
    if s["push"]["topic"]:
        channels.append(("unsent_push", send_push))
    if email_on(s):
        channels.append(("unsent", send_email))
    if not channels:
        log("  No alerts can be sent: fill in the topic under [ntfy] in watchdog_settings.ini.")
    for key, send in channels:
        queue = state.get(key, []) + new
        state[key] = [m for m in queue if not send(s, *m)][-20:]
    try:
        STATE_FILE.parent.mkdir(exist_ok=True)
        STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


if __name__ == "__main__":
    main()
