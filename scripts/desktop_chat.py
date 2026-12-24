"""Read the foreground ChatGPT window's own generation state without accessing text fields."""
import ctypes as c
from ctypes import wintypes as w
from dataclasses import replace

from accessibility import find_controls, interior
from activity import navigation, title_for
from codex_window import api, kernel, handle, pointer, boolean, close_handle, get_foreground
from placement import geometry, available, markers, summary_dock

create_mutex = api(kernel, "CreateMutexW", handle, pointer, boolean, w.LPCWSTR)
open_mutex = api(kernel, "OpenMutexW", handle, w.DWORD, boolean, w.LPCWSTR)
PREFIX = "Local\\LiveTaskProgress.Desktop.1."
CHAT = "desktop-chat"
RUNNING = (("ChatGPT is responding", "running"),)
APPROVAL = (("Waiting for your approval", "waiting"),)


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

    @staticmethod
    def busy(key):
        item = open_mutex(0x00100000, False, PREFIX + key)
        if not item:
            return c.get_last_error() != 2
        close_handle(item)
        return True


def explicit_chat(chats, active):
    # An ambiguous match must never expose a task from a different conversation.
    if len(chats) == 1:
        key = next(iter(chats))
        if key in active:
            return key
    return None


def belongs_to_local(client, hwnd, local):
    if not local:
        return False
    titles = set(filter(None, (title_for(thread) for thread in local)))
    if not titles:
        return True
    controls = find_controls(client, hwnd, [(30005, name) for name in sorted(titles)])
    return any(k == 50030 and key == "RootWebArea" for k, _, key in controls)


def progress_counter(bounds, items, statuses, active):
    """Accept a counter only if all the visible rows in a single summary list have an explicit state."""
    left, top, right, bottom = bounds
    for kind, (l, t, r, b), _, css, role in items:
        if kind != 50008 or l < left or r > right or t < top or b > bottom:
            continue
        if role != "list" or b-t < 16:
            continue
        rows = sorted({box for k, box, *_ in items if k == 50007
                       and l <= box[0] < box[2] <= r and t <= box[1] < box[3] <= b}, key=lambda p:p[1])
        if not 2 <= len(rows) <= 16:
            continue
        running = []
        for number, (x, y, edge, end) in enumerate(rows):
            marked = [p for p in statuses if x <= (p[0]+p[2])/2 <= edge and y <= (p[1]+p[3])/2 < end]
            if len(marked) != 1:
                break
            if marked[0] in active:
                running.append(number+1)
        else:
            if len(running) == 1:
                return ((f"Step {running[0]} / {len(rows)}", "running"),)
    return ()


def native_steps(client, window, anchor, controls):
    """Match fixed status words only. The original labels remain in the desktop app."""
    for _, bounds, _, _, role in controls:
        if role != "complementary" or bounds[0] <= anchor.editor[2]:
            continue
        hwnd = window[0]
        active_words = ("In progress", "\u8fdb\u884c\u4e2d", "\u6b63\u5728\u8fdb\u884c")
        active = {box for _, box, _ in find_controls(client, hwnd, [(30005, v) for v in active_words])
                  if bounds[0] <= box[0] < bounds[2] and bounds[1] <= box[1] < bounds[3]}
        if not active:
            continue
        rest = ("Done", "Pending", "\u5df2\u5b8c\u6210", "\u5f85\u5904\u7406", "\u672a\u5f00\u59cb")
        statuses = active | {box for _, box, _ in find_controls(client, hwnd, [(30005, v) for v in rest])}
        items = interior(client, hwnd, role, bounds)
        if any("group/summary-panel-item" in css for _, _, _, css, _ in items):
            return progress_counter(bounds, items, statuses, active)
    return ()


def chat_view(client, window, active, ambient):
    """Only a verified ChatGPT route and composer may activate this view."""
    hwnd = window[0]
    if get_foreground() != hwnd:
        return None, ()
    local, chats = navigation()
    if not chats:
        return None, ()
    thread = explicit_chat(chats, active)
    if (not ambient and not thread) or belongs_to_local(client, hwnd, local):
        return None, ()
    controls = find_controls(client, hwnd, [(30003, 50030)]+markers(), details=True)
    anchor = geometry(window, thread or CHAT, controls)
    if thread:
        spot = summary_dock(client, window, thread, controls)
        if spot and navigation() == (local, chats) and get_foreground() == hwnd:
            return spot, ()
    if not anchor or (not thread and not (anchor.stop or anchor.timer)):
        return None, ()
    spot = summary_dock(client, window, thread or CHAT, controls)
    if not spot:
        spot = available(client, window, anchor, [item for item in controls if item[-1] != "complementary"])
    if not spot or get_foreground() != hwnd:
        return None, ()
    after = navigation()
    if after != (local, chats):
        return None, ()
    if thread:
        return spot, ()
    # The host reports an active response through its Stop control or its timer.
    # Once it disappears, dismiss. It also disappears on cancellation or failure.
    approval = find_controls(client, hwnd, [(30005, t) for t in ("Allow once", "Waiting for approval", "Request approval")])
    if any(k == 50000 and anchor.editor[0] <= b[0] <= anchor.editor[2]
           and anchor.editor[1]-220*anchor.scale < b[1] < anchor.editor[3] for k,b,_ in approval):
        return replace(spot, waiting=True), APPROVAL
    progress = native_steps(client, window, anchor, controls)
    if get_foreground() != hwnd or navigation() != (local, chats):
        return None, ()
    return spot, progress or RUNNING
