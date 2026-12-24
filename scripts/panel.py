"""Transparent Win32 popup. Only the drawing surface receives updates."""
import ctypes as c
from ctypes import wintypes as w
import queue
import os
import threading
import time
from contextlib import suppress
from collections import Counter

from accessibility import automation
from activity import Activity, FADE, FINISH_HOLD
from codex_window import api, user, pointer, uint, dword, ref, integer, get_foreground, desktop_window
from painting import Drawing, PAD, stop as stop_graphics
from placement import locate
from desktop_chat import Lease, chat_view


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
visible = api(user, "IsWindowVisible", integer, pointer)
get_style = api(user, "GetWindowLongW", c.c_long, pointer, integer)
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
        self.birth = self.changed = self.last_frame = 0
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
            if not self.shown:
                self.birth = now
        picture = self.picture
        s = picture.surface
        opacity = max(0, min(1, (now-self.birth)/.14, leaving))
        amount = round(255 * (1 - (1-opacity)**2))
        x = round(place.center-s.w/2)
        y = round(place.base-s.h+PAD*place.scale)
        if not fresh and self.position == (x, y) and amount == self.alpha and not picture.arrivals:
            if not picture.active or now-self.last_frame < 1/55:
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


class Locator:
    """UI Automation stays on its own COM thread, away from window messages."""

    def __init__(self, notify=None):
        self.wake = threading.Event()
        self.notify = notify
        self.halt = threading.Event()
        self.request = None
        self.answer = None
        self.thread = threading.Thread(target=self.run, name="Composer location", daemon=True)
        self.thread.start()

    def submit(self, request):
        if request != self.request:
            # Adding or finishing background work must not blank the foreground list.
            # Reuse only a still-valid explicit match on the same window and dimensions.
            previous = self.answer
            self.request = request
            if (request and previous and previous[2] and previous[0][0] == request[0]
                    and previous[2].thread in previous[0][1] and previous[2].thread in request[1]
                    and time.monotonic()-previous[1] < .85):
                self.answer = (request, *previous[1:])
            else:
                self.answer = None
            self.wake.set()

    def close(self):
        self.halt.set()
        self.wake.set()
        self.thread.join(.6)

    def run(self):
        try:
            preferred = None
            last_match = 0.0
            with automation() as client:
                while not self.halt.is_set():
                    self.wake.clear()
                    job = self.request
                    if not job:
                        self.wake.wait(1)
                        continue
                    window, ids, ambient = job
                    place, response = None, ()
                    if get_foreground() == window[0]:
                        with suppress(Exception):
                            if ids:
                                ordered = ids
                                if preferred in ids:
                                    ordered = (preferred,) + tuple(key for key in ids if key != preferred)
                                place = locate(client, window, ordered)
                            if not place and (ambient or ids):
                                place, response = chat_view(client, window, ids, ambient)
                    now = time.monotonic()
                    if job == self.request:
                        if get_foreground() != window[0]:
                            place, response = None, ()
                        self.answer = (job, now, place, response)
                        if place:
                            preferred = place.thread
                            last_match = now
                        if self.notify is not None:
                            self.notify.set()
                    # Recheck a changing layout promptly without painting an unverified location.
                    delay = .16 if place else (.06 if now-last_match < 1.6 else .48)
                    self.wake.wait(delay)
        except OSError:
            self.answer = None


class Controller:
    """One on-demand renderer per local server. No background service or network listener."""

    def __init__(self):
        self.incoming = queue.Queue(maxsize=128)
        self.wake = threading.Event()
        self.halt = threading.Event()
        self.ready = threading.Event()
        self.worker = None
        self.error = None
        self.published = 0
        self.frame_count = 0
        self.current = None
        self.bound = None
        self.desktop = Lease()
        self.priority = Lease()
        self.standby = os.environ.get("LIVE_TASK_DESKTOP") == "1"

    def enable_desktop(self):
        if self.desktop.claim("ChatGPT"):
            self.start()
            return True
        return False

    def start(self):
        if self.worker is None or not self.worker.is_alive():
            self.error = None
            self.ready.clear()
            self.worker = threading.Thread(target=self.run, name="Task progress", daemon=True)
            self.worker.start()
            if not self.ready.wait(2) or self.error:
                raise RuntimeError("The local desktop panel could not start")

    def publish(self, value):
        self.start()
        self.incoming.put_nowait(value)
        self.published += 1
        self.wake.set()

    def close(self):
        self.halt.set()
        self.wake.set()
        if self.worker:
            self.worker.join(2)

    def run(self):
        popup = locator = None
        try:
            popup = Popup()
            locator = Locator(self.wake)
            self.ready.set()
            self.loop(popup, locator)
        except Exception as error:
            self.error = type(error).__name__ + " " + str(getattr(error, "winerror", ""))
            self.ready.set()
        finally:
            if popup:
                popup.close()
            if locator:
                locator.close()
            self.bound = self.current = None
            self.desktop.close()
            self.priority.close()
            stop_graphics()

    def loop(self, popup, locator):
        tasks = {}
        retry = 0
        while not self.halt.is_set():
            self.wake.clear()
            popup.pump()
            now = time.monotonic()
            while True:
                try:
                    value = self.incoming.get_nowait()
                except queue.Empty:
                    break
                if not value.rows:
                    tasks.pop(value.thread, None)
                else:
                    if len(tasks) >= 20 and value.thread not in tasks:
                        tasks.pop(min(tasks, key=lambda k: tasks[k].signal))
                    current = tasks.get(value.thread)
                    if current and not current.end and current.update.turn == value.turn:
                        current.update = value
                        current.signal = value.when
                    else:
                        tasks[value.thread] = Activity(value)
            for key, task in tuple(tasks.items()):
                task.observe(now)
                if task.expired(now):
                    tasks.pop(key)
            if self.standby and not self.desktop.handle and now >= retry:
                self.desktop.claim("ChatGPT")
                retry = now + 2
            ambient = bool(self.desktop.handle)
            window = desktop_window(get_foreground()) if tasks or ambient else None
            job = (window, tuple(sorted(tasks)), ambient) if window else None
            locator.submit(job)
            match = locator.answer
            place = match[2] if job and match and match[0] == job and now-match[1] < .85 else None
            task = tasks.get(place.thread) if place else None
            rows = task.display(now, place.waiting) if task else match[3] if place else ()
            priority_key = "Active." + str(window[0]) if window else ""
            if rows and task:
                if not self.priority.claim(priority_key):
                    rows = ()
            else:
                self.priority.close()
                if rows and Lease.busy(priority_key):
                    rows = ()
            if rows and get_foreground() == window[0]:
                fading = (task.update.when+FINISH_HOLD-now)/FADE if task and task.update.done else 1
                popup.draw(place, rows, now, fading)
                if get_foreground() != window[0]:
                    popup.hide()
                    self.priority.close()
                    self.bound = self.current = None
                    continue
                self.bound = place
                self.current = tuple(tag for _, tag in rows)
                self.frame_count = popup.frames
                interval = 1/45 if popup.picture.active or popup.picture.arrivals or fading < 1 or popup.alpha < 255 else .032
            else:
                popup.hide()
                self.priority.close()
                self.bound = self.current = None
                interval = .10 if tasks else .25
            self.wake.wait(interval)
