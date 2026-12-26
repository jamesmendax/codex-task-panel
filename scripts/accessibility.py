"""Read-only, window-scoped Windows accessibility queries. No edit values."""
from contextlib import contextmanager, ExitStack
from ctypes import wintypes as w
from functools import lru_cache
import ctypes as c
from codex_window import api, integer, pointer, ref, desktop_window

ole = c.WinDLL("ole32")
strings = c.WinDLL("oleaut32")
long = c.c_long
init = api(ole, "CoInitializeEx", long, pointer, w.DWORD)
uninit = api(ole, "CoUninitialize", None)
create = api(ole, "CoCreateInstance", long, pointer, pointer, w.DWORD, pointer, pointer)
free_string = api(strings, "SysFreeString", None, pointer)
make_string = api(strings, "SysAllocString", pointer, w.LPCWSTR)


class Variant(c.Structure):
    _fields_ = [("kind", c.c_ushort), ("padding", c.c_ushort * 3),
                ("value", pointer), ("extra", pointer)]


def success(hr):
    if hr < 0:
        raise OSError("Accessibility request returned 0x%08x" % (hr & 0xffffffff))


@lru_cache(maxsize=96)
def signature(types):
    return c.WINFUNCTYPE(long, pointer, *types)


def invoke(obj, index, types=(), *args):
    if not obj:
        raise OSError("Unavailable accessibility object")
    address = c.cast(obj, c.POINTER(c.POINTER(pointer))).contents[index]
    success(signature(types)(address)(obj, *args))


def read(obj, index, result):
    output = result()
    invoke(obj, index, (pointer,), ref(output))
    if result is w.RECT:
        return output.left, output.top, output.right, output.bottom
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


def managed(stack, obj, index, types=(), *args):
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
        cls = bytes.fromhex("a4db48ffef600142aa8754103eef594e")
        iid = bytes.fromhex("7de5cb30d0d92a45ab137ac5ac4825ee")
        success(create(cls, None, 1, iid, ref(client)))
        yield client
    finally:
        release(client)
        uninit()


def condition(stack, client, key, value):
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


def find_controls(client, hwnd, filters, limit=80, details=False):
    """Return visible bounds for controls that match a type, ID or exact name."""
    if not desktop_window(hwnd) or not filters:
        return []
    with ExitStack() as stack:
        root = managed(stack, client, 6, (pointer,), hwnd)
        query = None
        for key, value in filters:
            item = condition(stack, client, key, value)
            query = item if query is None else managed(stack, client, 28, (pointer, pointer), query, item)
        return bounds(stack, client, root, query, limit, details)


def bounds(stack, client, root, query, limit, details):
    cache = managed(stack, client, 20)
    properties = [30001, 30003, 30022, 30011]
    if details:
        properties.extend([30012, 30101])
    for key in properties:
        invoke(cache, 3, (integer,), key)
    elements = managed(stack, root, 8, (integer, pointer, pointer), 4, query, cache)
    total = read(elements, 3, integer)
    if total > limit:
        return []
    results = []
    for number in range(total):
        element = managed(stack, elements, 4, (integer,), number)
        try:
            kind = read(element, 53, integer)
            bounds = read(element, 75, w.RECT)
            if read(element, 70, integer) or bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                continue
            key = read(element, 61, pointer)
            extra = (read(element, 62, pointer), read(element, 77, pointer)) if details else ()
            results.append((kind, bounds, key, *extra))
        except OSError:
            continue
    return results


def interior(client, hwnd, role, box):
    """Read geometry inside just the selected panel or composer group. Never read field values."""
    if not desktop_window(hwnd):
        return []
    with ExitStack() as stack:
        root = managed(stack, client, 6, (pointer,), hwnd)
        query = condition(stack, client, 30101, role)
        cache = managed(stack, client, 20)
        invoke(cache, 3, (integer,), 30001)
        result = managed(stack, root, 8, (integer, pointer, pointer), 4, query, cache)
        count = read(result, 3, integer)
        if count > 512:
            return []
        for number in range(count-1, -1, -1):
            element = managed(stack, result, 4, (integer,), number)
            if read(element, 75, w.RECT) == box:
                all_items = managed(stack, client, 21)
                return bounds(stack, client, element, all_items, 256, True)
    return []


def choose_composer_group(client, hwnd, matches, choose):
    """Reuse live group elements from one scan, including for the child query."""
    if not desktop_window(hwnd):
        return None
    with ExitStack() as stack:
        root = managed(stack, client, 6, (pointer,), hwnd)
        query = condition(stack, client, 30101, "group")
        cache = managed(stack, client, 20)
        for key in (30001, 30022):
            invoke(cache, 3, (integer,), key)
        groups = managed(stack, root, 8, (integer, pointer, pointer), 4, query, cache)
        count = read(groups, 3, integer)
        if count > 512:
            return None
        candidates = []
        for number in range(count):
            element = managed(stack, groups, 4, (integer,), number)
            box = read(element, 75, w.RECT)
            if box[2] > box[0] and box[3] > box[1] and matches(box) and not read(element, 70, integer):
                candidates.append((box[2] - box[0], box, number, element))
        if candidates:
            all_items = managed(stack, client, 21)
            for _, box, _, element in sorted(candidates)[:2]:
                items = bounds(stack, client, element, all_items, 256, True)
                result = choose(box, items)
                if result is not None:
                    return result
    return None
