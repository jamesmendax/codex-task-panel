"""Safe installer/uninstaller/controller for Antigravity Task Panel."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from config_paths import (
    ANCHORS_FILE,
    BACKUP_DIR,
    DATA_DIR,
    HOOKS_JSON,
    HOOK_KEY,
    PROBE_REPORT,
    RULE_FILE,
    RULES_DIR,
    STATE_DIR,
)

RULE_BODY = """---
trigger: always_on
---
# 实时任务进度面板规范（默认强制简体中文）

只要涉及工具调用或 2 步及以上的任务，**必须**遵守以下语言与进度规则（**严禁**被内置工具定义里的英文示例带偏；除非用户整句明确用英文提问，否则一律默认简体中文）：

1. **`update_steps`（步骤清单）**：任务开始先发送 3–8 条有序清单；每条 `title` 必须为 **4–12 字简体中文短句**（例如：`排查英文回退原因`、`修改配置并重测`、`输出最终交付`），**禁止**英文标题、英文缩写或技术长句。每次推进状态时同步更新，交付前全部标为 `done`。
2. **`update_focus`（当前焦点）**：必须为 **6–14 字简体中文短语**（例如：`检查展示图与日志`），**禁止**输出英文短语。
3. **`run_command.toolSummary`（命令摘要）**：必须为 **4–10 字简体中文**（例如：`运行单元测试`、`检查仓库状态`），避免兜底显示英文摘要。
4. **`invoke_subagent.Role`（子代理角色）**：默认使用简短中文角色名（例如：`代码排查员`、`文档校对员`）。

纯闲聊问答可跳过 `update_steps`。
"""


def _py_exes():
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return exe, pyw


def build_hook_entry(py_exe: Path, data_dir: Path | None = None) -> dict:
    bridge = SCRIPTS / "hook_bridge.py"
    env_parts = ["AGY_PANEL_AUTOSTART=1"]
    if data_dir is not None:
        env_parts.append(f"AGY_PANEL_DATA={data_dir}")
    env_prefix = "&& ".join(f"set {part}" for part in env_parts)
    # Antigravity runs Windows hooks through cmd /c already; leading `set` prevents outer-quote stripping.
    cmd = f'{env_prefix}&& "{py_exe}" -I -B -S -X utf8 "{bridge}"'
    return {
        "SessionStart": [{"type": "command", "command": cmd, "timeout": 5}],
        "PreInvocation": [{"type": "command", "command": cmd, "timeout": 5}],
        "PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": cmd, "timeout": 5}]}],
        "PostInvocation": [{"type": "command", "command": cmd, "timeout": 5}],
        "Stop": [{"type": "command", "command": cmd, "timeout": 5}],
    }


def merge_hooks(existing: dict, entry: dict) -> dict:
    merged = dict(existing)
    merged[HOOK_KEY] = entry
    return merged


def remove_hooks(existing: dict) -> dict:
    merged = dict(existing)
    merged.pop(HOOK_KEY, None)
    return merged


def _read_hooks() -> dict:
    if not HOOKS_JSON.is_file():
        return {}
    raw = HOOKS_JSON.read_text(encoding="utf-8-sig")
    if not raw.strip():
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {HOOKS_JSON}")
    return data


def _write_json_atomic(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _backup(path: Path, backup_dir: Path | None = None):
    if not path.is_file():
        return None
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    bdir = backup_dir if backup_dir is not None else BACKUP_DIR
    bdir.mkdir(parents=True, exist_ok=True)
    dst = bdir / f"{path.name}.{ts}.bak"
    shutil.copy2(path, dst)
    return dst


def cmd_install(args) -> int:
    py_exe, pyw_exe = _py_exes()
    if os.name != "nt" or sys.maxsize <= 2**32 or not pyw_exe.is_file():
        print("ERROR: 64-bit Windows CPython with pythonw.exe is required.")
        return 1
    try:
        existing = _read_hooks()
    except (OSError, ValueError) as exc:
        print(f"ERROR: Could not parse {HOOKS_JSON}: {exc}")
        return 1
    custom_data = Path(args.data_dir) if args.data_dir else (Path(os.environ["AGY_PANEL_DATA"]) if os.environ.get("AGY_PANEL_DATA") else None)
    entry = build_hook_entry(py_exe, custom_data)
    proposed = merge_hooks(existing, entry)
    rule_up_to_date = (not args.with_rule) or (RULE_FILE.is_file() and RULE_FILE.read_text(encoding="utf-8") == RULE_BODY)
    if existing.get(HOOK_KEY) == entry and rule_up_to_date:
        print("Already installed with identical configuration.")
        return 0
    print(f"Hooks target : {HOOKS_JSON}")
    print(f"Data dir     : {custom_data or DATA_DIR}")
    print(f"Preserved    : {[k for k in existing if k != HOOK_KEY]}")
    print(f"Hook key     : {HOOK_KEY} (SessionStart/PreInvocation/PostToolUse/PostInvocation/Stop; NO PreToolUse)")
    if args.with_rule:
        print(f"Rule target  : {RULE_FILE}")
    if args.dry_run:
        print("\n[dry-run] No files written.")
        print(json.dumps({HOOK_KEY: proposed[HOOK_KEY]}, ensure_ascii=False, indent=2))
        return 0
    target_data = custom_data or DATA_DIR
    target_data.mkdir(parents=True, exist_ok=True)
    (target_data / "state").mkdir(parents=True, exist_ok=True)
    bak = _backup(HOOKS_JSON, target_data / "backups")
    if bak:
        print(f"Backup       : {bak}")
    _write_json_atomic(HOOKS_JSON, proposed)
    if args.with_rule:
        RULES_DIR.mkdir(parents=True, exist_ok=True)
        RULE_FILE.write_text(RULE_BODY, encoding="utf-8")
        print(f"Rule written : {RULE_FILE}")
    print("Install complete. Hooks hot-load automatically in Antigravity.")
    return 0


def cmd_uninstall(args) -> int:
    try:
        existing = _read_hooks()
    except (OSError, ValueError) as exc:
        print(f"ERROR: Could not parse {HOOKS_JSON}: {exc}")
        return 1
    present = HOOK_KEY in existing
    rule_exists = RULE_FILE.is_file()
    if not present and not rule_exists:
        print("Already uninstalled.")
        return 0
    print(f"Hook present : {present} ({HOOKS_JSON})")
    print(f"Rule present : {rule_exists} ({RULE_FILE})")
    if args.dry_run:
        print("[dry-run] No files modified.")
        return 0
    if present:
        bak = _backup(HOOKS_JSON)
        if bak:
            print(f"Backup       : {bak}")
        _write_json_atomic(HOOKS_JSON, remove_hooks(existing))
        print(f"Removed '{HOOK_KEY}' from {HOOKS_JSON}")
    if rule_exists:
        RULE_FILE.unlink()
        print(f"Removed {RULE_FILE}")
    print("Uninstall complete.")
    return 0


def cmd_check(_args) -> int:
    py_exe, pyw_exe = _py_exes()
    print(f"Python       : {py_exe} (64-bit={sys.maxsize > 2**32}, pythonw={pyw_exe.is_file()})")
    print(f"Project root : {ROOT}")
    print(f"Data dir     : {DATA_DIR} (exists={DATA_DIR.is_dir()})")
    print(f"Anchors file : {ANCHORS_FILE} (exists={ANCHORS_FILE.is_file()})")
    print(f"Probe report : {PROBE_REPORT} (exists={PROBE_REPORT.is_file()})")
    try:
        hooks = _read_hooks()
    except (OSError, ValueError) as exc:
        print(f"Hook status  : ERROR ({exc})")
        return 1
    print(f"Hook loaded  : {HOOK_KEY in hooks} (all keys: {list(hooks.keys())})")
    print(f"Rule file    : {RULE_FILE} (exists={RULE_FILE.is_file()})")
    print("Server OK")
    return 0


def cmd_start(_args) -> int:
    _, pyw = _py_exes()
    panel_py = SCRIPTS / "panel.py"
    flags = 0x00000008 | 0x08000000
    subprocess.Popen(
        [str(pyw), "-I", "-B", "-S", "-X", "utf8", str(panel_py)],
        cwd=str(SCRIPTS),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    print("Overlay launch requested.")
    return 0


def cmd_stop(_args) -> int:
    ps = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*antigravity-task-panel*panel.py*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Output ('Stopped PID ' + $_.ProcessId) }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False)
    return 0


def cmd_probe(_args) -> int:
    return subprocess.call([sys.executable, "-I", "-B", "-S", "-X", "utf8", str(SCRIPTS / "probe_agy.py")])


def cmd_demo(_args) -> int:
    return subprocess.call([sys.executable, "-I", "-B", "-S", "-X", "utf8", str(SCRIPTS / "panel.py"), "--demo"])


def main() -> int:
    ap = argparse.ArgumentParser(description="Manage Antigravity Task Panel")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_in = sub.add_parser("install")
    p_in.add_argument("--dry-run", action="store_true")
    p_in.add_argument("--with-rule", action="store_true")
    p_in.add_argument("--data-dir", default=None, help="Optional custom runtime data directory")
    p_in.set_defaults(fn=cmd_install)

    p_un = sub.add_parser("uninstall")
    p_un.add_argument("--dry-run", action="store_true")
    p_un.set_defaults(fn=cmd_uninstall)

    for name, fn in (
        ("check", cmd_check),
        ("probe", cmd_probe),
        ("start", cmd_start),
        ("stop", cmd_stop),
        ("demo", cmd_demo),
    ):
        sp = sub.add_parser(name)
        sp.set_defaults(fn=fn)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
