"""Locate unused space in the desktop summary rail or the composer toolbar."""
from dataclasses import dataclass
import sqlite3
from activity import title_for, window_routes
from accessibility import find_controls, interior


@dataclass(frozen=True)
class Place:
    thread: str
    center: int
    base: int
    width: int
    maximum: int
    scale: float
    waiting: bool
    form: str = "rail"


@dataclass(frozen=True)
class Anchor:
    thread: str
    editor: tuple
    scale: float
    waiting: bool
    stop: bool
    timer: bool


def document_matches(window, controls):
    _, _, x, y, width, height, dpi = window
    docs = [b for k, b, key, _, _ in controls if k == 50030 and key == "RootWebArea"]
    return len(docs) == 1 and docs[0][2]-docs[0][0] >= width*.7 and docs[0][3]-docs[0][1] >= height*.65


def overlaps(box, spot):
    half = spot.width*spot.scale/2
    return (box[2] > spot.center-half and box[0] < spot.center+half and
            box[3] > spot.base-spot.maximum*spot.scale and box[1] < spot.base)


def summary_dock(client, window, thread, controls, hold=False):
    """A verified right summary pane has its own geometry, independent of drafts and send buttons."""
    if not document_matches(window, controls):
        return None
    hwnd, _, x, y, width, height, dpi = window
    scale = dpi / 96
    right = [b for _, b, _, css, role in controls if role == "complementary"
             and "app-shell-left-panel" not in css and b[0] >= x + width*.48
             and b[1] >= y and b[2] <= x+width+1 and b[3] <= y+height+1]
    if len(right) != 1:
        return None
    bounds = right[0]
    items = interior(client, hwnd, "complementary", bounds)
    # Infer zoom from the summary header height, without depending on any composer control.
    sizes = [(b[3]-b[1])/28 for _, b, _, css, role in items
             if role == "group" and "sticky" in css.split() and "h-7" in css.split()]
    if sizes and scale*.75 <= sizes[0] <= scale*1.75:
        scale = round(sizes[0], 3)
    edge = (x, y, bounds[0]-round(6*scale), y+height)
    anchor = Anchor(thread, edge, scale, hold, False, False)
    spot = rail(anchor, bounds, items)
    if spot and any(role in ("menu", "dialog", "alertdialog", "listbox", "tooltip") and overlaps(b, spot)
                    for _, b, _, _, role in controls):
        return None
    return spot


def geometry(window, thread, controls, hold=False):
    _, _, x, y, width, height, dpi = window
    scale = dpi / 96
    docs = [b for k, b, key, _, _ in controls if k == 50030 and key == "RootWebArea"]
    if len(docs) != 1 or docs[0][2]-docs[0][0] < width*.7 or docs[0][3]-docs[0][1] < height*.65:
        return None
    if any(role in ("dialog", "alertdialog", "menu", "listbox") for *_, role in controls):
        return None
    edits = [b for k, b, _, css, role in controls
             if k == 50004 and "ProseMirror" in css.split() and role in ("textbox", "")
             and b[2]-b[0] >= 165*scale and b[3] > y+height*.48
             and b[0] >= x and b[2] <= x+width+2 and b[3] <= y+height+2]
    if len(edits) > 1:
        # A request for input can add a second editor above the real compact composer.
        # Select only a unique bottom field sharing a line with the actual stop button.
        aligned = [edit for edit in edits if edit[3] > y+height*.83 and
                   any(k == 50000 and "size-token-button-composer" in css.split()
                       and edit[2] < box[0] <= edit[2]+105*scale
                       and edit[1] <= (box[1]+box[3])/2 <= edit[3]
                       for k, box, _, css, _ in controls)]
        if len(aligned) != 1 or any(box != aligned[0] and box[3] > aligned[0][1] for box in edits):
            return None
        edits = aligned
    if len(edits) != 1:
        return None
    l, t, r, b = edits[0]
    stops = [box for kind, box, _, css, _ in controls if kind == 50000 and "button-composer" in css
             and r-118*scale <= box[0] <= r+105*scale and t-16*scale <= box[1] <= b+68*scale]
    if len(stops) == 1:
        reported = (stops[0][2] - stops[0][0])/28
        if scale*.72 <= reported <= scale*1.75:
            scale = round(reported, 3)
    timer = any(role == "timer" and t-112*scale < box[1] < t and l < box[0] < r
                for _, box, _, _, role in controls)
    return Anchor(thread, edits[0], scale, hold or not (timer or stops), len(stops) == 1, timer)


def rail(anchor, bounds, elements):
    """An open summary pane is allowed. Files, browsers, editors and auxiliary chats are excluded."""
    l, t, r, b = bounds
    s = anchor.scale
    margin = round(14*s)
    if l < anchor.editor[2]+3*s or not 186*s <= r-l <= 656*s:
        return None
    if not any(k == 50000 and "group/summary-panel-item" in css.split() for k, _, _, css, _ in elements):
        return None
    if not any(role == "group" and "overscroll-contain" in css.split() for _, _, _, css, role in elements):
        return None
    if any(k in (50004, 50030) or role in ("dialog", "menu", "tree", "grid") for k, _, _, _, role in elements):
        return None
    last = t
    for k, box, _, css, role in elements:
        if role == "separator" and box[2] <= l+margin:
            continue
        if role == "group" and css == "contents":
            continue
        if box[0] < r-margin and box[2] > l+margin:
            last = max(last, box[3])
    space = min(548, int((b-last-2*margin-2)/s))
    width = min(448, int((r-l-2*margin-2)/s))
    if width < 156 or space < 66:
        return None
    return Place(anchor.thread, (l+r)//2, b-margin, width, space, s, anchor.waiting)


def toolbar(anchor, group, elements):
    """Find one unoccupied 23-pixel strip between controls, strictly below the edit box."""
    s = anchor.scale
    l, t, r, b = group
    if not any(k == 50004 and box == anchor.editor for k, box, *_ in elements):
        return None
    buttons = [box for k, box, _, css, _ in elements if k == 50000 and "button-composer" in css
               and box[1] >= anchor.editor[3] and box[3] <= b+1 and box[3]-box[1] >= 23*s]
    if len(buttons) < 2:
        return None
    center = max((box[1]+box[3])//2 for box in buttons)
    top, base = center-round(11.5*s), center+round(11.5*s)
    if top < anchor.editor[3]+2*s or base > b:
        return None
    busy = sorted((a, c) for _, (a, y, c, bottom), *_ in elements if bottom > top-1 and y < base+1)
    if len(busy) < 2:
        return None
    gaps = []
    right = l
    for x1, x2 in busy:
        left = max(l, right) + round(9*s)
        edge = min(r, x1) - round(9*s)
        if right > l and edge-left >= 28*s:
            gaps.append((edge-left, left, edge))
        right = max(right, x2)
    if not gaps:
        return None
    span, left, edge = max(gaps)
    # Keep the activity signal visible in a narrow safe gap, without touching either button.
    width = min(346, int(span/s)-1)
    if width < 106:
        width = 74 if width >= 74 else 27
    return Place(anchor.thread, (left+edge)//2, base, width, 23, s, anchor.waiting, "strip")


def available(client, window, anchor, controls):
    if not anchor:
        return None
    hwnd, _, x, y, width, height, _ = window
    l, t, r, b = anchor.editor
    for _, bounds, _, css, role in controls:
        if (role == "complementary" and bounds[0] > r and bounds[2] <= x+width+1
                and bounds[3] <= y+height+1 and "app-shell-left-panel" not in css):
            spot = rail(anchor, bounds, interior(client, hwnd, role, bounds))
            if spot:
                return spot
    groups = find_controls(client, hwnd, [(30101, "group")], limit=512, details=True)
    boxes = [(d-a, (a, v, d, w)) for _, (a, v, d, w), _, _, role in groups
             if role == "group" and x <= a <= l and r <= d <= x+width+1 and v <= t
             and b+23*anchor.scale <= w <= y+height+1 and l-a <= 90*anchor.scale
             and d-r <= 90*anchor.scale and t-v < 260*anchor.scale]
    for _, box in sorted(boxes)[:2]:
        place = toolbar(anchor, box, interior(client, hwnd, "group", box))
        if place and not any(role == "tooltip" and overlaps(rect, place)
                             for _, rect, _, _, role in controls):
            return place
    return None


def markers():
    return ([(30003, 50004), (30005, "Stop"), (30005, "\u505c\u6b62")] +
            [(30101, value) for value in ("timer", "complementary", "dialog", "menu", "alertdialog", "listbox", "tooltip")])


def locate(client, window, threads):
    try:
        routes = window_routes()
        active = [key for key in threads if key in routes]
        if not active:
            return None
        names = {key: title_for(key) for key in routes}
        for thread in active:
            title = names.get(thread)
            if not title or list(names.values()).count(title) != 1:
                continue
            controls = find_controls(client, window[0], [(30005, title)]+markers(), details=True)
            # A sidebar entry alone does not identify the active document. Try every candidate.
            if not document_matches(window, controls):
                continue
            timer = any(role == "timer" for *_, role in controls)
            hold = False
            if not timer:
                pauses = [(30005, text) for text in ("Waiting for approval", "Waiting for input",
                          "Waiting for your response", "Allow once", "Approve", "Request approval", "Reject")]
                actions = find_controls(client, window[0], pauses)
                hold = any(rect[1] >= window[3]+window[5]*.4 and k == 50000 for k, rect, _ in actions)
            dock = summary_dock(client, window, thread, controls, hold)
            if dock:
                return dock
            anchor = geometry(window, thread, controls, hold)
            if anchor and timer and not hold:
                anchor = Anchor(thread, anchor.editor, anchor.scale, False, anchor.stop, True)
            return available(client, window, anchor, [item for item in controls if item[-1] != "complementary"])
    except (OSError, ValueError, sqlite3.Error):
        pass
    return None
