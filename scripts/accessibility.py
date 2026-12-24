"""Read-only, window-scoped Windows UI Automation helpers. Never reads edit field values."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
from uuid import UUID

from agy_window import api, integer, pointer, ref, desktop_window

ole = c.WinDLL("ole32")
strings = c.WinDLL("oleaut32")
long = c.c_long
init = api(ole, "CoInitializeEx", long, pointer, w.DWORD)
uninit = api(ole, "CoUninitialize", None)
create = api(ole, "CoCreateInstance", long, pointer, pointer, w.DWORD, pointer, pointer)
free_string = api(strings, "SysFreeString", None, pointer)
make_string = api(strings, "SysAllocString", pointer, w.LPCWSTR)


class Variant(c.Structure):
    _fields_ = [
        ("kind", c.c_ushort),
        ("padding", c.c_ushort * 3),
        ("value", pointer),
        ("extra", pointer),
    ]


def success(hr: int):
    if hr < 0:
        raise OSError(f"Accessibility request returned 0x{hr & 0xffffffff:08x}")


@lru_cache(maxsize=96)
def signature(types):
    return c.WINFUNCTYPE(long, pointer, *types)


def invoke(obj, index: int, types=(), *args):
    if not obj:
        raise OSError("Unavailable accessibility object")
    address = c.cast(obj, c.POINTER(c.POINTER(pointer))).contents[index]
    success(signature(types)(address)(obj, *args))


def read_prop(obj, index: int, result):
    output = result()
    invoke(obj, index, (pointer,), ref(output))
    if result is w.RECT:
        return (output.left, output.top, output.right, output.bottom)
    if result is pointer:
        try:
            return c.wstring_at(output) if output else ""
        finally:
            if output:
                free_string(output)
    return output.value


def release(obj):
    if obj:
        invoke(obj, 2)


def managed(stack: ExitStack, obj, index: int, types=(), *args):
    result = pointer()
    invoke(obj, index, types + (pointer,), *args, ref(result))
    if not result:
        raise OSError("No matching accessibility object")
    stack.callback(release, result)
    return result


@contextmanager
def automation():
    success(init(None, 0))
    client = pointer()
    try:
        cls = UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le
        iid = UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le
        success(create(cls, None, 1, iid, ref(client)))
        yield client
    finally:
        release(client)
        uninit()


def condition(stack: ExitStack, client, key: int, value):
    variant = Variant()
    if isinstance(value, int):
        variant.kind = 3
        variant.value = value
    else:
        variant.kind = 8
        variant.value = make_string(value)
        if not variant.value:
            raise MemoryError()
        stack.callback(free_string, variant.value)
    return managed(stack, client, 23, (integer, Variant), key, variant)


def _fetch_bounds(stack: ExitStack, client, root, query, limit: int, details: bool, include_name: bool = False):
    cache = managed(stack, client, 20)
    properties = [30001, 30003, 30022, 30011]  # rect, controlType, offscreen, automationId
    if details:
        properties.extend([30012, 30101])  # className, ariaRole
    if include_name:
        properties.append(30005)  # name (only used for non-edit chrome labels!)
    for key in properties:
        invoke(cache, 3, (integer,), key)
    elements = managed(stack, root, 8, (integer, pointer, pointer), 4, query, cache)
    total = read_prop(elements, 3, integer)
    if total > limit:
        return []
    results = []
    for number in range(total):
        element = managed(stack, elements, 4, (integer,), number)
        try:
            kind = read_prop(element, 53, integer)
            rect = read_prop(element, 75, w.RECT)
            if read_prop(element, 70, integer) or rect[2] <= rect[0] or rect[3] <= rect[1]:
                continue
            auto_id = read_prop(element, 61, pointer)
            if details:
                cls = read_prop(element, 62, pointer)
                role = read_prop(element, 77, pointer)
                row = [kind, rect, auto_id, cls, role]
            else:
                row = [kind, rect, auto_id]
            if include_name:
                # Never expose editable text field values/names that could hold user drafts.
                if kind in (50004, 50030):
                    row.append("")
                else:
                    nm = read_prop(element, 55, pointer)  # get_CachedName (30005)
                    row.append(nm[:80] if nm else "")
            results.append(tuple(row))
        except OSError:
            continue
    return results


def find_controls(client, hwnd, filters, limit: int = 128, details: bool = True, include_name: bool = False):
    if not desktop_window(hwnd) or not filters:
        return []
    with ExitStack() as stack:
        root = managed(stack, client, 6, (pointer,), hwnd)
        query = None
        for key, value in filters:
            item = condition(stack, client, key, value)
            query = item if query is None else managed(stack, client, 28, (pointer, pointer), query, item)
        return _fetch_bounds(stack, client, root, query, limit, details, include_name)


def interior(client, hwnd, role: str, box: tuple[int, int, int, int], limit: int = 256):
    """Read child geometry inside one identified container. Never reads edit field values."""
    if not desktop_window(hwnd):
        return []
    with ExitStack() as stack:
        root = managed(stack, client, 6, (pointer,), hwnd)
        query = condition(stack, client, 30101, role)
        cache = managed(stack, client, 20)
        invoke(cache, 3, (integer,), 30001)
        result = managed(stack, root, 8, (integer, pointer, pointer), 4, query, cache)
        count = read_prop(result, 3, integer)
        if count > 512:
            return []
        for number in range(count - 1, -1, -1):
            element = managed(stack, result, 4, (integer,), number)
            if read_prop(element, 75, w.RECT) == box:
                all_items = managed(stack, client, 21)
                return _fetch_bounds(stack, client, element, all_items, limit, True, False)
    return []


def snapshot_chrome(client, hwnd, max_nodes: int = 800):
    """Sanitized structural snapshot for --probe calibration only (no text field contents)."""
    win = desktop_window(hwnd)
    if not win:
        return [], {}
    _, _, wx, wy, ww, wh, _ = win
    stats = {"total": 0, "errors": 0, "offscreen": 0, "by_kind": {}}
    with ExitStack() as stack:
        root = managed(stack, client, 6, (pointer,), hwnd)
        all_items = managed(stack, client, 21)
        cache = managed(stack, client, 20)
        for key in (30001, 30003, 30022, 30011, 30012, 30101, 30005):
            invoke(cache, 3, (integer,), key)
        elements = managed(stack, root, 8, (integer, pointer, pointer), 4, all_items, cache)
        total = read_prop(elements, 3, integer)
        stats["total"] = total
        keep_kinds = {50000, 50004, 50007, 50008, 50018, 50019, 50021, 50026, 50030, 50033, 50034}
        keep_roles = {"complementary", "region", "tablist", "tab", "toolbar", "group", "textbox", "button", "main", "navigation", "dialog", "menu", "listbox", "combobox"}
        out = []
        for number in range(total):
            element = managed(stack, elements, 4, (integer,), number)
            try:
                if read_prop(element, 70, integer):
                    stats["offscreen"] += 1
                    continue
                kind = read_prop(element, 53, integer)
                stats["by_kind"][str(kind)] = stats["by_kind"].get(str(kind), 0) + 1
                rect = read_prop(element, 75, w.RECT)
                if rect[2] <= rect[0] or rect[3] <= rect[1]:
                    continue
                role = read_prop(element, 77, pointer) or ""
                if len(out) >= max_nodes:
                    continue
                if kind not in keep_kinds and role not in keep_roles:
                    continue
                auto_id = read_prop(element, 61, pointer) or ""
                cls = read_prop(element, 62, pointer) or ""
                # Only include short chrome names on buttons/tabs/toolbars/landmarks, never edit/document values.
                name = ""
                if kind in (50000, 50018, 50019, 50034) or role in ("button", "tab", "tablist", "toolbar", "complementary"):
                    raw = read_prop(element, 55, pointer) or ""  # get_CachedName (30005)
                    if 0 < len(raw) <= 60:
                        name = raw
                out.append({
                    "kind": kind,
                    "role": role,
                    "class": cls[:160],
                    "auto_id": auto_id[:120],
                    "name": name,
                    "rect": list(rect),
                    "rel": [rect[0] - wx, rect[1] - wy, rect[2] - wx, rect[3] - wy],
                    "size": [rect[2] - rect[0], rect[3] - rect[1]],
                })
            except OSError:
                stats["errors"] += 1
                continue
        return out, stats
