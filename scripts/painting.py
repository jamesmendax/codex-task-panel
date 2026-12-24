"""DPI-aware native drawing for a quiet, noninteractive progress panel."""
import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
import math
import threading
from codex_window import api, pointer, integer, uint, dword, ref

gdiplus = c.WinDLL("gdiplus", use_last_error=True)
gdi = c.WinDLL("gdi32", use_last_error=True)
real = c.c_float
word = w.WORD
alpha = c.c_ubyte


class BitmapInfo(c.Structure):
    _fields_ = [
        ("size", dword), ("width", w.LONG), ("height", w.LONG),
        ("planes", word), ("bits", word), ("compression", dword),
        ("image_size", dword), ("xppm", w.LONG), ("yppm", w.LONG),
        ("colors", dword), ("important", dword)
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
        raise OSError("GDI+ " + name + " failed with status " + str(result))


def new(name, types, *arguments):
    value = pointer()
    call(name, types + (pointer,), *arguments, ref(value))
    return value


def destroy(name, value):
    if value:
        operation(name, (pointer,))(value)


class Surface:
    """The same premultiplied 32-bit pixels are used by GDI+ and the layered HWND."""

    def __init__(self, width, height, scale):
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
            self.image = new("CreateBitmapFromScan0", (integer, integer, integer, integer, pointer),
                             width, height, width * 4, 0xE200B, self.bits)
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

    def brush(self, color):
        if color not in self.brushes:
            self.brushes[color] = new("CreateSolidFill", (uint,), color)
        return self.brushes[color]

    def pen(self, color, width):
        key = color, width
        if key not in self.pens:
            pen = new("CreatePen1", (uint, real, integer), color, width, 0)
            self.pens[key] = pen
            call("SetPenLineCap197819", (pointer, integer, integer, integer), pen, 2, 2, 2)
            call("SetPenLineJoin", (pointer, integer), pen, 2)
        return self.pens[key]

    def font(self, size, wide):
        key = size, wide
        if key not in self.fonts:
            for family in (("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI") if wide else ("Segoe UI", "Arial")):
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

    def text(self, text, x, y, width, height, color, size):
        font = self.font(size, any(ord(char) > 0x2ff for char in text))
        bounds = Rectangle(x, y, width, height)
        call("DrawString", (pointer, w.LPCWSTR, integer, pointer, pointer, pointer, pointer),
             self.graphics, text, -1, font, ref(bounds), self.format, self.brush(color))

    def measure(self, text, size):
        font = self.font(size, any(ord(char) > 0x2ff for char in text))
        bounds, result = Rectangle(0, 0, 8192, 128), Rectangle()
        call("MeasureString", (pointer, w.LPCWSTR, integer, pointer, pointer, pointer, pointer, pointer, pointer),
             self.graphics, text, -1, font, ref(bounds), self.format, ref(result), None, None)
        return result.width

    def rounded(self, x, y, width, height, radius, color, edge=None):
        edge_path = new("CreatePath", (integer,), 0)
        try:
            d = radius * 2
            for a, b, angle in ((x, y, 180), (x + width - d, y, 270),
                                (x + width - d, y + height - d, 0), (x, y + height - d, 90)):
                call("AddPathArc", (pointer,) + (real,) * 6, edge_path, a, b, d, d, angle, 90)
            call("ClosePathFigure", (pointer,), edge_path)
            call("FillPath", (pointer, pointer, pointer), self.graphics, self.brush(color), edge_path)
            if edge is not None:
                call("DrawPath", (pointer, pointer, pointer), self.graphics, self.pen(edge, 1), edge_path)
        finally:
            destroy("DeletePath", edge_path)

    def disc(self, x, y, radius, color):
        call("FillEllipse", (pointer, pointer) + (real,) * 4, self.graphics,
             self.brush(color), x - radius, y - radius, radius * 2, radius * 2)

    def arc(self, x, y, radius, color, width, start_angle, angle):
        call("DrawArc", (pointer, pointer) + (real,) * 6, self.graphics, self.pen(color, width),
             x - radius, y - radius, radius * 2, radius * 2, start_angle, angle)

    def line(self, x, y, x2, y2, color, width=1.45):
        call("DrawLine", (pointer, pointer) + (real,) * 4, self.graphics, self.pen(color, width), x, y, x2, y2)

    def flush(self):
        call("Flush", (pointer, integer), self.graphics, 1)


PAPER = 0xFF1D1D1D
EDGE = 0xFF303030
MUTED = 0xFFA7A7A7
BRIGHT = 0xFFF3F3F3
WARNING = 0xFFE9AE73
PAD = 0


def wrap(surface, text, width, size):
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
    if cut < 0 or ord(text[low-1]) > 0x300:
        cut = low
    if cut > 1 and text[cut:cut+1] in ",.!?)，。！？）、：":
        cut -= 1
    while cut > 1 and text[cut-1] in " ([（【《“":
        cut -= 1
    if cut > 2 and len(text) - cut == 1:
        cut -= 1
    return text[:cut].strip(), text[cut:].strip()


def layout(rows, width, maximum, scale):
    """Fit the whole list when possible. Keep the current task in view if room runs out."""
    probe = Surface(8, 8, scale)
    try:
        for size, spacing, line, split in [(13.5, 27, 18, True), (13, 24, 18, True),
                                           (12.5, 22, 17, False), (12.5, 21, 17, False),
                                           (12, 20, 16, False)]:
            items = []
            for index, (label, state) in enumerate(rows):
                lines = wrap(probe, label, width - 46, size) if split else (label,)
                items.append((index, state, lines, spacing + line * (len(lines)-1)))
            height = sum(item[-1] for item in items) + 42
            if height <= maximum:
                return items, height, size, spacing, line, False
        active = next((i for i, (_, state) in enumerate(rows) if state in ("running", "waiting", "blocked")), len(rows)-1)
        count = max(1, (int(maximum) - 42) // spacing)
        begin = max(0, min(active-count//2, len(rows)-count))
        items = items[begin:begin+count]
        return items, 42+len(items)*spacing, size, spacing, line, True
    finally:
        probe.close()


class Drawing:
    def __init__(self, rows, width, maximum, scale, changed=(), form="rail"):
        compact = form == "strip"
        if compact:
            index = next((i for i, (_, tag) in enumerate(rows) if tag in ("running", "waiting", "blocked")), len(rows)-1)
            label, state = rows[index]
            items = [(index, state, (label,), 23)]
            height, size, spacing, line, partial = 23, 12, 23, 17, True
        else:
            items, height, size, spacing, line, partial = layout(rows, width, maximum, scale)
        self.width, self.height = width, height
        self.surface = s = Surface(math.ceil(width*scale), math.ceil(height*scale), scale)
        self.active = None
        self.arrivals = []
        try:
            count = sum(1 for _, tag in rows if tag == "completed")
            ratio = f"{count} / {len(rows)}"
            inset = 1
            s.rounded(inset, inset, width-2, height-2, 10 if compact else 12, PAPER, EDGE)
            y, x = (0, 13.5) if compact else (32, 19.5)
            space = 0
            if not compact:
                title = "Task progress" if not partial else f"Steps {items[0][0]+1}–{items[-1][0]+1}"
                s.text(title, 10, 4.5, width-70, 25, MUTED, 12.8)
                space = math.ceil(s.measure(ratio, 12))+2
                s.text(ratio, width-11-space, 5, space, 24, MUTED, 12)
                space = 0
            elif width < 106:
                # An exact counter and the current state fit even when a label would be clipped.
                if width >= 74:
                    compact_ratio = f"{count}/{len(rows)}"
                    text_width = math.ceil(s.measure(compact_ratio, 11.5))+2
                    x = (width-text_width-13)/2
                    s.text(compact_ratio, x+13, 0, text_width, height, BRIGHT, 11.5)
                else:
                    x = width/2
            elif len(rows) > 1 and width >= 175:
                space = math.ceil(s.measure(ratio, 11.5))+6
                s.text(ratio, width-6-space, 0, space, height, MUTED, 11.5)
            for index, state, lines, row_height in items:
                center = y + spacing/2
                for offset, text in enumerate(() if compact and width < 106 else lines):
                    s.text(text, x+12.5, y+offset*line, width-x-21-space, spacing,
                           BRIGHT if state in ("running", "waiting", "blocked") else MUTED, size)
                if state == "completed":
                    s.disc(x, center, 7.35, MUTED)
                    if index in changed:
                        self.arrivals.append((x, center))
                    else:
                        self.check(x, center, 1)
                elif state == "pending":
                    for j in range(10):
                        s.arc(x, center, 6.92, MUTED, 1.35, j*36-90, 13.5)
                elif state == "running":
                    self.active = (x, center)
                elif state == "waiting":
                    s.arc(x, center, 6.6, MUTED, 1.35, 0, 360)
                    for dx in (-1.8, 1.8):
                        s.line(x+dx, center-2.2, x+dx, center+2.2, MUTED, 1.55)
                elif state == "blocked":
                    s.arc(x, center, 6.6, WARNING, 1.35, 0, 360)
                    s.line(x, center-3, x, center+.3, WARNING, 1.5)
                    s.disc(x, center+3, .92, WARNING)
                y += row_height
            self.frame(0, 0)
        except Exception:
            self.close()
            raise

    def check(self, x, y, amount):
        part = min(1.0, amount * 3)
        s = self.surface
        if part > 0:
            s.line(x-3.1, y, x-3.1+2.15*part, y+2.3*part, PAPER, 1.65)
        if amount > 1/3:
            tail = min(1.0, (amount - 1/3)*1.5)
            s.line(x-.95, y+2.3, x-.95+4.25*tail, y+2.3-5.12*tail, PAPER, 1.65)

    def frame(self, now, age):
        s = self.surface
        if self.active:
            x, y = self.active
            s.disc(x, y, 8.4, PAPER)
            s.arc(x, y, 6.15, 0xFF5E5E5E, 1.38, 0, 360)
            s.arc(x, y, 6.15, 0xFFE8E8E8, 1.48, (now % .94) / .94 * 360 - 90, 112)
        if self.arrivals:
            amount = 1 - (1 - min(1, max(0, age/.19)))**2
            for x, y in self.arrivals:
                s.disc(x, y, 5.82, MUTED)
                self.check(x, y, amount)
            if amount >= 1:
                self.arrivals.clear()
        s.flush()

    def close(self):
        self.surface.close()
