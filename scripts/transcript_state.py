"""Parse Antigravity hooks state and transcript.jsonl into compact task progress rows."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import time
import unicodedata

from config_paths import EXPIRE, FINISH_HOLD, STALE, STATE_DIR

VALID_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
STEP_MAP = {
    "pending": "pending",
    "in_progress": "running",
    "done": "completed",
    "completed": "completed",
    "skipped": "completed",
    "failed": "blocked",
    "waiting": "waiting",
    "blocked": "blocked",
}
SAFE_TOOL_LABEL = {
    "read_file": "读取文件",
    "write_file": "写入文件",
    "edit_file": "编辑文件",
    "run_command": "执行命令",
    "search_web": "检索网页",
    "invoke_subagent": "子代理处理中",
    "call_mcp_tool": "调用扩展工具",
    "list_resources": "读取资源列表",
    "read_resource": "读取资源",
    "search_marketplace": "检索市场插件",
    "manage_task": "管理后台任务",
    "manage_subagents": "管理子代理",
}


def safe_text(value: object, max_len: int = 96) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(
        ch for ch in value
        if unicodedata.category(ch) not in ("Cc", "Cs", "Zl", "Zp")
        and ch not in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
    )
    cleaned = " ".join(cleaned.split()).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def _maybe_json(value):
    if isinstance(value, str):
        s = value.strip()
        if s and s[0] in ('"', '[', '{'):
            try:
                return json.loads(s)
            except (ValueError, RecursionError):
                return value
    return value


def parse_update_steps_args(args) -> tuple[tuple[str, str], ...]:
    if not isinstance(args, dict):
        return ()
    raw_steps = _maybe_json(args.get("steps"))
    if not isinstance(raw_steps, list):
        return ()
    rows = []
    for item in raw_steps[:16]:
        if not isinstance(item, dict):
            continue
        label = safe_text(item.get("title") or item.get("step") or "")
        status = STEP_MAP.get(str(item.get("status", "")).lower())
        if label and status:
            rows.append((label, status))
    return tuple(rows)


def parse_update_focus_args(args) -> str:
    if not isinstance(args, dict):
        return ""
    val = _maybe_json(args.get("focus"))
    return safe_text(val) if isinstance(val, str) else ""


def clean_tool_hint(tool_name: str, args) -> str:
    """Extract only short, non-sensitive display hints (never raw commands or secrets)."""
    if not isinstance(args, dict):
        return ""
    if tool_name == "run_command":
        return safe_text(_maybe_json(args.get("toolSummary")) or "", 48)
    if tool_name in ("read_file", "write_file", "edit_file"):
        p = _maybe_json(args.get("Path"))
        if isinstance(p, str) and p:
            return safe_text(Path(p).name, 40)
    if tool_name == "invoke_subagent":
        return safe_text(_maybe_json(args.get("Role")) or "", 40)
    return ""


_TAIL_CACHE: dict[str, tuple[tuple[int, int, int], dict]] = {}
_TAIL_CACHE_MAX = 16


def parse_transcript_tail(path: Path, max_bytes: int = 1048576) -> dict:
    """Read newest update_steps, update_focus, and last tool activity from transcript.jsonl (mtime/size cached)."""
    empty = {
        "steps": (),
        "focus": "",
        "last_tool": "",
        "tool_count": 0,
        "last_ts": 0.0,
    }
    if not path or not path.is_file():
        return dict(empty)
    try:
        st = path.stat()
        key = str(path)
        sig = (st.st_size, st.st_mtime_ns, max_bytes)
        cached = _TAIL_CACHE.get(key)
        if cached and cached[0] == sig:
            return dict(cached[1])
        size = st.st_size
        start = max(0, size - max_bytes)
        with path.open("rb") as f:
            f.seek(start)
            chunk = f.read(size - start)
        if start > 0:
            chunk = chunk.partition(b"\n")[2]
        result = dict(empty)
        result["last_ts"] = st.st_mtime
    except OSError:
        return dict(empty)

    steps = ()
    focus = ""
    last_tool = ""
    tool_count = 0
    for raw in chunk.splitlines():
        if not raw or (
            b"update_steps" not in raw
            and b"update_focus" not in raw
            and b"tool_calls" not in raw
            and b"USER_INPUT" not in raw
        ):
            continue
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError):
            continue
        if obj.get("type") == "USER_INPUT":
            # Never carry a completed checklist or old focus/tool hint into a brand-new user turn.
            if steps and all(st == "completed" for _, st in steps):
                steps = ()
            focus = ""
            last_tool = ""
            tool_count = 0
            continue
        tcs = obj.get("tool_calls") or []
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            name = tc.get("name") or ""
            args = tc.get("args") or {}
            if name == "update_steps":
                parsed = parse_update_steps_args(args)
                if parsed:
                    steps = parsed
            elif name == "update_focus":
                parsed_focus = parse_update_focus_args(args)
                if parsed_focus:
                    focus = parsed_focus
            elif name:
                tool_count += 1
                base = SAFE_TOOL_LABEL.get(name, safe_text(name, 28))
                hint = clean_tool_hint(name, args)
                last_tool = f"{base} · {hint}" if hint else base
    result["steps"] = steps
    result["focus"] = focus
    result["last_tool"] = last_tool
    result["tool_count"] = tool_count
    if len(_TAIL_CACHE) >= _TAIL_CACHE_MAX and key not in _TAIL_CACHE:
        _TAIL_CACHE.pop(next(iter(_TAIL_CACHE)))
    _TAIL_CACHE[key] = (sig, dict(result))
    return result


@dataclass(frozen=True)
class ConversationSnapshot:
    conversation_id: str
    rows: tuple[tuple[str, str], ...]
    done: bool
    waiting: bool
    updated_at: float
    done_at: float | None
    source: str
    counter_text: str | None = None


def build_snapshot(state: dict, now: float | None = None) -> ConversationSnapshot | None:
    """Combine a hook state JSON object with its transcript.jsonl tail."""
    now = time.time() if now is None else now
    cid = str(state.get("conversationId") or "").lower()
    if not VALID_ID.fullmatch(cid):
        return None
    ts = float(state.get("ts") or 0.0)
    status = str(state.get("status") or "idle")
    done_at = float(state["doneAt"]) if state.get("doneAt") is not None else None
    tpath_str = state.get("transcriptPath") or ""
    tpath = Path(tpath_str) if tpath_str else None
    parsed = parse_transcript_tail(tpath) if tpath else {"steps": (), "focus": "", "last_tool": "", "tool_count": 0, "last_ts": 0.0}
    last_signal = max(ts, parsed["last_ts"])

    if status == "done":
        anchor_done = done_at if done_at is not None else ts
        if now - anchor_done >= FINISH_HOLD:
            return None
        rows = parsed["steps"]
        if rows:
            rows = tuple((label, "completed") for label, _ in rows)
            return ConversationSnapshot(cid, rows, True, False, last_signal, anchor_done, "done", f"{len(rows)} / {len(rows)}")
        label = parsed["last_tool"] or parsed["focus"] or state.get("toolHint") or "任务已完成"
        return ConversationSnapshot(cid, ((safe_text(label), "completed"),), True, False, last_signal, anchor_done, "done", "已完成")

    if now - last_signal >= EXPIRE:
        return None

    stale = (now - last_signal) >= STALE
    rows = parsed["steps"]
    source = "steps"
    if rows:
        done_n = sum(1 for _, st in rows if st == "completed")
        if done_n == len(rows):
            return ConversationSnapshot(cid, rows, True, False, last_signal, last_signal, "steps", f"{done_n} / {len(rows)}")
        if stale:
            rows = tuple((txt + " · 等待更新", "waiting") if st == "running" else (txt, st) for txt, st in rows)
        return ConversationSnapshot(cid, rows, False, stale, last_signal, None, source, f"{done_n} / {len(rows)}")

    # Hook / focus fallback when update_steps wasn't called yet: prefer Chinese tool activity over raw English focus.
    label = parsed["last_tool"] or safe_text(state.get("toolHint") or "") or parsed["focus"] or "正在处理任务"
    row_state = "waiting" if stale else ("blocked" if status == "error" else "running")
    if stale:
        label = label + " · 等待更新"
    tc_n = parsed.get("tool_count") or 0
    counter = f"第 {tc_n} 步" if tc_n > 0 else "处理中"
    return ConversationSnapshot(cid, ((safe_text(label), row_state),), False, stale, last_signal, None, "hook", counter)


def load_active_snapshot(state_dir: Path = STATE_DIR, now: float | None = None) -> ConversationSnapshot | None:
    """Return the freshest active (or freshly completed & fading) conversation snapshot."""
    now = time.time() if now is None else now
    if not state_dir.is_dir():
        return None
    best: ConversationSnapshot | None = None
    for file in state_dir.glob("*.json"):
        try:
            state = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        snap = build_snapshot(state, now=now)
        if snap is None:
            # Clean up long-expired tiny state files opportunistically (> 2 * EXPIRE)
            try:
                if now - float(state.get("ts") or 0.0) > EXPIRE * 2:
                    file.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        if best is None or snap.updated_at > best.updated_at:
            best = snap
    return best
