"""
Turnstile live feed. Shows the turnstile's messages as they happen: every tap, the reason for
each denial, check-ins and any problems. The window title says whether the turnstile is
RUNNING or STOPPED. It only reads, so it can't change anything.
It also starts the payment popup (popup.pyw), which keeps running after this window is closed.
Closing this window does NOT stop the turnstile.
"""
import datetime
import importlib.util
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FEED = os.path.join(HERE, "feed.txt")
POPUP = os.path.join(HERE, "popup.pyw")
SHOW_AT_START = 40          # lines from earlier shown when the window opens
CHECK_SECONDS = 2           # how often to check that the turnstile is running
STOPPED_AFTER = 10          # it must be gone this long before the window says STOPPED (a restart takes a few seconds)

RED, GREEN, PLAIN = "\x1b[91m", "\x1b[92m", "\x1b[0m"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def turnstile_running():
    """True, False, or None if Windows can't say. While the turnstile runs, it holds a Windows
    "mutex" named TFC_Turnstile. The Check In account may not open it, but Windows still tells
    us whether it exists: "access denied" means it does, "not found" means it doesn't."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = wintypes.HANDLE
    kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenMutexW(0x00100000, False, "Global\\TFC_Turnstile")     # SYNCHRONIZE
    if handle:
        kernel32.CloseHandle(handle)
        return True
    error = ctypes.get_last_error()
    if error == 5:              # ERROR_ACCESS_DENIED
        return True
    if error == 2:              # ERROR_FILE_NOT_FOUND
        return False
    return None


def set_title(text):
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetConsoleTitleW(text)


class Status:
    """Keeps the window title right, and prints one line when the turnstile stops or comes back."""

    def __init__(self):
        self.shown = None           # "RUNNING" or "STOPPED"
        self.next_check = 0
        self.gone_since = None

    def update(self):
        now = time.monotonic()
        if now < self.next_check:
            return
        self.next_check = now + CHECK_SECONDS
        running = turnstile_running()
        if running is None:
            return
        if running:
            self.gone_since = None
            self.show("RUNNING")
        else:
            if self.gone_since is None:
                self.gone_since = now
            if now - self.gone_since >= STOPPED_AFTER:
                self.show("STOPPED")

    def show(self, state):
        if state == self.shown:
            return
        before, self.shown = self.shown, state
        set_title(f"Turnstile: {state}   (closing this window does not stop the turnstile)")
        clock = f"[{datetime.datetime.now():%H:%M:%S}]"
        if state == "STOPPED":
            print(f"{RED}{clock} THE TURNSTILE IS STOPPED. Tags will not open the gate. "
                  f"Double-click Start Turnstile.{PLAIN}", flush=True)
        elif before == "STOPPED":
            print(f"{GREEN}{clock} The turnstile is running again.{PLAIN}", flush=True)


def start_popup():
    """Start the hidden payment popup. If it is already running, the second copy closes itself."""
    if os.name != "nt":
        return
    if importlib.util.find_spec("tkinter") is None:
        print("Payment popups are OFF: this Python was installed without tkinter (\"tcl/tk\"). Ask IT.")
        return
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")      # Python without a window
    try:
        subprocess.Popen([pythonw, POPUP], cwd=HERE, creationflags=subprocess.DETACHED_PROCESS)
    except OSError as e:
        print(f"Payment popups are OFF: could not start popup.pyw ({e}). Ask IT.")


def follow():
    if os.name == "nt":
        os.system("")               # turns on colors in the Windows command window
    print("Turnstile - live feed. Closing this window does not stop the turnstile.")
    print("The title of this window says if the turnstile is RUNNING or STOPPED.")
    start_popup()
    print("=" * 78, flush=True)
    status = Status()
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
            pass                                # no feed yet: the turnstile has not started
        status.update()
        time.sleep(0.3)


if __name__ == "__main__":
    try:
        follow()
    except KeyboardInterrupt:
        pass
