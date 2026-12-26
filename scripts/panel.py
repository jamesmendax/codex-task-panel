"""Transparent Win32 popup. Only the drawing surface receives updates."""
import ctypes as c
from ctypes import wintypes as w
import threading
import time
import sqlite3
from collections import Counter

from accessibility import automation
from activity import FADE, FINISH_HOLD, window_routes
from codex_window import api, user, pointer, uint, dword, ref, integer, get_foreground, desktop_window, kernel, handle, boolean, close_handle
from placement import locate


# Separate the slow accessibility scan from the cheap route and focus checks.
ROUTE_INTERVAL = .10
POLL_INTERVAL = .30
MAX_LOCATION_AGE = 2.0
RETRY_INTERVAL = .10

class Blend(c.Structure):
    _fields_ = [(name, c.c_ubyte) for name in ("op", "flags", "alpha", "format")]


create_window = api(user, "CreateWindowExW", pointer, dword, w.LPCWSTR, w.LPCWSTR, dword,
                    integer, integer, integer, integer, pointer, pointer, pointer, pointer)
move = api(user, "SetWindowPos", integer, pointer, pointer, integer, integer, integer, integer, uint)
update = api(user, "UpdateLayeredWindow", integer, pointer, pointer, pointer, pointer, pointer,
             pointer, dword, pointer, dword)
show = api(user, "ShowWindow", integer, pointer, integer)
destroy_window = api(user, "DestroyWindow", integer, pointer)
peek = api(user, "PeekMessageW", integer, pointer, pointer, uint, uint, uint)
dispatch = api(user, "DispatchMessageW", w.LPARAM, pointer)
# WS_EX_LAYERED, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE and WS_EX_TRANSPARENT.
STYLE = 0x00080000 | 0x80 | 0x08000000 | 0x20


def newly_completed(former, rows):
    """Keep prior checks stable when tasks move, disappear or are inserted."""
    checked = Counter(text for text, state in former if state == "completed")
    unchecked = Counter(text for text, state in former if state != "completed")
    fresh = []
    for i, (text, state) in enumerate(rows):
        if state != "completed":
            continue
        if checked[text]:
            checked[text] -= 1
        elif unchecked[text]:
            unchecked[text] -= 1
            fresh.append(i)
    return fresh


class Popup:
    def __init__(self):
        self.hwnd = create_window(STYLE, "Static", "", 0x80000000, 0, 0, 1, 1, None, None, None, None)
        if not self.hwnd:
            raise c.WinError(c.get_last_error())
        self.shown = False
        self.picture = self.key = self.position = None
        self.message = w.MSG()
        self.changed = self.last_frame = 0
        self.alpha = 0
        self.frames = 0

    def pump(self):
        while peek(ref(self.message), None, 0, 0, 1):
            dispatch(ref(self.message))

    def hide(self):
        if self.shown:
            show(self.hwnd, 0)
        self.shown = False
        self.position = None
        if self.picture:
            self.picture.close()
            self.picture = self.key = None

    def close(self):
        self.hide()
        if self.hwnd:
            destroy_window(self.hwnd)
            self.hwnd = None

    def draw(self, place, rows, now, leaving=1.0):
        from painting import Drawing, PAD
        key = place.thread, place.width, place.maximum, place.scale, place.form, rows
        fresh = key != self.key
        if fresh:
            former = self.key[-1] if self.key and self.key[0] == place.thread else ()
            arrived = newly_completed(former, rows)
            new_image = Drawing(rows, place.width, place.maximum, place.scale, arrived, place.form)
            if self.picture:
                self.picture.close()
            self.picture = new_image
            self.key = key
            self.changed = now
        picture = self.picture
        s = picture.surface
        opacity = max(0, min(1, leaving))
        amount = round(255 * (1 - (1-opacity)**2))
        x = round(place.center-s.w/2)
        y = round(place.base-s.h+PAD*place.scale)
        if not fresh and self.position == (x, y) and amount == self.alpha and not picture.arrivals:
            if not picture.active or now-self.last_frame < 1/30:
                return
        picture.frame(now, now-self.changed)
        origin, extent, local = w.POINT(x,y), w.SIZE(s.w, s.h), w.POINT(0,0)
        blend = Blend(0, 0, amount, 1)
        if not update(self.hwnd, None, ref(origin), ref(extent), s.dc, ref(local), 0, ref(blend), 2):
            raise c.WinError(c.get_last_error())
        if not self.shown:
            # A normal, non-activating popup can sit behind the foreground Electron window.
            # Only our own verified dock uses this layer. It never accepts clicks or focus.
            if not move(self.hwnd, pointer(-1), 0, 0, 0, 0, 0x0010 | 0x0040 | 0x0200 | 3):
                raise c.WinError(c.get_last_error())
            self.shown = True
        self.alpha, self.position, self.last_frame = amount, (x, y), now
        self.frames += 1


create_mutex = api(kernel, "CreateMutexW", handle, pointer, boolean, w.LPCWSTR)
PREFIX = "Local\\LiveTaskProgress.Desktop.1."


class Lease:
    """Kernel objects expire automatically when their only owner disconnects."""

    def __init__(self):
        self.handle = None
        self.key = None

    def close(self):
        if self.handle:
            close_handle(self.handle)
        self.handle = self.key = None

    def claim(self, key):
        if self.handle and self.key == key:
            return True
        self.close()
        c.set_last_error(0)
        item = create_mutex(None, False, PREFIX + key)
        if not item:
            return False
        if c.get_last_error() == 183:
            close_handle(item)
            return False
        self.handle, self.key = item, key
        return True


class Locator:
    """Keep slow UI Automation calls off the display and input threads."""

    def __init__(self, changed):
        self.changed = changed
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.request = self.answer = None
        self.worker = threading.Thread(target=self.run, name="Panel location", daemon=True)
        self.worker.start()

    def submit(self, job):
        if job != self.request:
            self.answer = None
            self.request = job
            self.wake.set()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.worker.join(.4)

    def sample(self, client, job):
        """Keep a previous result during a retry, without renewing its expiry."""
        window, thread = job
        started = time.monotonic()
        place = None
        if get_foreground() == window[0]:
            try:
                place = locate(client, window, (thread,))
                if (desktop_window(get_foreground()) != window or
                        (place and thread not in window_routes())):
                    place = None
            except (OSError, RuntimeError, ValueError, sqlite3.Error, c.ArgumentError):
                return "retry"
        if job is not self.request:
            return "changed"
        now = time.monotonic()
        if now - started >= MAX_LOCATION_AGE:
            place = None
        previous = self.answer
        self.answer = (job, now, place)
        if not previous or previous[2] != place:
            self.changed.set()
        return "visible" if place else "hidden"

    def run(self):
        failures = 0
        try:
            with automation() as client:
                while not self.stop.is_set():
                    self.wake.clear()
                    job = self.request
                    if not job:
                        self.wake.wait(1)
                        continue
                    outcome = self.sample(client, job)
                    if outcome == "changed":
                        continue
                    if outcome == "visible":
                        failures = 0
                        delay = POLL_INTERVAL
                    else:
                        failures = min(6, failures + 1)
                        delay = RETRY_INTERVAL if outcome == "retry" and failures < 3 else min(1.2, .15 + failures * .20)
                    self.wake.wait(delay)
        except Exception:
            # A dead worker must not pin stale geometry.
            self.answer = None
            self.changed.set()


class Display:
    def __init__(self, changed):
        self.changed = changed
        self.locator = None
        self.popup = None
        self.lease = Lease()
        self.retry = 0
        self.last_place = None
        self.next_route_check = 0

    def hide(self):
        if self.popup:
            self.popup.hide()
        self.lease.close()
        self.last_place = None
        self.next_route_check = 0

    def close(self):
        self.hide()
        if self.popup:
            self.popup.close()
            from painting import stop
            stop()
        if self.locator:
            self.locator.close()

    def tick(self, task, now):
        if self.popup:
            self.popup.pump()
        window = desktop_window(get_foreground())
        if not window:
            if self.locator:
                self.locator.submit(None)
            self.hide()
            return .48
        if not self.locator or not self.locator.worker.is_alive():
            self.hide()
            if now < self.retry:
                return .50
            self.locator = Locator(self.changed)
            self.retry = now + 4
        job = (window, task.update.thread)
        self.locator.submit(job)
        match = self.locator.answer
        # Do not time out between two otherwise healthy, slow accessibility scans.
        # A confirmed negative match is still binding immediately.
        place = match[2] if match and match[0] == job and now - match[1] < MAX_LOCATION_AGE else None
        if not place or place.thread != task.update.thread:
            self.hide()
            return .26
        if now >= self.next_route_check:
            try:
                same_chat = task.update.thread in window_routes()
            except (OSError, ValueError, sqlite3.Error):
                same_chat = False
            if not same_chat:
                self.locator.submit(None)
                self.hide()
                return ROUTE_INTERVAL
            self.next_route_check = now + ROUTE_INTERVAL
        rows = task.display(now, place.waiting)
        if not rows or get_foreground() != window[0]:
            self.hide()
            return .10
        if not self.lease.claim("Active." + str(window[0])):
            self.hide()
            return .18
        if not self.popup:
            self.popup = Popup()
        ending = (task.update.when + FINISH_HOLD - now) / FADE if task.update.done else 1
        self.popup.draw(place, rows, now, ending)
        if get_foreground() != window[0]:
            self.hide()
            return .20
        self.last_place = place
        image = self.popup.picture
        if image.arrivals or self.popup.alpha < 255 or ending < 1:
            return 1 / 30
        return 1 / 22 if image.active else .075
