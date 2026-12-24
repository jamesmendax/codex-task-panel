"""Window identity and physical client coordinates for the Windows Antigravity desktop app."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
import re

user = c.WinDLL("user32", use_last_error=True)
kernel = c.WinDLL("kernel32", use_last_error=True)
dwm = c.WinDLL("dwmapi", use_last_error=True)


def api(library, name, result, *arguments):
    method = getattr(library, name)
    method.restype = result
    method.argtypes = list(arguments)
    return method


handle = w.HWND
pointer = c.c_void_p
integer = c.c_int
uint = w.UINT
dword = w.DWORD
boolean = w.BOOL
ref = c.byref

set_dpi = api(user, "SetProcessDpiAwarenessContext", boolean, pointer)
try:
    set_dpi(pointer(-4))
except Exception:
    pass

get_foreground = api(user, "GetForegroundWindow", handle)
get_pid = api(user, "GetWindowThreadProcessId", dword, handle, c.POINTER(dword))
get_rect = api(user, "GetClientRect", boolean, handle, c.POINTER(w.RECT))
to_screen = api(user, "ClientToScreen", boolean, handle, c.POINTER(w.POINT))
get_dpi = api(user, "GetDpiForWindow", uint, handle)
is_visible = api(user, "IsWindowVisible", boolean, handle)
is_minimized = api(user, "IsIconic", boolean, handle)
get_class = api(user, "GetClassNameW", integer, handle, w.LPWSTR, integer)
get_title_len = api(user, "GetWindowTextLengthW", integer, handle)
get_title_text = api(user, "GetWindowTextW", integer, handle, w.LPWSTR, integer)
get_owner = api(user, "GetWindow", handle, handle, uint)
is_active = api(user, "IsWindowEnabled", boolean, handle)
get_attribute = api(dwm, "DwmGetWindowAttribute", c.c_long, handle, dword, pointer, dword)
open_process = api(kernel, "OpenProcess", handle, dword, boolean, dword)
close_handle = api(kernel, "CloseHandle", boolean, handle)
query_exe = api(kernel, "QueryFullProcessImageNameW", boolean, handle, dword, w.LPWSTR, c.POINTER(dword))
enum_callback = c.WINFUNCTYPE(boolean, handle, w.LPARAM)
enumerate_windows = api(user, "EnumWindows", boolean, enum_callback, w.LPARAM)

EXE_PATTERN = re.compile(r"\\Antigravity(?: Beta| Dev| Next)?\.exe$", re.I)


def window_title(hwnd) -> str:
    if not hwnd:
        return ""
    length = get_title_len(hwnd)
    if length <= 0:
        return ""
    buf = c.create_unicode_buffer(min(length + 1, 512))
    get_title_text(hwnd, buf, len(buf))
    return buf.value


@lru_cache(maxsize=64)
def process_exe(pid: int) -> str:
    process = open_process(0x1000, False, pid)
    if not process:
        return ""
    try:
        buf = c.create_unicode_buffer(2048)
        size = dword(len(buf))
        if not query_exe(process, 0, buf, ref(size)):
            return ""
        return buf.value
    finally:
        close_handle(process)


def is_antigravity_process(pid: int) -> bool:
    return bool(EXE_PATTERN.search(process_exe(pid)))


def desktop_window(hwnd):
    if not hwnd or not is_visible(hwnd) or is_minimized(hwnd) or not is_active(hwnd):
        return None
    cls = c.create_unicode_buffer(64)
    get_class(hwnd, cls, len(cls))
    if cls.value != "Chrome_WidgetWin_1" or get_owner(hwnd, 4):
        return None
    pid = dword()
    get_pid(hwnd, ref(pid))
    if not pid.value or not is_antigravity_process(pid.value):
        return None
    hidden = dword()
    if get_attribute(hwnd, 14, ref(hidden), c.sizeof(hidden)) == 0 and hidden.value:
        return None
    box, origin = w.RECT(), w.POINT()
    if not get_rect(hwnd, ref(box)) or not to_screen(hwnd, ref(origin)):
        return None
    dpi = get_dpi(hwnd) or 96
    if box.right < 320 * dpi / 96 or box.bottom < 240 * dpi / 96:
        return None
    return (hwnd, pid.value, origin.x, origin.y, box.right, box.bottom, dpi)


def desktop_windows():
    found = []

    @enum_callback
    def visit(hwnd, _):
        win = desktop_window(hwnd)
        if win:
            found.append(win)
        return True

    enumerate_windows(visit, 0)
    return found


def has_antigravity_window() -> bool:
    """True if any top-level Antigravity window exists (including minimized windows)."""
    found = False

    @enum_callback
    def visit(hwnd, _):
        nonlocal found
        cls = c.create_unicode_buffer(64)
        get_class(hwnd, cls, len(cls))
        if cls.value == "Chrome_WidgetWin_1" and not get_owner(hwnd, 4):
            pid = dword()
            get_pid(hwnd, ref(pid))
            if pid.value and is_antigravity_process(pid.value):
                found = True
                return False
        return True

    enumerate_windows(visit, 0)
    return found


def is_light_theme() -> bool:
    """Read Windows app theme preference (defaults to False = dark)."""
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return bool(val)
    except OSError:
        return False
