"""Read-only UI Automation probe for calibrating Antigravity Task Panel anchors on the live desktop."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from agy_window import desktop_windows, get_foreground, window_title
from accessibility import automation, snapshot_chrome
from config_paths import DATA_DIR, PROBE_REPORT


def run_probe(save_path: Path = PROBE_REPORT) -> dict:
    wins = desktop_windows()
    fg = get_foreground()
    report = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "foreground_hwnd": fg,
        "windows": [],
    }
    if not wins:
        report["note"] = (
            "No visible Antigravity desktop window found from this terminal context. "
            "Run this probe from a normal interactive Windows desktop terminal while Antigravity is open."
        )
    else:
        with automation() as client:
            for win in wins:
                hwnd, pid, wx, wy, ww, wh, dpi = win
                nodes, stats = snapshot_chrome(client, hwnd, max_nodes=800)
                report["windows"].append({
                    "hwnd": hwnd,
                    "pid": pid,
                    "is_foreground": hwnd == fg,
                    "title": window_title(hwnd)[:100],
                    "rect": [wx, wy, ww, wh],
                    "dpi": dpi,
                    "scale": round(dpi / 96.0, 3),
                    "node_count": len(nodes),
                    "stats": stats,
                    "nodes": nodes,
                })
    save_path.parent.mkdir(parents=True, exist_ok=True)
    save_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    report = run_probe()
    print(f"Probe saved to: {PROBE_REPORT}")
    print(f"Foreground hwnd: {report['foreground_hwnd']}")
    print(f"Antigravity windows found: {len(report['windows'])}")
    if report.get("note"):
        print("NOTE:", report["note"])
        return 1
    for winfo in report["windows"]:
        print(f"\nWindow pid={winfo['pid']} rect={winfo['rect']} dpi={winfo['dpi']} fg={winfo['is_foreground']} nodes={winfo['node_count']} stats={winfo.get('stats')}")
        print(f"  title: {winfo['title']!r}")
        _, _, ww, wh = winfo["rect"]
        scale = winfo["scale"]
        # Print key landmarks: edit boxes, complementary panes, tabs, bottom buttons
        edits = [n for n in winfo["nodes"] if n["kind"] == 50004 or n["role"] == "textbox"]
        panes = [n for n in winfo["nodes"] if n["role"] in ("complementary", "region", "tablist", "toolbar")]
        bottom_btns = [
            n for n in winfo["nodes"]
            if (n["kind"] == 50000 or n["role"] == "button") and n["rel"][1] >= wh * 0.72
        ]
        print(f"  edits ({len(edits)}):")
        for e in edits[:8]:
            print(f"    role={e['role']!r} cls={e['class'][:50]!r} id={e['auto_id']!r} rel={e['rel']} size={e['size']}")
        print(f"  landmarks ({len(panes)}):")
        for p in panes[:12]:
            print(f"    role={p['role']!r} cls={p['class'][:50]!r} name={p['name']!r} rel={p['rel']} size={p['size']}")
        print(f"  bottom buttons ({len(bottom_btns)}):")
        for b in sorted(bottom_btns, key=lambda x: (x["rel"][1], x["rel"][0]))[:20]:
            print(f"    name={b['name']!r} cls={b['class'][:40]!r} rel={b['rel']} size={b['size']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
