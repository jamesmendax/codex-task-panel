"""Single-instance transparent click-through Win32 overlay for Antigravity Task Panel."""
from __future__ import annotations

import argparse
from collections import Counter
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
from agy_window import api, user, kernel, pointer, uint, dword, integer, ref, boolean, get_foreground, desktop_window, has_antigravity_window, close_handle, is_light_theme
from config_paths import DATA_DIR, FADE, FINISH_HOLD, IDLE_EXIT_GRACE, OVERLAY_MUTEX, WAKE_EVENT
from painting import Drawing, PAD, stop as stop_graphics
from placement import Place, corner_place, load_anchors, locate
from transcript_state import load_active_snapshot


class Blend(c.Structure):
    _fields_ = [(name, c.c_ubyte) for name in ("op", "flags", "alpha", "format")]


create_window = api(user, "CreateWindowExW", pointer, dword, w.LPCWSTR, w.LPCWSTR, dword,
                    integer, integer, integer, integer, pointer, pointer, pointer, pointer)
move = api(user, "SetWindowPos", integer, pointer, pointer, integer, integer, integer, integer, uint)
update_layered = api(user, "UpdateLayeredWindow", integer, pointer, pointer, pointer, pointer, pointer,
                     pointer, dword, pointer, dword)
show_win = api(user, "ShowWindow", integer, pointer, integer)
destroy_window = api(user, "DestroyWindow", integer, pointer)
peek = api(user, "PeekMessageW", integer, pointer, pointer, uint, uint, uint)
dispatch = api(user, "DispatchMessageW", w.LPARAM, pointer)
create_mutex = api(kernel, "CreateMutexW", pointer, pointer, boolean, w.LPCWSTR)
create_event = api(kernel, "CreateEventW", pointer, pointer, boolean, boolean, w.LPCWSTR)
set_event = api(kernel, "SetEvent", boolean, pointer)
wait_single = api(kernel, "WaitForSingleObject", dword, pointer, dword)

# WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT
EX_STYLE = 0x00080000 | 0x00000080 | 0x08000000 | 0x00000020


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
    def __init__(self):
        self.hwnd = create_window(EX_STYLE, "Static", "", 0x80000000, 0, 0, 1, 1, None, None, None, None)
        if not self.hwnd:
            raise c.WinError(c.get_last_error())
        self.shown = False
        self.picture = self.key = self.position = None
        self.message = w.MSG()
        self.birth = self.changed = self.last_frame = 0.0
        self.alpha = 0

    def pump(self):
        while peek(ref(self.message), None, 0, 0, 1):
            dispatch(ref(self.message))

    def hide(self):
        if self.shown:
            show_win(self.hwnd, 0)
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

    def draw(self, place: Place, rows, now: float, leaving: float = 1.0, light: bool = False, counter_text: str | None = None):
        key = (place.thread, place.width, place.maximum, place.scale, place.form, light, counter_text, rows)
        fresh = key != self.key
        if fresh:
            former = self.key[-1] if self.key and self.key[0] == place.thread else ()
            arrived = newly_completed(former, rows)
            new_image = Drawing(rows, place.width, place.maximum, place.scale, arrived, place.form, light, counter_text)
            if self.picture:
                self.picture.close()
            self.picture = new_image
            self.key = key
            self.changed = now
            if not self.shown:
                self.birth = now
        pic = self.picture
        s = pic.surface
        opacity = max(0.0, min(1.0, (now - self.birth) / 0.14, leaving))
        amount = round(255 * (1 - (1 - opacity) ** 2))
        x = round(place.center - s.w / 2)
        y = round(place.base) if place.anchor_top else round(place.base - s.h + PAD * place.scale)
        if not fresh and self.position == (x, y) and amount == self.alpha and not pic.arrivals:
            if not pic.active or now - self.last_frame < 1 / 48:
                return
        pic.frame(now, now - self.changed)
        origin, extent, local = w.POINT(x, y), w.SIZE(s.w, s.h), w.POINT(0, 0)
        blend = Blend(0, 0, amount, 1)
        if not update_layered(self.hwnd, None, ref(origin), ref(extent), s.dc, ref(local), 0, ref(blend), 2):
            raise c.WinError(c.get_last_error())
        if not self.shown:
            if not move(self.hwnd, pointer(-1), 0, 0, 0, 0, 0x0010 | 0x0040 | 0x0200 | 3):
                raise c.WinError(c.get_last_error())
            self.shown = True
        self.alpha, self.position, self.last_frame = amount, (x, y), now


class Locator:
    """Runs UIA queries on a dedicated COM thread so message pumping stays instant."""

    def __init__(self, notify_fn):
        self.wake = threading.Event()
        self.halt = threading.Event()
        self.notify_fn = notify_fn
        self.request = None
        self.answer = None
        self.thread = threading.Thread(target=self.run, name="AgyTaskLocator", daemon=True)
        self.thread.start()

    def submit(self, job):
        if job != self.request:
            prev = self.answer
            self.request = job
            # Keep the last valid anchor when only the conversation ID changes on the exact same window & geometry.
            if (
                job is not None
                and prev is not None
                and prev[0] is not None
                and prev[0][0] == job[0]
                and prev[2] is not None
                and (time.monotonic() - prev[1]) < 2.5
            ):
                kept = Place(job[1], prev[2].center, prev[2].base, prev[2].width, prev[2].maximum, prev[2].scale, prev[2].form, prev[2].anchor_top)
                self.answer = (job, prev[1], kept)
            elif job is None:
                self.answer = None
            self.wake.set()

    def close(self):
        self.halt.set()
        self.wake.set()
        self.thread.join(0.6)

    def run(self):
        try:
            misses = 0
            last_match = 0.0
            with automation() as client:
                while not self.halt.is_set():
                    self.wake.clear()
                    job = self.request
                    if not job:
                        misses = 0
                        self.wake.wait(1.0)
                        continue
                    window, thread_id, cfg = job
                    place = None
                    if get_foreground() == window[0]:
                        with suppress(Exception):
                            place = locate(client, window, thread_id, cfg)
                    now = time.monotonic()
                    if job == self.request:
                        if get_foreground() != window[0]:
                            misses = 0
                            self.answer = (job, now, None)
                        elif place is not None:
                            misses = 0
                            last_match = now
                            self.answer = (job, now, place)
                        else:
                            misses += 1
                            # Tolerate one transient UIA hiccup on the same window to avoid flickering.
                            prev = self.answer
                            if misses >= 2 or not (prev and prev[0] == job and prev[2] is not None and now - prev[1] < 2.5):
                                self.answer = (job, now, None)
                        self.notify_fn()
                    # Codex-matched cadence: 160ms steady, 60ms fast re-acquire after drop, 480ms sustained miss.
                    delay = 0.16 if place else (0.06 if now - last_match < 1.6 else 0.48)
                    self.wake.wait(delay)
        except OSError:
            self.answer = None


def resolve_light(theme_opt: str) -> bool:
    if theme_opt == "light":
        return True
    if theme_opt == "dark":
        return False
    return is_light_theme()


def run_demo(theme_opt: str = "auto") -> int:
    """Render a 6-second floating card + compact pill demo on the current desktop."""
    popup = Popup()
    try:
        light = resolve_light(theme_opt)
        user_w = user.GetSystemMetrics(0) or 1920
        user_h = user.GetSystemMetrics(1) or 1080
        scale = 1.25
        card_place = Place("demo", user_w - 220, user_h - 110, 290, 240, scale, "rail")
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
            popup.draw(card_place, rows, time.monotonic(), fading, light)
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


def run_daemon(theme_override: str | None = None) -> int:
    c.set_last_error(0)
    mutex = create_mutex(None, False, OVERLAY_MUTEX)
    if not mutex or c.get_last_error() == 183:
        if mutex:
            close_handle(mutex)
        return 0  # Already running

    wake_event = create_event(None, False, False, WAKE_EVENT)
    popup = None
    locator = None
    last_cfg_read = 0.0
    last_app_check = 0.0
    last_diag_key = None
    app_open = True
    idle_since: float | None = None
    cfg = load_anchors()

    def signal_loop():
        if wake_event:
            set_event(wake_event)

    try:
        popup = Popup()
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

            snap = load_active_snapshot(now=now_wall)
            fg = get_foreground()
            window = desktop_window(fg) if snap else None

            if window is not None:
                app_open = True
                last_app_check = now_mono
            elif now_mono - last_app_check >= 2.0:
                app_open = has_antigravity_window()
                last_app_check = now_mono

            if snap is not None:
                idle_since = None
            elif idle_since is None:
                idle_since = now_mono

            idle_for = 0.0 if idle_since is None else (now_mono - idle_since)
            if should_auto_exit(snap is not None, idle_for, app_open):
                _write_status({
                    "pid": os.getpid(),
                    "event": "auto_exit",
                    "app_open": app_open,
                    "has_snap": snap is not None,
                    "idle_for": round(idle_for, 2),
                    "fg": fg,
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                })
                return 0

            job = (window, snap.conversation_id, cfg) if (window and snap) else None
            locator.submit(job)
            match = locator.answer
            place = match[2] if (job and match and match[0] == job and now_mono - match[1] < 2.5) else None

            diag_key = (
                bool(snap),
                snap.source if snap else "",
                snap.done if snap else False,
                len(snap.rows) if snap else 0,
                fg,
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
                    "window": list(window) if window else None,
                    "app_open": app_open,
                    "snap_source": snap.source if snap else None,
                    "snap_done": snap.done if snap else None,
                    "snap_rows": [list(r) for r in snap.rows[:4]] if snap else [],
                    "place": list(diag_key[6]) if diag_key[6] else None,
                })

            if snap and window and place and get_foreground() == window[0]:
                fading = 1.0
                if snap.done and snap.done_at is not None:
                    fading = max(0.0, (snap.done_at + FINISH_HOLD - now_wall) / FADE)
                popup.draw(place, snap.rows, now_mono, fading, light, snap.counter_text)
                interval = 1 / 45 if (popup.picture.active or popup.picture.arrivals or fading < 1 or popup.alpha < 255) else 0.032
            else:
                popup.hide()
                interval = 0.10 if snap else 0.25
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
