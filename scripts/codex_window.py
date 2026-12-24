"""Window identity and physical client coordinates for the local Codex desktop app."""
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
set_dpi(pointer(-4))
get_foreground = api(user, "GetForegroundWindow", handle)
get_pid = api(user, "GetWindowThreadProcessId", dword, handle, c.POINTER(dword))
get_rect = api(user, "GetClientRect", boolean, handle, c.POINTER(w.RECT))
to_screen = api(user, "ClientToScreen", boolean, handle, c.POINTER(w.POINT))
get_dpi = api(user, "GetDpiForWindow", uint, handle)
is_visible = api(user, "IsWindowVisible", boolean, handle)
is_minimized = api(user, "IsIconic", boolean, handle)
get_class = api(user, "GetClassNameW", integer, handle, w.LPWSTR, integer)
get_owner = api(user, "GetWindow", handle, handle, uint)
is_active = api(user, "IsWindowEnabled", boolean, handle)
get_attribute = api(dwm, "DwmGetWindowAttribute", c.c_long, handle, dword, pointer, dword)
open_process = api(kernel, "OpenProcess", handle, dword, boolean, dword)
close_handle = api(kernel, "CloseHandle", boolean, handle)
query_exe = api(kernel, "QueryFullProcessImageNameW", boolean, handle, dword, w.LPWSTR, c.POINTER(dword))
family_name = api(kernel, "GetPackageFamilyName", c.c_long, handle, c.POINTER(uint), w.LPWSTR)
enum_callback = c.WINFUNCTYPE(boolean, handle, w.LPARAM)
enumerate_windows = api(user, "EnumWindows", boolean, enum_callback, w.LPARAM)
package = "OpenAI.Codex_2p2nqsd0c76g0"


@lru_cache(maxsize=24)
def is_desktop_process(pid):
    process = open_process(0x1000, False, pid)
    if not process:
        return False
    try:
        text = c.create_unicode_buffer(2048)
        length = dword(len(text))
        if not query_exe(process, 0, text, ref(length)):
            return False
        installed_app = re.search(
            r"\\WindowsApps\\OpenAI\.Codex_[\d.]+_(?:x64|arm64)__2p2nqsd0c76g0\\app\\(?:ChatGPT|Codex)\.exe$",
            text.value, re.I,
        )
        if not installed_app:
            return False
        n = uint(len(text))
        result = family_name(process, ref(n), text)
        return (result == 0 and text.value.lower() == package.lower()) or result == 15700
    finally:
        close_handle(process)


def desktop_window(hwnd):
    if not hwnd or not is_visible(hwnd) or is_minimized(hwnd) or not is_active(hwnd):
        return None
    cls = c.create_unicode_buffer(64)
    get_class(hwnd, cls, len(cls))
    if cls.value != "Chrome_WidgetWin_1" or get_owner(hwnd, 4):
        return None
    pid = dword()
    get_pid(hwnd, ref(pid))
    if not pid.value or not is_desktop_process(pid.value):
        return None
    hidden = dword()
    if get_attribute(hwnd, 14, ref(hidden), c.sizeof(hidden)) == 0 and hidden.value:
        return None
    box, origin = w.RECT(), w.POINT()
    if not get_rect(hwnd, ref(box)) or not to_screen(hwnd, ref(origin)):
        return None
    dpi = get_dpi(hwnd) or 96
    if box.right < 310 * dpi / 96 or box.bottom < 240 * dpi / 96:
        return None
    return (hwnd, pid.value, origin.x, origin.y, box.right, box.bottom, dpi)


def desktop_windows():
    found = []

    @enum_callback
    def visit(hwnd, _):
        window = desktop_window(hwnd)
        if window:
            found.append(window)
        return True

    enumerate_windows(visit, 0)
    return found
