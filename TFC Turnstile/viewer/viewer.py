"""
Turnstile live feed. Shows the turnstile's messages as they happen: every tap, the reason for
each denial, check-ins and any problems. It only reads feed.txt, so it can't change anything.
Closing this window does NOT stop the turnstile.
"""
import os
import sys
import time

FEED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "feed.txt")
SHOW_AT_START = 40          # lines from earlier shown when the window opens

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def follow():
    print("Turnstile - live feed. Closing this window does not stop the turnstile.")
    print("=" * 78, flush=True)
    waited = 0
    while not os.path.exists(FEED):
        if waited == 10:
            print("Waiting for the turnstile to start...", flush=True)
        time.sleep(1)
        waited += 1
    position = 0
    first = True
    while True:
        try:
            size = os.path.getsize(FEED)
            if size < position:                 # the turnstile restarted or trimmed the feed
                position = 0
                if not first:
                    print("-" * 78, flush=True)
            if size > position:
                with open(FEED, encoding="utf-8", errors="replace") as f:
                    f.seek(position)
                    text = f.read()
                    position = f.tell()
                lines = text.splitlines()
                if first:
                    lines = lines[-SHOW_AT_START:]
                for line in lines:
                    print(line)
                sys.stdout.flush()
            first = False
        except OSError:
            pass
        time.sleep(0.3)


if __name__ == "__main__":
    try:
        follow()
    except KeyboardInterrupt:
        pass
