"""Single-instance transparent click-through Win32 overlay for Antigravity Task Panel."""
from __future__ import annotations

import argparse
from collections import Counter, OrderedDict
from contextlib import suppress
import ctypes as c
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from accessibility import automation
from agy_window import (
    api,
    boolean,
    close_handle,
    desktop_window,
    dword,
    get_foreground,
    has_antigravity_window,
    integer,
    is_light_theme,
    kernel,
    pointer,
    ref,
    uint,
    user,
    window_title,
)
from config_paths import DATA_DIR, FADE, FINISH_HOLD, IDLE_EXIT_GRACE, OVERLAY_MUTEX, WAKE_EVENT
from painting import Drawing, PAD, stop as stop_graphics
from placement import Place, load_anchors, locate
from transcript_state import load_active_group, load_active_snapshot


class Blend(c.Structure):
    _fields_ = [(name, c.c_ubyte) for name in ("op", "flags", "alpha", "format")]


WNDPROC = c.WINFUNCTYPE(c.c_ssize_t, pointer, uint, w.WPARAM, w.LPARAM)


class WndClassW(c.Structure):
    _fields_ = [
        ("style", uint),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", integer),
        ("cbWndExtra", integer),
        ("hInstance", pointer),
        ("hIcon", pointer),
        ("hCursor", pointer),
        ("hbrBackground", pointer),
        ("lpszMenuName", w.LPCWSTR),
        ("lpszClassName", w.LPCWSTR),
    ]


create_window = api(user, "CreateWindowExW", pointer, dword, w.LPCWSTR, w.LPCWSTR, dword,
                    integer, integer, integer, integer, pointer, pointer, pointer, pointer)
move = api(user, "SetWindowPos", integer, pointer, pointer, integer, integer, integer, integer, uint)
update_layered = api(user, "UpdateLayeredWindow", integer, pointer, pointer, pointer, pointer, pointer,
                     pointer, dword, pointer, dword)
set_layered_attrs = api(user, "SetLayeredWindowAttributes", boolean, pointer, dword, c.c_ubyte, dword)
show_win = api(user, "ShowWindow", integer, pointer, integer)
destroy_window = api(user, "DestroyWindow", integer, pointer)
peek = api(user, "PeekMessageW", integer, pointer, pointer, uint, uint, uint)
dispatch = api(user, "DispatchMessageW", w.LPARAM, pointer)
def_wnd_proc = api(user, "DefWindowProcW", c.c_ssize_t, pointer, uint, w.WPARAM, w.LPARAM)
register_class = api(user, "RegisterClassW", w.ATOM, c.POINTER(WndClassW))
get_module = api(kernel, "GetModuleHandleW", pointer, w.LPCWSTR)
load_cursor = api(user, "LoadCursorW", pointer, pointer, pointer)
create_mutex = api(kernel, "CreateMutexW", pointer, pointer, boolean, w.LPCWSTR)
create_event = api(kernel, "CreateEventW", pointer, pointer, boolean, boolean, w.LPCWSTR)
set_event = api(kernel, "SetEvent", boolean, pointer)
wait_single = api(kernel, "WaitForSingleObject", dword, pointer, dword)

# WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT
EX_STYLE = 0x00080000 | 0x00000080 | 0x08000000 | 0x00000020
# Tiny switcher hit zones omit WS_EX_TRANSPARENT while keeping WS_EX_NOACTIVATE so clicks never steal focus.
BTN_EX_STYLE = 0x00080000 | 0x00000080 | 0x08000000
BTN_CLASS = "AgyTaskPanelClickZone"
_CLICK_ZONES: dict[int, object] = {}
_PRESSED_ZONES: set[int] = set()
_BTN_CLASS_REGISTERED = False


def _click_zone_proc(hwnd, msg, wp, lp):
    key = int(hwnd or 0)
    if msg == 0x0021:  # WM_MOUSEACTIVATE -> MA_NOACTIVATE
        return 3
    if msg == 0x0084:  # WM_NCHITTEST -> HTCLIENT
        return 1
    if msg == 0x0201:  # WM_LBUTTONDOWN
        _PRESSED_ZONES.add(key)
        return 0
    if msg == 0x0202:  # WM_LBUTTONUP (ignore orphaned releases dragged in from outside)
        if key in _PRESSED_ZONES:
            _PRESSED_ZONES.discard(key)
            cb = _CLICK_ZONES.get(key)
            if cb:
                cb(0)
        return 0
    if msg == 0x02A3:  # WM_MOUSELEAVE
        _PRESSED_ZONES.discard(key)
        return 0
    if msg == 0x020A:  # WM_MOUSEWHEEL
        cb = _CLICK_ZONES.get(key)
        if cb:
            delta = c.c_short((wp >> 16) & 0xFFFF).value
            cb(-1 if delta > 0 else 1)
        return 0
    return def_wnd_proc(hwnd, msg, wp, lp)


_CLICK_WNDPROC = WNDPROC(_click_zone_proc)


def _ensure_btn_class():
    global _BTN_CLASS_REGISTERED
    if _BTN_CLASS_REGISTERED:
        return
    hinst = get_module(None)
    cursor = load_cursor(None, pointer(32649))  # IDC_HAND
    wc = WndClassW(0, _CLICK_WNDPROC, 0, 0, hinst, None, cursor, None, None, BTN_CLASS)
    c.set_last_error(0)
    atom = register_class(ref(wc))
    if not atom and c.get_last_error() != 1410:
        raise c.WinError(c.get_last_error())
    _BTN_CLASS_REGISTERED = True


class ClickZone:
    """Invisible non-activating Win32 hit target overlaid strictly over a ‹ / › chevron."""

    def __init__(self, callback):
        _ensure_btn_class()
        self.callback = callback
        self.hwnd = create_window(BTN_EX_STYLE, BTN_CLASS, "", 0x80000000, 0, 0, 1, 1, None, None, get_module(None), None)
        if not self.hwnd:
            raise c.WinError(c.get_last_error())
        # alpha=1 is visually invisible (0.39%) yet hit-testable by DWM (alpha=0 passes clicks through).
        set_layered_attrs(self.hwnd, 0, 1, 2)
        _CLICK_ZONES[int(self.hwnd)] = callback
        self.shown = False
        self.rect = None

    def place(self, x: int, y: int, width: int, height: int):
        rect = (x, y, width, height)
        if self.shown and self.rect == rect:
            return
        move(self.hwnd, pointer(-1), x, y, max(1, width), max(1, height), 0x0010 | 0x0040 | 0x0200)
        self.shown = True
        self.rect = rect

    def hide(self):
        if self.hwnd:
            _PRESSED_ZONES.discard(int(self.hwnd))
        if self.shown:
            show_win(self.hwnd, 0)
            self.shown = False
            self.rect = None

    def close(self):
        if self.hwnd:
            key = int(self.hwnd)
            _PRESSED_ZONES.discard(key)
            _CLICK_ZONES.pop(key, None)
            destroy_window(self.hwnd)
            self.hwnd = None
            self.shown = False
            self.rect = None


def newly_completed(former, rows):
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
    def __init__(self, on_step=None):
        self.hwnd = create_window(EX_STYLE, "Static", "", 0x80000000, 0, 0, 1, 1, None, None, None, None)
        if not self.hwnd:
            raise c.WinError(c.get_last_error())
        self.shown = False
        self.picture = self.key = self.content_key = self.position = None
        self.rendered_lo = self.rendered_hi = 0
        self.arrivals_indices: tuple[int, ...] = ()
        self.message = w.MSG()
        self.birth = self.changed = self.last_frame = 0.0
        self.alpha = 0
        self.on_step = on_step
        self.prev_zone: ClickZone | None = None
        self.next_zone: ClickZone | None = None

    def _sync_zones(self, x: int, y: int, scale: float, pic: Drawing):
        if not self.on_step or not pic.prev_rect or not pic.next_rect:
            if self.prev_zone:
                self.prev_zone.hide()
            if self.next_zone:
                self.next_zone.hide()
            return
        if self.prev_zone is None:
            self.prev_zone = ClickZone(lambda wheel: self.on_step(wheel if wheel else -1))
        if self.next_zone is None:
            self.next_zone = ClickZone(lambda wheel: self.on_step(wheel if wheel else 1))
        px, py, pw, ph = pic.prev_rect
        nx, ny, nw, nh = pic.next_rect
        self.prev_zone.place(round(x + px * scale), round(y + py * scale), max(1, round(pw * scale)), max(1, round(ph * scale)))
        self.next_zone.place(round(x + nx * scale), round(y + ny * scale), max(1, round(nw * scale)), max(1, round(nh * scale)))

    def pump(self):
        while peek(ref(self.message), None, 0, 0, 1):
            dispatch(ref(self.message))

    def hide(self):
        if self.prev_zone:
            self.prev_zone.hide()
        if self.next_zone:
            self.next_zone.hide()
        if self.shown:
            show_win(self.hwnd, 0)
        self.shown = False
        self.position = None
        if self.picture:
            self.picture.close()
            self.picture = self.key = self.content_key = None
        self.rendered_lo = self.rendered_hi = 0
        self.arrivals_indices = ()

    def close(self):
        self.hide()
        if self.prev_zone:
            self.prev_zone.close()
            self.prev_zone = None
        if self.next_zone:
            self.next_zone.close()
            self.next_zone = None
        if self.hwnd:
            destroy_window(self.hwnd)
            self.hwnd = None

    def draw(
        self,
        place: Place,
        rows,
        now: float,
        leaving: float = 1.0,
        light: bool = False,
        counter_text: str | None = None,
        member_label: str | None = None,
        member_pos: tuple[int, int] | None = None,
    ):
        content_key = (place.thread, place.width, place.scale, place.form, light, counter_text, member_label, member_pos, rows)
        key = (place.thread, place.width, place.maximum, place.scale, place.form, light, counter_text, member_label, member_pos, rows)
        same_layout = (
            self.picture is not None
            and self.content_key == content_key
            and (place.form == "strip" or self.rendered_lo <= place.maximum <= self.rendered_hi)
        )
        fresh = (key != self.key) and not same_layout
        if fresh:
            same_thread = bool(self.key and self.key[0] == place.thread)
            former = self.key[-1] if same_thread else ()
            arrived = newly_completed(former, rows)
            keep_arrivals = ()
            if (
                not arrived
                and same_thread
                and self.picture is not None
                and self.picture.arrivals
                and self.arrivals_indices
                and now - self.changed < 0.19
            ):
                keep_arrivals = tuple(
                    i for i in self.arrivals_indices
                    if i < len(rows) and i < len(former) and rows[i] == former[i] and rows[i][1] == "completed"
                )
            if arrived:
                draw_arrived = arrived
                self.arrivals_indices = tuple(arrived)
                next_changed = now
            elif keep_arrivals:
                draw_arrived = list(keep_arrivals)
                self.arrivals_indices = keep_arrivals
                next_changed = self.changed
            else:
                draw_arrived = []
                self.arrivals_indices = ()
                next_changed = now
            new_image = Drawing(rows, place.width, place.maximum, place.scale, draw_arrived, place.form, light, counter_text, member_label, member_pos)
            if self.picture:
                self.picture.close()
            self.picture = new_image
            self.key = key
            self.content_key = content_key
            self.rendered_lo = new_image.height
            self.rendered_hi = (10**9 if place.maximum >= 46 * len(rows) + 44 else place.maximum) if place.form == "rail" else 10**9
            self.changed = next_changed
            if not self.shown:
                self.birth = now
        pic = self.picture
        s = pic.surface
        opacity = max(0.0, min(1.0, (now - self.birth) / 0.14, leaving))
        amount = round(255 * (1 - (1 - opacity) ** 2))
        x = round(place.center - s.w / 2)
        y = round(place.base) if place.anchor_top else round(place.base - s.h + PAD * place.scale)
        animating = bool(pic.active or pic.arrivals)
        if not fresh and self.position == (x, y) and amount == self.alpha:
            if not animating or now - self.last_frame < 1 / 48:
                return
        pic.frame(now, now - self.changed)
        if not pic.arrivals:
            self.arrivals_indices = ()
        origin, extent, local = w.POINT(x, y), w.SIZE(s.w, s.h), w.POINT(0, 0)
        blend = Blend(0, 0, amount, 1)
        if not update_layered(self.hwnd, None, ref(origin), ref(extent), s.dc, ref(local), 0, ref(blend), 2):
            raise c.WinError(c.get_last_error())
        if not self.shown:
            if not move(self.hwnd, pointer(-1), 0, 0, 0, 0, 0x0010 | 0x0040 | 0x0200 | 3):
                raise c.WinError(c.get_last_error())
            self.shown = True
        if leaving <= 0.0:
            if self.prev_zone:
                self.prev_zone.hide()
            if self.next_zone:
                self.next_zone.hide()
        else:
            self._sync_zones(x, y, place.scale, pic)
        self.alpha, self.position, self.last_frame = amount, (x, y), now


class Locator:
    """Runs UIA queries on a dedicated COM thread so message pumping stays instant."""

    def __init__(self, notify_fn):
        self.wake = threading.Event()
        self.halt = threading.Event()
        self.notify_fn = notify_fn
        self._lock = threading.Lock()
        self.request = None
        self.answer = None
        self.misses = 0
        self.thread = threading.Thread(target=self.run, name="AgyTaskLocator", daemon=True)
        self.thread.start()

    def submit(self, job):
        changed = False
        with self._lock:
            if job != self.request:
                changed = True
                prev = self.answer
                self.request = job
                self.misses = 0
                if (
                    job is not None
                    and prev is not None
                    and prev[0] == job
                    and prev[2] is not None
                    and (time.monotonic() - prev[1]) < 2.5
                ):
                    self.answer = prev
                else:
                    self.answer = None
        if changed:
            self.wake.set()

    def current_answer(self):
        with self._lock:
            return self.answer

    def close(self):
        self.halt.set()
        self.wake.set()
        self.thread.join(0.6)

    def run(self):
        try:
            last_match = 0.0
            with automation() as client:
                while not self.halt.is_set():
                    self.wake.clear()
                    with self._lock:
                        job = self.request
                        if not job:
                            self.misses = 0
                    if not job:
                        self.wake.wait(1.0)
                        continue
                    window, thread_id, cfg = job
                    place = None
                    if get_foreground() == window[0]:
                        with suppress(Exception):
                            place = locate(client, window, thread_id, cfg)
                    now = time.monotonic()
                    notify = False
                    with self._lock:
                        if job == self.request:
                            notify = True
                            if get_foreground() != window[0]:
                                self.misses = 0
                                self.answer = (job, now, None)
                            elif place is not None:
                                self.misses = 0
                                last_match = now
                                self.answer = (job, now, place)
                            else:
                                self.misses += 1
                                prev = self.answer
                                if self.misses >= 2 or not (
                                    prev and prev[0] == job and prev[2] is not None and now - prev[1] < 2.5
                                ):
                                    self.answer = (job, now, None)
                    if notify:
                        self.notify_fn()
                    delay = 0.16 if place else (0.06 if now - last_match < 1.6 else 0.48)
                    self.wake.wait(delay)
        except OSError:
            with self._lock:
                self.answer = None


def resolve_light(theme_opt: str) -> bool:
    if theme_opt == "light":
        return True
    if theme_opt == "dark":
        return False
    return is_light_theme()


def run_demo(theme_opt: str = "auto") -> int:
    """Render a 6-second floating card demo with swarm switcher preview on the current desktop."""
    popup = Popup()
    try:
        light = resolve_light(theme_opt)
        user_w = user.GetSystemMetrics(0) or 1920
        user_h = user.GetSystemMetrics(1) or 1080
        scale = 1.25
        card_place = Place("demo", user_w - 220, user_h - 110, 300, 240, scale, "rail")
        stages = [
            (0.0, (("读取仓库说明与脚本", "completed"), ("解析 Hook 事件", "completed"), ("运行单元测试", "running"), ("输出交付总结", "pending"))),
            (2.0, (("读取仓库说明与脚本", "completed"), ("解析 Hook 事件", "completed"), ("运行单元测试", "completed"), ("输出交付总结", "running"))),
            (4.0, (("读取仓库说明与脚本", "completed"), ("解析 Hook 事件", "completed"), ("运行单元测试", "completed"), ("输出交付总结", "completed"))),
        ]
        t0 = time.monotonic()
        while True:
            popup.pump()
            elapsed = time.monotonic() - t0
            if elapsed >= 6.2:
                break
            rows = stages[0][1]
            for mark, r in stages:
                if elapsed >= mark:
                    rows = r
            fading = max(0.0, (6.2 - elapsed) / FADE) if elapsed > 6.02 else 1.0
            popup.draw(card_place, rows, time.monotonic(), fading, light, member_label="主控", member_pos=(1, 3))
            time.sleep(1 / 45)
    finally:
        popup.close()
        stop_graphics()
    return 0


def _write_status(payload: dict):
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        dst = DATA_DIR / "last_status.json"
        tmp = dst.with_name(dst.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, dst)
    except OSError:
        pass


def should_auto_exit(has_active: bool, idle_for: float, app_open: bool, grace: float = IDLE_EXIT_GRACE) -> bool:
    """Exit automatically when Antigravity closes or after all active conversations finish and fade out."""
    if not app_open:
        return True
    return (not has_active) and (idle_for >= grace)


def select_member_index(members, pinned_id: str | None, step_delta: int = 0) -> int:
    """Resolve the pinned swarm member deterministically (defaults to coordinator index 0, never jumps on pings)."""
    if not members:
        return 0
    idx = 0
    if pinned_id:
        for i, m in enumerate(members):
            if m.conversation_id == pinned_id:
                idx = i
                break
    if step_delta and len(members) >= 2:
        idx = (idx + step_delta) % len(members)
    return idx


def run_daemon(theme_override: str | None = None) -> int:
    c.set_last_error(0)
    mutex = create_mutex(None, False, OVERLAY_MUTEX)
    if not mutex or c.get_last_error() == 183:
        if mutex:
            close_handle(mutex)
        return 0

    wake_event = create_event(None, False, False, WAKE_EVENT)
    popup = None
    locator = None
    last_cfg_read = 0.0
    last_app_check = 0.0
    last_any_active_check = -1.0
    cached_any_active = False
    last_diag_key = None
    app_open = True
    idle_since: float | None = None
    pinned: OrderedDict[str, str] = OrderedDict()
    pending_step: list = [None, 0]
    current_root: list[str | None] = [None]
    cfg = load_anchors()

    def signal_loop():
        if wake_event:
            set_event(wake_event)

    def on_step(delta: int):
        root_id = current_root[0]
        if not root_id:
            return
        if pending_step[0] != root_id:
            pending_step[0] = root_id
            pending_step[1] = 0
        pending_step[1] += delta
        signal_loop()

    try:
        popup = Popup(on_step=on_step)
        locator = Locator(signal_loop)
        while True:
            popup.pump()
            now_wall = time.time()
            now_mono = time.monotonic()
            if now_mono - last_cfg_read > 2.0:
                cfg = load_anchors()
                last_cfg_read = now_mono
            theme_opt = theme_override or cfg.get("theme", "auto")
            light = resolve_light(theme_opt)

            fg = get_foreground()
            window = desktop_window(fg)
            win_title = window_title(fg) if window else ""
            # Strict Codex-grade per-window binding: never display another chat's tasks on this window.
            group = load_active_group(now=now_wall, window_title=win_title) if window else None
            if group is not None:
                any_active = True
                cached_any_active = True
                last_any_active_check = now_mono
            elif now_mono - last_any_active_check >= 0.5:
                cached_any_active = load_active_group(now=now_wall, window_title=None) is not None
                last_any_active_check = now_mono
                any_active = cached_any_active
            else:
                any_active = cached_any_active

            if window is not None:
                app_open = True
                last_app_check = now_mono
            elif now_mono - last_app_check >= 2.0:
                app_open = has_antigravity_window()
                last_app_check = now_mono

            if any_active:
                idle_since = None
            elif idle_since is None:
                idle_since = now_mono

            idle_for = 0.0 if idle_since is None else (now_mono - idle_since)
            if should_auto_exit(any_active, idle_for, app_open):
                _write_status({
                    "pid": os.getpid(),
                    "event": "auto_exit",
                    "app_open": app_open,
                    "has_snap": any_active,
                    "idle_for": round(idle_for, 2),
                    "fg": fg,
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                })
                return 0

            member = None
            member_idx = 0
            member_pos = None
            if group and group.members:
                current_root[0] = group.root_id
                delta = pending_step[1] if pending_step[0] == group.root_id else 0
                pending_step[0] = None
                pending_step[1] = 0
                desired_id = pinned.get(group.root_id, group.root_id)
                member_idx = select_member_index(group.members, desired_id, delta)
                member = group.members[member_idx]
                if delta:
                    pinned[group.root_id] = member.conversation_id
                    pinned.move_to_end(group.root_id)
                    while len(pinned) > 32:
                        pinned.popitem(last=False)
                if len(group.members) >= 2:
                    member_pos = (member_idx + 1, len(group.members))
            else:
                current_root[0] = None
                pending_step[0] = None
                pending_step[1] = 0

            snap = member.snapshot if member else None
            # Anchor Locator to group.root_id so cycling swarm members never triggers a UIA rescan.
            job = (window, group.root_id, cfg) if (window and group and snap) else None
            locator.submit(job)
            match = locator.current_answer()
            place = match[2] if (job and match and match[0] == job and now_mono - match[1] < 2.5) else None

            diag_key = (
                bool(group),
                group.root_id if group else None,
                len(group.members) if group else 0,
                member.conversation_id if member else None,
                member.label if member else None,
                snap.source if snap else "",
                group.all_done if group else False,
                len(snap.rows) if snap else 0,
                fg,
                win_title[:64],
                bool(window),
                (place.center, place.base, place.width, place.form, place.anchor_top) if place else None,
                app_open,
            )
            if diag_key != last_diag_key:
                last_diag_key = diag_key
                _write_status({
                    "pid": os.getpid(),
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "fg": fg,
                    "win_title": win_title[:64],
                    "window": list(window) if window else None,
                    "win_matched": bool(group),
                    "app_open": app_open,
                    "group_root": group.root_id if group else None,
                    "group_count": len(group.members) if group else 0,
                    "selected_member": member.conversation_id if member else None,
                    "selected_label": member.label if member else None,
                    "snap_source": snap.source if snap else None,
                    "snap_done": snap.done if snap else None,
                    "snap_rows": [list(r) for r in snap.rows[:4]] if snap else [],
                    "place": list(diag_key[11]) if diag_key[11] else None,
                })

            if group and member and snap and window and place and get_foreground() == window[0]:
                fading = 1.0
                if group.all_done and group.latest_done_at is not None:
                    fading = max(0.0, (group.latest_done_at + FINISH_HOLD - now_wall) / FADE)
                draw_place = Place(member.conversation_id, place.center, place.base, place.width, place.maximum, place.scale, place.form, place.anchor_top)
                popup.draw(
                    draw_place,
                    snap.rows,
                    now_mono,
                    fading,
                    light,
                    snap.counter_text,
                    member_label=member.label if member_pos else None,
                    member_pos=member_pos,
                )
                interval = 1 / 45 if (popup.picture.active or popup.picture.arrivals or fading < 1 or popup.alpha < 255) else 0.032
            else:
                popup.hide()
                interval = 0.10 if any_active else 0.25
            if wake_event:
                wait_single(wake_event, max(1, int(interval * 1000)))
            else:
                time.sleep(interval)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        _write_status({"pid": os.getpid(), "event": "error", "error": f"{type(exc).__name__}: {exc}", "ts": time.strftime("%Y-%m-%dT%H:%M:%S")})
        return 1
    finally:
        if locator:
            locator.close()
        if popup:
            popup.close()
        if wake_event:
            close_handle(wake_event)
        close_handle(mutex)
        stop_graphics()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", help="Show a 6-second floating card demo.")
    ap.add_argument("--once", action="store_true", help="Check active snapshot once and exit.")
    ap.add_argument("--theme", choices=("auto", "dark", "light"), default=None)
    args = ap.parse_args()
    if args.demo:
        return run_demo(args.theme or "auto")
    if args.once:
        snap = load_active_snapshot()
        print("Active snapshot:", snap)
        return 0
    return run_daemon(args.theme)


if __name__ == "__main__":
    raise SystemExit(main())
