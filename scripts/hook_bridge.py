"""Fast, zero-secret Antigravity hooks.json handler. Writes tiny per-chat state JSON."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from config_paths import OVERLAY_MUTEX, STATE_DIR, SCRIPTS_DIR, WAKE_EVENT
from transcript_state import SAFE_TOOL_LABEL, VALID_ID, clean_tool_hint, safe_text


def _cleanup_stale_tmp(state_dir: Path, now: float):
    try:
        for tmp in state_dir.glob(".*.tmp"):
            try:
                if now - tmp.stat().st_mtime > 60.0:
                    tmp.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass


def _signal_overlay_wake():
    """Wake the running overlay immediately via a Win32 auto-reset event (0 ms IPC latency)."""
    if os.name != "nt":
        return
    try:
        import ctypes as c
        kernel = c.WinDLL("kernel32", use_last_error=True)
        h = kernel.OpenEventW(0x0002, False, WAKE_EVENT)  # EVENT_MODIFY_STATE
        if h:
            try:
                kernel.SetEvent(h)
            finally:
                kernel.CloseHandle(h)
    except Exception:
        pass


def _ensure_overlay_running():
    """Spawn the single lightweight pythonw.exe overlay if enabled and not already running."""
    if os.environ.get("AGY_PANEL_AUTOSTART") != "1":
        return
    if os.name != "nt":
        return
    try:
        import ctypes as c
        kernel = c.WinDLL("kernel32", use_last_error=True)
        h = kernel.OpenMutexW(0x00100000, False, OVERLAY_MUTEX)
        if h:
            kernel.CloseHandle(h)
            return
        pyw = Path(sys.executable).with_name("pythonw.exe")
        if not pyw.is_file():
            return
        panel_py = SCRIPTS_DIR / "panel.py"
        if not panel_py.is_file():
            return
        flags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
        subprocess.Popen(
            [str(pyw), "-I", "-B", "-S", "-X", "utf8", str(panel_py)],
            cwd=str(SCRIPTS_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
    except Exception:
        pass


def process_payload(payload: dict, state_dir: Path = STATE_DIR, now: float | None = None) -> dict | None:
    """Update per-conversation state file from one Antigravity hook event."""
    now = time.time() if now is None else now
    if not isinstance(payload, dict):
        return None
    cid = str(payload.get("conversationId") or "").lower()
    if not VALID_ID.fullmatch(cid):
        return None
    event = str(payload.get("hookEventName") or "")
    transcript_path = str(payload.get("transcriptPath") or "")

    state_dir.mkdir(parents=True, exist_ok=True)
    target = state_dir / f"{cid}.json"
    existing = {}
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}

    status = existing.get("status") or "running"
    done_at = existing.get("doneAt")
    tool_hint = existing.get("toolHint") or ""

    if event in ("SessionStart", "PreInvocation"):
        status = "running"
        done_at = None
    elif event == "PostToolUse":
        tc = payload.get("toolCall") or {}
        tname = str(tc.get("name") or "")
        err = payload.get("error")
        status = "error" if err else "running"
        done_at = None
        if tname and tname not in ("update_steps", "update_focus"):
            base = SAFE_TOOL_LABEL.get(tname, "执行工具")
            hint = clean_tool_hint(tname, tc.get("args") or {})
            tool_hint = f"{base} · {hint}" if hint else base
    elif event == "PostInvocation":
        status = "running"
        done_at = None
    elif event == "Stop":
        reason = str(payload.get("terminationReason") or "")
        if reason == "ERROR":
            status = "error"
            done_at = None
        else:
            status = "done"
            done_at = now

    first_seen = float(existing.get("firstSeenTs") or now)
    record = {
        "conversationId": cid,
        "event": event,
        "ts": now,
        "firstSeenTs": first_seen,
        "status": status,
        "doneAt": done_at,
        "transcriptPath": transcript_path or existing.get("transcriptPath") or "",
        "toolHint": tool_hint,
    }
    tmp = state_dir / f".{cid}.{os.getpid()}.{time.monotonic_ns() & 0xFFFFF}.tmp"
    try:
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _cleanup_stale_tmp(state_dir, now)
    return record


def main() -> int:
    try:
        raw = sys.stdin.read().lstrip("\ufeff")
        if raw.strip():
            payload = json.loads(raw)
            process_payload(payload)
            _signal_overlay_wake()
            if payload.get("hookEventName") in ("SessionStart", "PreInvocation", "PostToolUse"):
                _ensure_overlay_running()
    except Exception:
        # Never block or break the Antigravity agent loop.
        pass
    sys.stdout.write("{}\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
