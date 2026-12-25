"""DPI-aware native GDI+ drawing for Antigravity Task Panel (dark & light themes)."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
import math
import threading

from agy_window import api, pointer, integer, uint, dword, ref

gdiplus = c.WinDLL("gdiplus", use_last_error=True)
gdi = c.WinDLL("gdi32", use_last_error=True)
real = c.c_float
word = w.WORD


class BitmapInfo(c.Structure):
    _fields_ = [
        ("size", dword), ("width", w.LONG), ("height", w.LONG),
        ("planes", word), ("bits", word), ("compression", dword),
        ("image_size", dword), ("xppm", w.LONG), ("yppm", w.LONG),
        ("colors", dword), ("important", dword),
    ]


class Rectangle(c.Structure):
    _fields_ = [(name, real) for name in ("left", "top", "width", "height")]


class Startup(c.Structure):
    _fields_ = [("version", uint), ("callback", pointer), ("background", integer), ("external", integer)]


create_dc = api(gdi, "CreateCompatibleDC", pointer, pointer)
create_dib = api(gdi, "CreateDIBSection", pointer, pointer, pointer, uint, pointer, pointer, dword)
select_object = api(gdi, "SelectObject", pointer, pointer, pointer)
delete_object = api(gdi, "DeleteObject", integer, pointer)
delete_dc = api(gdi, "DeleteDC", integer, pointer)
graphics_start = api(gdiplus, "GdiplusStartup", integer, pointer, pointer, pointer)
graphics_stop = api(gdiplus, "GdiplusShutdown", None, pointer)
token = pointer()
lock = threading.Lock()


DARK = {
    "paper": 0xFF1D1D1D,
    "edge": 0xFF333333,
    "muted": 0xFFA3A3A3,
    "bright": 0xFFF3F3F3,
    "ring_bg": 0xFF555555,
    "ring_fg": 0xFFEBEBEB,
    "done": 0xFF9E9E9E,
    "warning": 0xFFE9AE73,
    "btn_bg": 0xFF282828,
}
LIGHT = {
    "paper": 0xFFF8F7F4,
    "edge": 0xFFDFDDD6,
    "muted": 0xFF6B6A66,
    "bright": 0xFF181818,
    "ring_bg": 0xFFD4D2CC,
    "ring_fg": 0xFF202020,
    "done": 0xFF70706C,
    "warning": 0xFFC26A1B,
    "btn_bg": 0xFFECEAE4,
}
PAD = 0


def start():
    with lock:
        if not token and graphics_start(ref(token), ref(Startup(1, None, 0, 0)), None):
            raise OSError("Windows graphics is unavailable")


def stop():
    with lock:
        if token:
            graphics_stop(token)
            token.value = None


@lru_cache(maxsize=100)
def operation(name, signature):
    return api(gdiplus, "Gdip" + name, integer, *signature)


def call(name, types, *arguments):
    result = operation(name, types)(*arguments)
    if result:
        raise OSError(f"GDI+ {name} failed with status {result}")


def new(name, types, *arguments):
    value = pointer()
    call(name, types + (pointer,), *arguments, ref(value))
    return value


def destroy(name, value):
    if value:
        operation(name, (pointer,))(value)


class Surface:
    """Premultiplied 32-bit DIB shared between GDI+ and UpdateLayeredWindow."""

    def __init__(self, width: int, height: int, scale: float):
        if width < 2 or height < 2 or width * height > 16000000:
            raise ValueError("Invalid surface bounds")
        start()
        self.w, self.h, self.scale = width, height, scale
        self.dc = self.dib = self.old = self.image = self.graphics = self.format = None
        self.fonts, self.brushes, self.pens = {}, {}, {}
        self.bits = pointer()
        try:
            self.dc = create_dc(None)
            if not self.dc:
                raise c.WinError(c.get_last_error())
            info = BitmapInfo(c.sizeof(BitmapInfo), width, -height, 1, 32, 0, width * height * 4)
            self.dib = create_dib(self.dc, ref(info), 0, ref(self.bits), None, 0)
            if not self.dib or not self.bits:
                raise c.WinError(c.get_last_error())
            self.old = select_object(self.dc, self.dib)
            if not self.old:
                raise c.WinError(c.get_last_error())
            self.image = new(
                "CreateBitmapFromScan0",
                (integer, integer, integer, integer, pointer),
                width, height, width * 4, 0xE200B, self.bits,
            )
            self.graphics = new("GetImageGraphicsContext", (pointer,), self.image)
            for name, value in (("SetSmoothingMode", 4), ("SetTextRenderingHint", 3), ("SetPageUnit", 2)):
                call(name, (pointer, integer), self.graphics, value)
            call("ScaleWorldTransform", (pointer, real, real, integer), self.graphics, scale, scale, 0)
            self.format = new("CreateStringFormat", (integer, word), 0x1000, 0)
            call("SetStringFormatLineAlign", (pointer, integer), self.format, 1)
            call("SetStringFormatTrimming", (pointer, integer), self.format, 3)
            call("GraphicsClear", (pointer, uint), self.graphics, 0)
        except Exception:
            self.close()
            raise

    def close(self):
        for table, name in ((self.fonts, "DeleteFont"), (self.brushes, "DeleteBrush"), (self.pens, "DeletePen")):
            for obj in table.values():
                destroy(name, obj)
            table.clear()
        destroy("DeleteStringFormat", self.format)
        destroy("DeleteGraphics", self.graphics)
        destroy("DisposeImage", self.image)
        if self.dc and self.old:
            select_object(self.dc, self.old)
        if self.dib:
            delete_object(self.dib)
        if self.dc:
            delete_dc(self.dc)
        self.dc = self.dib = self.old = self.image = self.graphics = self.format = None

    def brush(self, color: int):
        if color not in self.brushes:
            self.brushes[color] = new("CreateSolidFill", (uint,), color)
        return self.brushes[color]

    def pen(self, color: int, width: float):
        key = (color, width)
        if key not in self.pens:
            pen = new("CreatePen1", (uint, real, integer), color, width, 0)
            self.pens[key] = pen
            call("SetPenLineCap197819", (pointer, integer, integer, integer), pen, 2, 2, 2)
            call("SetPenLineJoin", (pointer, integer), pen, 2)
        return self.pens[key]

    def font(self, size: float, wide: bool):
        key = (size, wide)
        if key not in self.fonts:
            families = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI") if wide else ("Segoe UI", "Arial")
            for family in families:
                try:
                    handle = new("CreateFontFamilyFromName", (w.LPCWSTR, pointer), family, None)
                except OSError:
                    continue
                try:
                    self.fonts[key] = new("CreateFont", (pointer, real, integer, integer), handle, size, 0, 2)
                finally:
                    destroy("DeleteFontFamily", handle)
                break
        return self.fonts[key]

    def text(self, text: str, x: float, y: float, width: float, height: float, color: int, size: float):
        font = self.font(size, any(ord(ch) > 0x2FF for ch in text))
        bounds = Rectangle(x, y, width, height)
        call(
            "DrawString",
            (pointer, w.LPCWSTR, integer, pointer, pointer, pointer, pointer),
            self.graphics, text, -1, font, ref(bounds), self.format, self.brush(color),
        )

    def measure(self, text: str, size: float) -> float:
        font = self.font(size, any(ord(ch) > 0x2FF for ch in text))
        bounds, result = Rectangle(0, 0, 8192, 128), Rectangle()
        call(
            "MeasureString",
            (pointer, w.LPCWSTR, integer, pointer, pointer, pointer, pointer, pointer, pointer),
            self.graphics, text, -1, font, ref(bounds), self.format, ref(result), None, None,
        )
        return result.width

    def rounded(self, x: float, y: float, width: float, height: float, radius: float, color: int, edge=None):
        path = new("CreatePath", (integer,), 0)
        try:
            d = radius * 2
            for a, b, angle in (
                (x, y, 180),
                (x + width - d, y, 270),
                (x + width - d, y + height - d, 0),
                (x, y + height - d, 90),
            ):
                call("AddPathArc", (pointer,) + (real,) * 6, path, a, b, d, d, angle, 90)
            call("ClosePathFigure", (pointer,), path)
            call("FillPath", (pointer, pointer, pointer), self.graphics, self.brush(color), path)
            if edge is not None:
                call("DrawPath", (pointer, pointer, pointer), self.graphics, self.pen(edge, 1), path)
        finally:
            destroy("DeletePath", path)

    def disc(self, x: float, y: float, radius: float, color: int):
        call(
            "FillEllipse",
            (pointer, pointer) + (real,) * 4,
            self.graphics, self.brush(color), x - radius, y - radius, radius * 2, radius * 2,
        )

    def arc(self, x: float, y: float, radius: float, color: int, width: float, start_angle: float, angle: float):
        call(
            "DrawArc",
            (pointer, pointer) + (real,) * 6,
            self.graphics, self.pen(color, width), x - radius, y - radius, radius * 2, radius * 2, start_angle, angle,
        )

    def line(self, x: float, y: float, x2: float, y2: float, color: int, width: float = 1.45):
        call(
            "DrawLine",
            (pointer, pointer) + (real,) * 4,
            self.graphics, self.pen(color, width), x, y, x2, y2,
        )

    def flush(self):
        call("Flush", (pointer, integer), self.graphics, 1)


def wrap(surface: Surface, text: str, width: float, size: float):
    if surface.measure(text, size) <= width:
        return (text,)
    low, high = 1, len(text)
    while high > low + 1:
        mid = (low + high) // 2
        if surface.measure(text[:mid], size) < width - 2:
            low = mid
        else:
            high = mid
    cut = text.rfind(" ", max(1, low - 12), low)
    if cut < 0 or ord(text[low - 1]) > 0x300:
        cut = low
    if cut > 1 and text[cut : cut + 1] in ",.!?)，。！？）、：":
        cut -= 1
    while cut > 1 and text[cut - 1] in " ([（【《“":
        cut -= 1
    if cut > 2 and len(text) - cut == 1:
        cut -= 1
    return text[:cut].strip(), text[cut:].strip()


def truncate_to_width(surface: Surface, text: str, max_width: float, size: float) -> str:
    """Hard Python-side truncation with ellipsis; measures the full candidate to account for CJK font fallback."""
    if max_width <= 6:
        return ""
    if surface.measure(text, size) <= max_width:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        candidate = text[:mid].rstrip() + ell
        if surface.measure(candidate, size) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    clipped = text[:lo].rstrip()
    return (clipped + ell) if clipped else ""


def layout(rows, width: float, maximum: float, scale: float):
    probe = Surface(8, 8, scale)
    try:
        items = []
        size, spacing, line = 12.5, 24, 17
        for size, spacing, line, split in (
            (13.5, 27, 18, True),
            (13.0, 25, 18, True),
            (12.5, 23, 17, False),
            (12.0, 21, 16, False),
        ):
            items = []
            for index, (label, state) in enumerate(rows):
                lines = wrap(probe, label, width - 48, size) if split else (label,)
                items.append((index, state, lines, spacing + line * (len(lines) - 1)))
            height = sum(item[-1] for item in items) + 42
            if height <= maximum:
                return items, height, size, spacing, line, False
        active = next(
            (i for i, (_, state) in enumerate(rows) if state in ("running", "waiting", "blocked")),
            len(rows) - 1,
        )
        count = max(1, (int(maximum) - 42) // spacing)
        begin = max(0, min(active - count // 2, len(rows) - count))
        items = items[begin : begin + count]
        return items, 42 + len(items) * spacing, size, spacing, line, True
    finally:
        probe.close()


def _draw_chevron(s: Surface, cx: float, cy: float, direction: int, color: int, size: float = 3.2):
    dx = size * 0.72 * direction
    s.line(cx - dx, cy - size, cx + dx, cy, color, 1.35)
    s.line(cx + dx, cy, cx - dx, cy + size, color, 1.35)


class Drawing:
    def __init__(
        self,
        rows,
        width: float,
        maximum: float,
        scale: float,
        changed=(),
        form: str = "rail",
        light: bool = False,
        counter_text: str | None = None,
        member_label: str | None = None,
        member_pos: tuple[int, int] | None = None,
    ):
        self.pal = LIGHT if light else DARK
        pal = self.pal
        compact = form == "strip"
        if compact:
            index = next(
                (i for i, (_, tag) in enumerate(rows) if tag in ("running", "waiting", "blocked")),
                len(rows) - 1,
            )
            label, state = rows[index]
            items = [(index, state, (label,), 26)]
            height, size, spacing, line, partial = 26, 12.0, 26, 17, True
        else:
            items, height, size, spacing, line, partial = layout(rows, width, maximum, scale)
        self.width, self.height = width, height
        self.surface = s = Surface(math.ceil(width * scale), math.ceil(height * scale), scale)
        self.active = None
        self.arrivals = []
        self.prev_rect = None
        self.next_rect = None
        has_switcher = bool(member_pos and member_pos[1] >= 2)
        try:
            count = sum(1 for _, tag in rows if tag == "completed")
            ratio = counter_text if counter_text is not None else f"{count} / {len(rows)}"
            inset = 1
            s.rounded(inset, inset, width - 2, height - 2, 13 if compact else 12, pal["paper"], pal["edge"])
            y, x = (0, 14.0) if compact else (33, 20.0)
            text_x = x + 13.0
            ratio_x = width - 10
            if not compact:
                if has_switcher:
                    pos_idx, pos_total = member_pos
                    pos_txt = f"{pos_idx}/{pos_total}"
                    btn_w, btn_h, btn_y = 18.0, 20.0, 6.5
                    pos_w = math.ceil(s.measure(pos_txt, 11.2)) + 2
                    next_x = width - 10.0 - btn_w
                    pos_x = next_x - pos_w - 1.0
                    prev_x = pos_x - btn_w - 1.0
                    s.rounded(prev_x - 2.0, btn_y, (next_x + btn_w) - prev_x + 4.0, btn_h, 6.0, pal["btn_bg"])
                    _draw_chevron(s, prev_x + btn_w / 2.0, btn_y + btn_h / 2.0, -1, pal["muted"], 3.1)
                    s.text(pos_txt, pos_x, btn_y, pos_w + 2, btn_h, pal["bright"], 11.2)
                    _draw_chevron(s, next_x + btn_w / 2.0, btn_y + btn_h / 2.0, 1, pal["muted"], 3.1)
                    self.prev_rect = (prev_x - 2.0, btn_y, btn_w + 2.0, btn_h)
                    self.next_rect = (next_x, btn_y, btn_w + 2.0, btn_h)
                    who = member_label or "任务进度"
                    head_raw = f"{who} · {ratio}"
                    max_title_w = max(0, prev_x - 22.0)
                    head_txt = truncate_to_width(s, head_raw, max_title_w, 12.2)
                    s.text(head_txt, 12, 5.0, max_title_w + 2, 24, pal["muted"], 12.2)
                else:
                    ratio_w = math.ceil(s.measure(ratio, 12.0)) + 2
                    ratio_x = width - 12 - ratio_w
                    title_raw = "任务进度" if not partial else f"步骤 {items[0][0] + 1}–{items[-1][0] + 1}"
                    title = truncate_to_width(s, title_raw, max(0, ratio_x - 22), 12.8)
                    s.text(title, 12, 5.0, max(0, ratio_x - 22), 24, pal["muted"], 12.8)
                    s.text(ratio, ratio_x, 5.5, ratio_w, 23, pal["muted"], 12.0)
                text_w = max(0, width - text_x - 14)
            elif width < 116:
                compact_ratio = ratio.replace(" ", "")
                if width >= 72:
                    tw = math.ceil(s.measure(compact_ratio, 11.5)) + 2
                    x = (width - tw - 14) / 2
                    s.text(compact_ratio, x + 14, 0, tw, height, pal["bright"], 11.5)
                else:
                    x = width / 2
                text_w = 0
            elif has_switcher and width >= 210:
                pos_idx, pos_total = member_pos
                pos_txt = f"{pos_idx}/{pos_total}"
                btn_w, btn_h, btn_y = 14.0, 20.0, 3.0
                pos_w = math.ceil(s.measure(pos_txt, 10.8)) + 2
                next_x = width - 6.0 - btn_w
                pos_x = next_x - pos_w
                prev_x = pos_x - btn_w
                _draw_chevron(s, prev_x + btn_w / 2.0, height / 2.0, -1, pal["muted"], 2.7)
                s.text(pos_txt, pos_x, 0, pos_w + 2, height, pal["bright"], 10.8)
                _draw_chevron(s, next_x + btn_w / 2.0, height / 2.0, 1, pal["muted"], 2.7)
                div_x = prev_x - 4.0
                s.line(div_x, 7.0, div_x, height - 7.0, pal["edge"], 1.0)
                self.prev_rect = (prev_x - 1.0, btn_y, btn_w + 1.0, btn_h)
                self.next_rect = (next_x, btn_y, btn_w + 2.0, btn_h)
                ratio_w = math.ceil(s.measure(ratio, 11.2)) + 3
                ratio_x = div_x - 6.0 - ratio_w
                s.text(ratio, ratio_x, 0, ratio_w, height, pal["muted"], 11.2)
                text_w = max(0, ratio_x - text_x - 10)
            else:
                ratio_w = math.ceil(s.measure(ratio, 11.5)) + 4
                ratio_x = width - 11 - ratio_w
                s.text(ratio, ratio_x, 0, ratio_w, height, pal["muted"], 11.5)
                # Guaranteed 12 logical px gap between truncated label and counter.
                text_w = max(0, ratio_x - text_x - 12)

            for index, state, lines, row_height in items:
                center = y + spacing / 2
                if text_w > 0:
                    for offset, raw_line in enumerate(() if compact and width < 116 else lines):
                        drawn = truncate_to_width(s, raw_line, text_w, size)
                        if drawn:
                            s.text(
                                drawn,
                                text_x,
                                y + offset * line,
                                text_w + 4,
                                spacing,
                                pal["bright"] if state in ("running", "waiting", "blocked") else pal["muted"],
                                size,
                            )
                if state == "completed":
                    s.disc(x, center, 7.2, pal["done"])
                    if index in changed:
                        self.arrivals.append((x, center))
                    else:
                        self.check(x, center, 1.0)
                elif state == "pending":
                    for j in range(10):
                        s.arc(x, center, 6.8, pal["muted"], 1.3, j * 36 - 90, 13.5)
                elif state == "running":
                    self.active = (x, center)
                elif state == "waiting":
                    s.arc(x, center, 6.5, pal["muted"], 1.35, 0, 360)
                    for dx in (-1.8, 1.8):
                        s.line(x + dx, center - 2.2, x + dx, center + 2.2, pal["muted"], 1.55)
                elif state == "blocked":
                    s.arc(x, center, 6.5, pal["warning"], 1.35, 0, 360)
                    s.line(x, center - 2.9, x, center + 0.3, pal["warning"], 1.5)
                    s.disc(x, center + 2.9, 0.9, pal["warning"])
                y += row_height
            self.frame(0.0, 0.0)
        except Exception:
            self.close()
            raise

    def check(self, x: float, y: float, amount: float):
        part = min(1.0, amount * 3.0)
        s = self.surface
        if part > 0:
            s.line(x - 3.0, y, x - 3.0 + 2.1 * part, y + 2.25 * part, self.pal["paper"], 1.65)
        if amount > 1 / 3:
            tail = min(1.0, (amount - 1 / 3) * 1.5)
            s.line(x - 0.9, y + 2.25, x - 0.9 + 4.15 * tail, y + 2.25 - 5.0 * tail, self.pal["paper"], 1.65)

    def frame(self, now: float, age: float):
        s = self.surface
        pal = self.pal
        if self.active:
            x, y = self.active
            s.disc(x, y, 8.2, pal["paper"])
            s.arc(x, y, 6.1, pal["ring_bg"], 1.38, 0, 360)
            s.arc(x, y, 6.1, pal["ring_fg"], 1.48, (now % 0.94) / 0.94 * 360 - 90, 112)
        if self.arrivals:
            amount = 1 - (1 - min(1.0, max(0.0, age / 0.19))) ** 2
            for x, y in self.arrivals:
                s.disc(x, y, 5.8, pal["done"])
                self.check(x, y, amount)
            if amount >= 1.0:
                self.arrivals.clear()
        s.flush()

    def close(self):
        self.surface.close()
