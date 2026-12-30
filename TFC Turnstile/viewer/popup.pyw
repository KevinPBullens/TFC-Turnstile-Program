"""
Turnstile payment popup. When a member's tag is denied because of their payment method, this shows
a small red box in the bottom right corner of the screen, on top of every window, and plays a sound.

It runs hidden in the signed-in account. The live feed window (viewer.py) starts it, and it keeps
running after that window is closed, until the account signs out. It only reads feed.txt, so it
can't open the gate or change anything.

To see an example box:  py -3 "C:\\TFC Turnstile\\viewer\\popup.pyw" --test
"""
import collections
import datetime
import os
import re
import sys
import tkinter as tk

SHOW_SECONDS = 20           # how long each box stays
MAX_BOXES = 5               # if more members are denied at once, the oldest box goes away
CHECK_MS = 300              # how often to look for new lines
MAX_AGE_SECONDS = 60        # older lines are skipped, so a restart never brings back old denials

FEED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "feed.txt")
SOUND = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Media", "chimes.wav")
RED, WHITE = "#b42318", "#ffffff"
WIDTH, MARGIN, GAP = 380, 20, 10

# The line turnstile.py writes:  [19:30:05] DENIED   Jane Smith  Payment method not allowed (blank)
PAYMENT_DENIED = re.compile(r"\[(\d\d):(\d\d):(\d\d)\] DENIED\s+(\S.*?)\s+(Payment method not allowed \(.*\))\s*")


def read_denial(line, now):
    """Returns (name, reason, time) for a fresh payment denial, or None for any other line."""
    m = PAYMENT_DENIED.fullmatch(line)
    if not m:
        return None
    hour, minute, second = int(m[1]), int(m[2]), int(m[3])
    age = (now.hour * 3600 + now.minute * 60 + now.second - hour * 3600 - minute * 60 - second) % 86400
    if MAX_AGE_SECONDS < age < 86400 - 5:       # the 5 seconds allow for a small clock change
        return None
    return m[4], m[5], f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


class FeedReader:
    """Gives the complete lines added to feed.txt since the last look."""

    def __init__(self, path):
        self.path = path
        try:
            self.position = os.path.getsize(path)       # skip what is already there
        except OSError:
            self.position = 0

    def new_lines(self):
        try:
            size = os.path.getsize(self.path)
            if size < self.position:                    # the turnstile restarted or trimmed the feed
                self.position = 0
            if size == self.position:
                return []
            with open(self.path, "rb") as f:
                f.seek(self.position)
                data = f.read()
        except OSError:
            return []
        end = data.rfind(b"\n") + 1                     # leave a half-written line for the next look
        self.position += end
        return data[:end].decode("utf-8", errors="replace").splitlines()


def play_sound():
    try:
        import winsound
        if os.path.exists(SOUND):
            winsound.PlaySound(SOUND, winsound.SND_FILENAME | winsound.SND_ASYNC)
        else:
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
    except Exception:
        pass                                            # no sound: the box still shows


def work_area(root):
    """Right and bottom edge of the main screen, without the taskbar."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):    # SPI_GETWORKAREA
            return rect.right, rect.bottom
    return root.winfo_screenwidth(), root.winfo_screenheight() - 48


def never_take_focus(window):
    """Windows only: clicking the box must not take the cursor away from the CA page."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    get_style, set_style = user32.GetWindowLongW, user32.SetWindowLongW
    get_style.argtypes, get_style.restype = [wintypes.HWND, ctypes.c_int], ctypes.c_long
    set_style.argtypes, set_style.restype = [wintypes.HWND, ctypes.c_int, ctypes.c_long], ctypes.c_long
    handle = int(window.wm_frame(), 16)
    # GWL_EXSTYLE = -20. NOACTIVATE = 0x08000000, TOOLWINDOW (not in the taskbar) = 0x80.
    set_style(handle, -20, get_style(handle, -20) | 0x08000000 | 0x80)


class Popups:
    def __init__(self, root):
        self.root = root
        self.boxes = []                                 # oldest first: [(name, window)]

    def show(self, name, reason, clock):
        for old_name, window in list(self.boxes):       # same member again: replace their box
            if old_name == name:
                self.close(window)
        while len(self.boxes) >= MAX_BOXES:
            self.close(self.boxes[0][1])

        window = tk.Toplevel(self.root, bg=RED)
        window.withdraw()
        window.overrideredirect(True)                   # no title bar
        window.attributes("-topmost", True)
        text = tk.Frame(window, bg=RED)
        text.pack(fill="both", expand=True, padx=18, pady=14)
        for words, font in ((f"{name} was denied", ("Segoe UI", 15, "bold")),
                            (reason, ("Segoe UI", 12)), (clock, ("Segoe UI", 10))):
            tk.Label(text, text=words, font=font, bg=RED, fg=WHITE, justify="left", anchor="w",
                     wraplength=WIDTH - 66).pack(fill="x", pady=(0, 4))
        cross = tk.Label(window, text="\u00d7", font=("Segoe UI", 16), bg=RED, fg=WHITE, cursor="hand2", padx=8)
        cross.place(relx=1.0, x=-4, y=2, anchor="ne")
        cross.bind("<Button-1>", lambda event: self.close(window))

        self.boxes.append((name, window))
        self.arrange()
        window.deiconify()                              # a box with no title bar opens without taking focus
        window.after(SHOW_SECONDS * 1000, lambda: self.close(window))
        window.update_idletasks()                       # Windows needs the box on screen before the next step
        try:
            never_take_focus(window)
        except Exception:
            pass                                        # the box still works
        play_sound()

    def close(self, window):
        if any(w is window for _, w in self.boxes):
            self.boxes = [(n, w) for n, w in self.boxes if w is not window]
            window.destroy()
            self.arrange()

    def arrange(self):
        """Newest box at the bottom, older ones above it."""
        right, bottom = work_area(self.root)
        y = bottom - MARGIN
        for _, window in reversed(self.boxes):
            window.update_idletasks()
            height = window.winfo_reqheight()
            y -= height
            window.geometry(f"{WIDTH}x{height}+{right - WIDTH - MARGIN}+{y}")
            y -= GAP


def already_running():
    """Only one popup program per signed-in account, so each denial shows once."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    already_running.handle = kernel32.CreateMutexW(None, False, "Local\\TFC_Turnstile_Popup")
    return ctypes.get_last_error() == 183               # ERROR_ALREADY_EXISTS


def main():
    testing = "--test" in sys.argv
    if not testing and already_running():
        return
    root = tk.Tk()
    root.withdraw()                                     # the main window is never shown
    popups = Popups(root)
    if testing:
        now = datetime.datetime.now()
        popups.show("Test Member", "Payment method not allowed (test)", f"{now.hour % 12 or 12}:{now:%M %p}")
        root.after(SHOW_SECONDS * 1000 + 500, root.destroy)
        root.mainloop()
        return
    feed = FeedReader(FEED)
    shown = collections.deque(maxlen=50)                # after a trim, the feed repeats its last lines

    def check():
        try:
            for line in feed.new_lines():
                denial = read_denial(line, datetime.datetime.now())
                if denial and line not in shown:
                    shown.append(line)
                    popups.show(*denial)
        finally:
            root.after(CHECK_MS, check)                 # keep going, even after an error

    check()
    root.mainloop()


if __name__ == "__main__":
    main()
