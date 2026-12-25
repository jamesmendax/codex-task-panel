"""Anchor-driven placement for Antigravity Task Panel (right pane card or composer toolbar pill)."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from accessibility import find_controls, interior
from config_paths import ANCHORS_FILE


@dataclass(frozen=True)
class Place:
    thread: str
    center: int
    base: int
    width: int
    maximum: int
    scale: float
    form: str = "rail"  # "rail" or "strip"
    anchor_top: bool = False  # True -> base is the TOP pixel y (hang below Overview card)


DEFAULT_ANCHORS = {
    "mode": "auto",  # "auto" | "strip_only" | "rail_only" | "corner"
    "theme": "auto",  # "auto" | "dark" | "light"
    "allow_corner_fallback": False,
    "right_pane_role": "complementary",
    "right_pane_exclude_class_substrings": ["left-sidebar", "left-panel", "activitybar"],
    "overview_gap": 12,
    "overview_labels": ["Overview", "Review", "Files", "Browser", "Terminal", "Plugins", "Background Tasks", "Uploads", "Artifacts"],
    "composer_control_types": [50003, 50004],  # Antigravity uses 50003 (combobox); keep 50004 (edit) fallback
    "composer_class_substrings": ["rounded-md", "cursor-text"],
    "toolbar_button_class_substrings": [],
    "toolbar_row_height_min": 20,
    "toolbar_gap_min": 28,
    "toolbar_gap_margin": 8,
    "toolbar_max_width": 380,
    "rail_margin": 14,
    "rail_min_width": 160,
    "rail_min_height": 70,
    "corner_width": 300,
    "corner_margin_right": 18,
    "corner_margin_bottom": 18,
    "corner_max_height": 340,
}


def load_anchors(path: Path = ANCHORS_FILE) -> dict:
    cfg = dict(DEFAULT_ANCHORS)
    if path.is_file():
        try:
            user = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(user, dict):
                cfg.update(user)
        except (OSError, ValueError):
            pass
    return cfg


def overlaps(box, spot: Place) -> bool:
    half = spot.width * spot.scale / 2
    if spot.anchor_top:
        top, bot = spot.base, spot.base + spot.maximum * spot.scale
    else:
        top, bot = spot.base - spot.maximum * spot.scale, spot.base
    return box[2] > spot.center - half and box[0] < spot.center + half and box[3] > top and box[1] < bot


def pick_gap(left_bound: int, right_bound: int, busy_spans: list[tuple[int, int]], scale: float, margin: int = 8, min_gap: int = 28):
    """Find the widest unoccupied horizontal span between busy controls in a toolbar row."""
    if len(busy_spans) < 2:
        return None
    spans = sorted(busy_spans)
    gaps = []
    cur_right = left_bound
    for x1, x2 in spans:
        if cur_right > left_bound:
            g_left = max(left_bound, cur_right) + round(margin * scale)
            g_right = min(right_bound, x1) - round(margin * scale)
            if g_right - g_left >= min_gap * scale:
                gaps.append((g_right - g_left, g_left, g_right))
        cur_right = max(cur_right, x2)
    if not gaps:
        return None
    return max(gaps)


def _strip_from_buttons(thread: str, editor_box, row_left: int, row_right: int, row_bottom: int, buttons, scale: float, cfg: dict) -> Place | None:
    if len(buttons) < 2:
        return None
    center_y = max((b[1] + b[3]) // 2 for b in buttons)
    top = center_y - round(13 * scale)
    base = center_y + round(13 * scale)
    if top < editor_box[3] - round(2 * scale) or base > row_bottom + round(4 * scale):
        return None
    busy = [(b[0], b[2]) for b in buttons if b[3] > top - 1 and b[1] < base + 1]
    gap = pick_gap(row_left, row_right, busy, scale, cfg["toolbar_gap_margin"], cfg["toolbar_gap_min"])
    if not gap:
        return None
    span, left, right = gap
    max_w = int(cfg.get("toolbar_max_width", 380))
    width = min(max_w, int(span / scale) - 1)
    if width < 108:
        width = 74 if width >= 74 else 28
    # Pill height bumped to 26 logical px to balance cleanly with Antigravity's toolbar pills.
    return Place(thread, (left + right) // 2, base, width, 26, scale, "strip")


def _find_rail(client, window, thread: str, editor_box, controls, scale: float, cfg: dict) -> Place | None:
    hwnd, _, wx, wy, ww, wh, _ = window
    margin = round(cfg["rail_margin"] * scale)
    excludes = tuple(s.lower() for s in cfg.get("right_pane_exclude_class_substrings") or ())
    role = cfg.get("right_pane_role") or "complementary"
    candidates = [
        item[1] for item in controls
        if item[4] == role
        and not any(ex in (item[3] or "").lower() for ex in excludes)
        and item[1][0] >= wx + ww * 0.50
        and (editor_box is None or item[1][0] >= editor_box[2] - 2 * scale)
        and item[1][2] <= wx + ww + 2
        and item[1][3] <= wy + wh + 2
        and 180 * scale <= (item[1][2] - item[1][0]) <= 680 * scale
    ]
    if len(candidates) != 1:
        return None
    bounds = candidates[0]
    items = interior(client, hwnd, role, bounds)
    if any(item[0] in (50004, 50030) or item[4] in ("dialog", "menu") for item in items):
        return None
    last_y = bounds[1]
    for item in items:
        b, r = item[1], item[4]
        if r == "separator" and b[2] <= bounds[0] + margin:
            continue
        if b[0] < bounds[2] - margin and b[2] > bounds[0] + margin:
            last_y = max(last_y, b[3])
    free_h = min(520, int((bounds[3] - last_y - 2 * margin) / scale))
    card_w = min(420, int((bounds[2] - bounds[0] - 2 * margin) / scale))
    if card_w < cfg["rail_min_width"] or free_h < cfg["rail_min_height"]:
        return None
    spot = Place(thread, (bounds[0] + bounds[2]) // 2, bounds[3] - margin, card_w, free_h, scale, "rail")
    if any(item[4] in ("menu", "dialog", "alertdialog", "listbox", "tooltip") and overlaps(item[1], spot) for item in controls):
        return None
    return spot


def _find_composer_strip(window, thread: str, controls, scale: float, cfg: dict) -> Place | None:
    _, _, wx, wy, ww, wh, _ = window
    cls_hints = tuple(s.lower() for s in cfg.get("composer_class_substrings") or ())
    edit_kinds = set(cfg.get("composer_control_types") or [50003, 50004])
    edits = [
        item[1] for item in controls
        if item[0] in edit_kinds
        and item[4] in ("combobox", "textbox", "")
        and (item[1][2] - item[1][0]) >= 160 * scale
        and item[1][3] > wy + wh * 0.55
        and item[1][0] >= wx and item[1][2] <= wx + ww + 2 and item[1][3] <= wy + wh + 2
        and (not cls_hints or any(h in (item[3] or "").lower() for h in cls_hints))
    ]
    if len(edits) > 1 and cls_hints:
        # Fallback: pick the bottom-most unique full-width composer box if hints matched multiple.
        edits = [max(edits, key=lambda box: (box[3], box[2] - box[0]))]
    if len(edits) != 1:
        return None
    el, et, er, eb = edits[0]
    btn_hints = tuple(s.lower() for s in cfg.get("toolbar_button_class_substrings") or ())
    min_h = cfg["toolbar_row_height_min"] * scale
    buttons = [
        item[1] for item in controls
        if (item[0] == 50000 or item[4] == "button")
        and item[1][0] >= el - 80 * scale and item[1][2] <= er + 80 * scale
        and eb - 4 * scale <= item[1][1] <= eb + 24 * scale
        and item[1][3] <= wy + wh + 2
        and (item[1][3] - item[1][1]) >= min_h
        and (not btn_hints or any(h in (item[3] or "").lower() for h in btn_hints))
    ]
    row_left = max(wx, el - round(24 * scale))
    row_right = min(wx + ww, er + round(24 * scale))
    row_bottom = min(wy + wh, max((b[3] for b in buttons), default=eb) + round(6 * scale))
    return _strip_from_buttons(thread, edits[0], row_left, row_right, row_bottom, buttons, scale, cfg)


def corner_place(window, thread: str, cfg: dict) -> Place:
    _, _, wx, wy, ww, wh, dpi = window
    scale = dpi / 96.0
    width = min(int(cfg["corner_width"]), max(160, int(ww / scale) - 36))
    margin_r = round(cfg["corner_margin_right"] * scale)
    margin_b = round(cfg["corner_margin_bottom"] * scale)
    center = wx + ww - margin_r - round(width * scale / 2)
    base = wy + wh - margin_b
    max_h = min(int(cfg["corner_max_height"]), max(80, int(wh / scale) - 80))
    return Place(thread, center, base, width, max_h, scale, "rail")


def _is_overview_identity(item) -> bool:
    """True for Antigravity 2.0's floating Overview popover regardless of animation/bounds."""
    cls, role = item[3], item[4]
    nm = ((item[5] if len(item) > 5 else "") or "").strip().lower()
    return role == "dialog" and (nm == "overview" or "animate-overview-panel" in (cls or "").lower())


def _is_overview_dialog(item, window, scale: float) -> bool:
    """True when Antigravity 2.0's floating Overview panel fits safe top-right rail bounds."""
    if not _is_overview_identity(item):
        return False
    b = item[1]
    _, _, wx, wy, ww, wh, _ = window
    w, h = b[2] - b[0], b[3] - b[1]
    return (
        b[0] >= wx + ww * 0.55
        and b[2] <= wx + ww + 2
        and wy + 20 * scale <= b[1] <= wy + wh * 0.35
        and 160 * scale <= w <= 560 * scale
        and 60 * scale <= h <= wh * 0.85
    )


def _find_overview_rail(window, thread: str, controls, scale: float, cfg: dict, editor_box=None) -> Place | None:
    """Dock the full checklist card plumb-aligned directly below Antigravity 2.0's right Overview card."""
    _, _, wx, wy, ww, wh, _ = window
    labels = {s.lower() for s in (cfg.get("overview_labels") or DEFAULT_ANCHORS["overview_labels"])}
    # If an Artifact / Preview / WebView document is open in the right pane, never cover it.
    has_right_doc = any(
        item[0] == 50030
        and item[1][0] >= wx + ww * 0.50
        and (item[1][2] - item[1][0]) < ww * 0.65
        and (item[1][3] - item[1][1]) >= 160 * scale
        for item in controls
    )
    if has_right_doc:
        return None

    ov_dialogs = [item for item in controls if _is_overview_dialog(item, window, scale)]
    if len(ov_dialogs) == 1:
        card_left, _, card_right, card_bottom = ov_dialogs[0][1]
    elif any(_is_overview_identity(item) for item in controls):
        # Floating Overview exists but is mid-animation / narrow / too tall: degrade cleanly to strip.
        return None
    else:
        # 1. Anchor strictly on the unique top-right "Overview" header itself (immune to chat buttons like [Review]).
        overviews = [
            item[1] for item in controls
            if not _is_overview_identity(item)
            and ((item[5] if len(item) > 5 else "") or "").strip().lower() == "overview"
            and item[1][0] >= wx + ww * 0.72
            and item[1][2] <= wx + ww + 2
            and wy + 24 * scale <= item[1][1] <= wy + wh * 0.28
        ]
        if len(overviews) != 1:
            return None
        ov = overviews[0]

        # 2. Only accept Overview section items aligned within the same narrow right column.
        hits = []
        for item in controls:
            k, b = item[0], item[1]
            nm = ((item[5] if len(item) > 5 else "") or "").strip().lower()
            if not nm:
                continue
            if b[0] < ov[0] - 28 * scale or b[0] > ov[0] + 64 * scale or b[2] > wx + ww + 2:
                continue
            if b[1] < ov[1] - 4 * scale or b[1] > min(wy + wh * 0.72, ov[1] + 580 * scale):
                continue
            if nm in labels or any(nm.startswith(lbl + " ") for lbl in labels):
                hits.append((k, b, nm))
        if len(hits) < 2:
            return None

        hits_bottom = max(b[3] for _, b, _ in hits)

        # 3. Prefer the exact enclosing rounded Overview card Group (50026) for 1:1 left/right/bottom alignment.
        card_containers = [
            item[1] for item in controls
            if item[0] == 50026
            and item[1][0] >= wx + ww * 0.70
            and item[1][0] <= ov[0] + 2 * scale
            and item[1][2] >= max(b[2] for _, b, _ in hits) - 2 * scale
            and item[1][2] <= wx + ww + 2
            and item[1][1] <= ov[1] + 2 * scale
            and item[1][3] >= hits_bottom - 2 * scale
            and 160 * scale <= (item[1][2] - item[1][0]) <= 520 * scale
            and (item[1][3] - item[1][1]) <= wh * 0.62
            and (item[1][3] - item[1][1]) >= 90 * scale
        ]
        if card_containers:
            # Tightest enclosing card box = exact Overview rounded rectangle.
            card_left, _, card_right, card_bottom = min(
                card_containers, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])
            )
        else:
            col_buttons = [
                item[1] for item in controls
                if item[0] == 50000
                and ov[0] - 28 * scale <= item[1][0] <= ov[0] + 16 * scale
                and item[1][2] <= wx + ww + 2
                and 140 * scale <= (item[1][2] - item[1][0]) <= 500 * scale
                and (item[1][3] - item[1][1]) <= 64 * scale
                and ov[1] - 12 * scale <= item[1][1] <= wy + wh - 40 * scale
            ]
            if not col_buttons:
                return None
            pad_x = round(8 * scale)
            card_left = min(b[0] for b in col_buttons) - pad_x
            card_right = max(b[2] for b in col_buttons) + pad_x
            card_bottom = hits_bottom
            for b in sorted(col_buttons, key=lambda x: x[1]):
                if b[1] >= ov[1] and b[1] <= card_bottom + 72 * scale:
                    card_bottom = max(card_bottom, b[3])
            card_bottom += round(8 * scale)

    gap = round(cfg.get("overview_gap", 12) * scale)
    card_top = card_bottom + gap
    bottom_limit = wy + wh - 24 * scale
    if editor_box is not None and editor_box[2] > card_left and editor_box[0] < card_right and editor_box[1] > card_top:
        bottom_limit = min(bottom_limit, editor_box[1] - 12 * scale)
    free_h = int((bottom_limit - card_top) / scale)
    card_w = max(cfg["rail_min_width"], min(440, int(round((card_right - card_left) / scale))))
    if free_h < 100 or (card_right - card_left) < cfg["rail_min_width"] * scale:
        return None
    center_x = (card_left + card_right) // 2
    max_h = min(460, free_h)
    spot = Place(thread, center_x, card_top, card_w, max_h, scale, "rail", anchor_top=True)
    if any(
        item[4] in ("menu", "dialog", "alertdialog", "listbox", "tooltip")
        and not _is_overview_identity(item)
        and overlaps(item[1], spot)
        for item in controls
    ):
        return None
    return spot


def locate(client, window, thread: str, cfg: dict | None = None) -> Place | None:
    """Locate the best safe overlay slot inside the foreground Antigravity window."""
    cfg = cfg if cfg is not None else load_anchors()
    mode = cfg.get("mode", "auto")
    if mode == "corner":
        return corner_place(window, thread, cfg)

    hwnd, _, _, _, _, _, dpi = window
    scale = dpi / 96.0
    edit_kinds = list(cfg.get("composer_control_types") or [50003, 50004])
    filters = (
        [(30003, k) for k in edit_kinds]
        + [(30003, 50000), (30003, 50030)]
        + [(30101, r) for r in (cfg.get("right_pane_role") or "complementary", "dialog", "alertdialog", "menu", "listbox", "tooltip")]
    )
    if mode in ("auto", "rail_only"):
        # Merge Overview labels and Group containers (50026) into ONE FindAllBuildCache round-trip.
        label_filters = [(30005, lbl) for lbl in (cfg.get("overview_labels") or DEFAULT_ANCHORS["overview_labels"])]
        filters.extend(label_filters)
        filters.append((30003, 50026))
    controls = find_controls(client, hwnd, filters, limit=768, details=True, include_name=True)
    if any(
        item[4] in ("dialog", "alertdialog", "menu", "listbox")
        and not _is_overview_identity(item)
        for item in controls
    ):
        return None

    # Find unique composer edit box if present (helps bound right pane check).
    _, _, wx, wy, ww, wh, _ = window
    cls_hints = tuple(s.lower() for s in cfg.get("composer_class_substrings") or ())
    raw_edits = [
        item for item in controls
        if item[0] in edit_kinds and item[4] in ("combobox", "textbox", "") and (item[1][2] - item[1][0]) >= 160 * scale and item[1][3] > wy + wh * 0.55
    ]
    if len(raw_edits) > 1 and cls_hints:
        hinted = [item for item in raw_edits if any(h in (item[3] or "").lower() for h in cls_hints)]
        if hinted:
            raw_edits = hinted
    editor_box = raw_edits[0][1] if len(raw_edits) == 1 else None

    if mode in ("auto", "rail_only"):
        overview_spot = _find_overview_rail(window, thread, controls, scale, cfg, editor_box)
        if overview_spot:
            return overview_spot
        rail_spot = _find_rail(client, window, thread, editor_box, controls, scale, cfg)
        if rail_spot:
            return rail_spot

    if mode in ("auto", "strip_only"):
        strip_spot = _find_composer_strip(window, thread, controls, scale, cfg)
        if strip_spot:
            return strip_spot

    if cfg.get("allow_corner_fallback"):
        return corner_place(window, thread, cfg)
    return None
