"""Parse Antigravity hooks state, transcript.jsonl, and local metadata DB into window-bound task groups."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import unicodedata

from config_paths import ANNOTATIONS_DIR, EXPIRE, FINISH_HOLD, STALE, STATE_DIR, SUMMARIES_DB

VALID_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
ANNOTATION_TITLE = re.compile(r'title\s*:\s*"((?:\\.|[^"\\])*)"')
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
    "list_plugin_accounts": "查看插件账号",
    "ask_question": "等待用户确认",
    "send_message": "发送协作消息",
    "run_workflow": "执行工作流",
    "schedule": "设置定时任务",
    "define_subagent": "定义子代理",
    "swarm": "多代理协作",
    "update_steps": "更新任务清单",
    "update_focus": "更新当前焦点",
}


def _safe_float(value: object, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def _opt_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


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
_TAIL_CACHE_MAX = 32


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
                base = SAFE_TOOL_LABEL.get(name, "执行工具")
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
class ConversationMeta:
    conversation_id: str
    title: str = ""
    agent_name: str = ""
    parent_id: str = ""
    running: bool = False
    not_fully_idle: bool = False


_ANN_CACHE: dict[str, tuple[tuple[int, int], str]] = {}
_META_CACHE: dict[str, tuple[tuple, dict[str, ConversationMeta]]] = {}


def _read_annotation_title(cid: str, annotations_dir: Path) -> str:
    if not annotations_dir or not annotations_dir.is_dir():
        return ""
    pb = annotations_dir / f"{cid}.pbtxt"
    if not pb.is_file():
        return ""
    try:
        st = pb.stat()
        key = str(pb)
        sig = (st.st_mtime_ns, st.st_size)
        cached = _ANN_CACHE.get(key)
        if cached and cached[0] == sig:
            return cached[1]
        raw = pb.read_text(encoding="utf-8", errors="replace")
        m = ANNOTATION_TITLE.search(raw)
        title = ""
        if m:
            try:
                title = safe_text(json.loads(f'"{m.group(1)}"'), 96)
            except ValueError:
                title = safe_text(m.group(1), 96)
        if len(_ANN_CACHE) > 2048:
            _ANN_CACHE.clear()
        _ANN_CACHE[key] = (sig, title)
        return title
    except OSError:
        return ""


def load_conversation_index(
    db_path: Path = SUMMARIES_DB,
    annotations_dir: Path = ANNOTATIONS_DIR,
    cids: tuple[str, ...] | None = None,
    include_all_roots: bool = False,
) -> dict[str, ConversationMeta]:
    """Read-only lookup of conversation title, parent_id, and swarm agent_name (never message bodies)."""
    if not db_path or not db_path.is_file():
        return {}
    key = (str(db_path), str(annotations_dir), bool(include_all_roots))
    cached = _META_CACHE.get(key)
    wal = db_path.with_name(db_path.name + "-wal")
    sorted_cids = tuple(sorted(cids)) if cids else ()
    try:
        st = db_path.stat()
        wst = wal.stat() if wal.is_file() else None
        ann_dir_mtime_ns = 0
        ann_sigs: list[tuple[str, int, int]] = []
        if annotations_dir and annotations_dir.is_dir():
            try:
                ann_dir_mtime_ns = annotations_dir.stat().st_mtime_ns
            except OSError:
                ann_dir_mtime_ns = 0
            sig_cids = set(sorted_cids)
            if cached:
                prev_index = cached[1]
                for cid in sorted_cids:
                    if cid in prev_index:
                        sig_cids.add(resolve_root_id(cid, prev_index))
                if not sorted_cids and len(prev_index) <= 256:
                    for m in prev_index.values():
                        if not m.parent_id:
                            sig_cids.add(m.conversation_id)
            for cid in sorted(sig_cids):
                if not VALID_ID.fullmatch(cid):
                    continue
                pb = annotations_dir / f"{cid}.pbtxt"
                try:
                    pst = pb.stat()
                    ann_sigs.append((cid, pst.st_mtime_ns, pst.st_size))
                except OSError:
                    pass
        sig = (
            st.st_mtime_ns,
            st.st_size,
            wst.st_mtime_ns if wst else 0,
            wst.st_size if wst else 0,
            sorted_cids if cids else None,
            ann_dir_mtime_ns,
            tuple(ann_sigs),
        )
    except OSError:
        return cached[1] if cached else {}

    if cached and cached[0] == sig:
        return cached[1]

    out: dict[str, ConversationMeta] = {}
    con = None
    try:
        # Omit immutable=1 so fresh WAL commits remain visible.
        con = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=0.08)
        con.execute("PRAGMA query_only=ON")
        con.execute("PRAGMA temp_store=MEMORY")
        present = {r[1] for r in con.execute("PRAGMA table_info(conversation_summaries)")}
        if not {"conversation_id", "title", "parent_conversation_id"}.issubset(present):
            return {}
        # Load conversation_parents BEFORE row parsing and ancestor walk so parent links are complete.
        parent_map: dict[str, str] = {}
        try:
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversation_parents'").fetchone():
                for cid_raw, pid_raw in con.execute("SELECT conversation_id, parent_id FROM conversation_parents"):
                    c_id = str(cid_raw or "").lower()
                    p_id = str(pid_raw or "").lower()
                    if VALID_ID.fullmatch(c_id) and VALID_ID.fullmatch(p_id):
                        parent_map[c_id] = p_id
        except sqlite3.Error:
            parent_map = {}

        sel = [
            c if c in present else f"'' AS {c}"
            for c in ("conversation_id", "title", "preview", "agent_name", "parent_conversation_id", "status", "not_fully_idle")
        ]
        sql = f"SELECT {', '.join(sel)} FROM conversation_summaries"
        params: tuple = ()
        if cids:
            valid = [cid for cid in cids if VALID_ID.fullmatch(cid)]
            if include_all_roots:
                # Include all root rows (not just active state/*.json chats) for strict prefix/truncation collision checks.
                if valid:
                    ph = ",".join("?" * len(valid))
                    sql += f" WHERE conversation_id IN ({ph}) OR parent_conversation_id IS NULL OR TRIM(parent_conversation_id) = ''"
                    params = tuple(valid)
                else:
                    sql += " WHERE parent_conversation_id IS NULL OR TRIM(parent_conversation_id) = ''"
            elif valid:
                # Include potential ancestors via parent lookup loop below.
                ph = ",".join("?" * len(valid))
                sql += f" WHERE conversation_id IN ({ph})"
                params = tuple(valid)

        def _store_rows(fetched) -> set[str]:
            needed: set[str] = set()
            for cid_raw, title, preview, agent_name, parent_id, status, not_idle in fetched:
                cid = str(cid_raw or "").lower()
                if not VALID_ID.fullmatch(cid):
                    continue
                pid = str(parent_id or "").lower()
                if pid and not VALID_ID.fullmatch(pid):
                    pid = ""
                if not pid:
                    pid = parent_map.get(cid, "")
                if pid:
                    needed.add(pid)
                ann_title = _read_annotation_title(cid, annotations_dir) if not pid else ""
                best_title = ann_title or safe_text(title or "", 96) or safe_text(preview or "", 96)
                out[cid] = ConversationMeta(
                    conversation_id=cid,
                    title=best_title,
                    agent_name=safe_text(agent_name or "", 32),
                    parent_id=pid,
                    running=("RUNNING" in str(status or "").upper()),
                    not_fully_idle=bool(not_idle),
                )
            return needed

        parents_needed = _store_rows(con.execute(sql, params).fetchall())
        # Follow parent chain for nested subagents (bounded depth 8, cycle-safe).
        for _ in range(8):
            missing = [p for p in parents_needed if p not in out and VALID_ID.fullmatch(p)]
            if not missing:
                break
            ph = ",".join("?" * len(missing))
            more = con.execute(
                f"SELECT {', '.join(sel)} FROM conversation_summaries WHERE conversation_id IN ({ph})",
                tuple(missing),
            ).fetchall()
            if not more:
                break
            parents_needed = _store_rows(more)
    except (sqlite3.OperationalError, OSError):
        return cached[1] if cached else {}
    except (sqlite3.Error, ValueError):
        return {}
    finally:
        if con is not None:
            con.close()

    if len(_META_CACHE) >= 16 and key not in _META_CACHE:
        _META_CACHE.pop(next(iter(_META_CACHE)))
    _META_CACHE[key] = (sig, out)
    return out


def resolve_root_id(cid: str, index: dict[str, ConversationMeta]) -> str:
    cur = cid
    seen = {cur}
    for _ in range(8):
        meta = index.get(cur)
        if not meta or not meta.parent_id or meta.parent_id in seen:
            break
        cur = meta.parent_id
        seen.add(cur)
    return cur


def _norm_ws(text: str) -> str:
    return " ".join((text or "").split()).strip().lower()


def title_matches_window(chat_title: str, win_title: str) -> bool:
    """Strictly match a root chat's title against an Antigravity desktop window title (no fuzzy cross-chat bleed)."""
    t = _norm_ws(chat_title)
    w = _norm_ws(win_title)
    if not t or not w:
        return False
    if w == t:
        return True
    for sep in (" - ", " — ", " – ", " | "):
        if w.startswith(t + sep):
            return True
    if w.endswith("...") or w.endswith("…"):
        stem = w.rstrip(".…").strip()
        if len(stem) >= 4:
            if t.startswith(stem):
                return True
            for sep in (" - ", " — ", " – ", " | "):
                if stem.startswith(t + sep):
                    return True
    return False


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


@dataclass(frozen=True)
class ConversationMember:
    conversation_id: str
    label: str
    is_root: bool
    snapshot: ConversationSnapshot
    first_seen_ts: float
    agent_name: str = ""


@dataclass(frozen=True)
class ConversationGroup:
    root_id: str
    title: str
    members: tuple[ConversationMember, ...]
    active_count: int
    all_done: bool
    latest_done_at: float | None
    latest_update: float


def _latest_task_log_mtime(tpath: Path | None) -> float:
    """Read-only stat of sibling .system_generated/tasks/*.log mtimes (never reads log contents)."""
    if not tpath:
        return 0.0
    try:
        if not tpath.name.lower().startswith("transcript") or tpath.suffix.lower() != ".jsonl":
            return 0.0
        logs_dir = tpath.parent
        if logs_dir.name.lower() != "logs" or logs_dir.parent.name.lower() != ".system_generated":
            return 0.0
        tasks_dir = logs_dir.parent / "tasks"
        latest = 0.0
        with os.scandir(tasks_dir) as it:
            for entry in it:
                if not entry.name.lower().endswith(".log"):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        mt = entry.stat(follow_symlinks=False).st_mtime
                        if mt > latest:
                            latest = mt
                except OSError:
                    continue
        return latest
    except OSError:
        return 0.0


def build_snapshot(
    state: dict,
    now: float | None = None,
    force_keep: bool = False,
    not_fully_idle: bool = False,
) -> ConversationSnapshot | None:
    """Combine a hook state JSON object with its transcript.jsonl tail."""
    now = time.time() if now is None else now
    cid = str(state.get("conversationId") or "").lower()
    if not VALID_ID.fullmatch(cid):
        return None
    ts = _safe_float(state.get("ts"), 0.0)
    status = str(state.get("status") or "idle")
    done_at = _opt_float(state.get("doneAt"))
    tpath_str = state.get("transcriptPath") or ""
    tpath = Path(tpath_str) if tpath_str else None
    parsed = parse_transcript_tail(tpath) if tpath else {"steps": (), "focus": "", "last_tool": "", "tool_count": 0, "last_ts": 0.0}
    task_log_mtime = _latest_task_log_mtime(tpath)
    last_signal = max(ts, parsed["last_ts"], task_log_mtime)

    if status == "done":
        anchor_done = done_at if done_at is not None else ts
        rows = parsed["steps"]
        # Turn ended (Stop hook) while Antigravity reports not_fully_idle=1 (e.g. waiting on background task).
        if not_fully_idle and (now - last_signal < EXPIRE):
            if rows:
                done_n = sum(1 for _, st in rows if st == "completed")
                if done_n < len(rows):
                    waiting_rows = tuple(
                        (txt if txt.endswith(" · 等待后台") else safe_text(txt, 89) + " · 等待后台", "waiting")
                        if st == "running"
                        else (txt, st)
                        for txt, st in rows
                    )
                    return ConversationSnapshot(
                        cid, waiting_rows, False, True, last_signal, None, "waiting_bg", f"{done_n} / {len(rows)}"
                    )
            else:
                base = safe_text(parsed["last_tool"] or parsed["focus"] or state.get("toolHint") or "", 89)
                label = (base if base.endswith(" · 等待后台") else f"{base} · 等待后台") if base else "等待后台"
                return ConversationSnapshot(
                    cid, ((label, "waiting"),), False, True, last_signal, None, "waiting_bg", "等待中"
                )
        if not force_keep and (now - anchor_done >= FINISH_HOLD):
            return None
        if rows:
            rows = tuple((label, "completed") for label, _ in rows)
            return ConversationSnapshot(cid, rows, True, False, last_signal, anchor_done, "done", f"{len(rows)} / {len(rows)}")
        label = parsed["last_tool"] or parsed["focus"] or state.get("toolHint") or "任务已完成"
        return ConversationSnapshot(cid, ((safe_text(label), "completed"),), True, False, last_signal, anchor_done, "done", "已完成")

    # Never resurrect non-done members past EXPIRE via force_keep (avoids inflating active_count / blocking all_done).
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


def _read_state_entries(state_dir: Path, now: float, prune: bool = True) -> tuple[dict[str, dict], dict[str, Path]]:
    records: dict[str, dict] = {}
    files_by_cid: dict[str, Path] = {}
    if not state_dir.is_dir():
        return records, files_by_cid
    for file in state_dir.glob("*.json"):
        if file.name.startswith("."):
            continue
        raw_text = None
        for attempt in range(2):
            try:
                raw_text = file.read_text(encoding="utf-8")
                break
            except FileNotFoundError:
                break
            except OSError:
                if attempt == 0:
                    time.sleep(0.004)
        if raw_text is None:
            continue
        try:
            state = json.loads(raw_text)
        except ValueError:
            continue
        if not isinstance(state, dict):
            continue
        cid = str(state.get("conversationId") or "").lower()
        if not VALID_ID.fullmatch(cid):
            continue
        ts = _safe_float(state.get("ts"), 0.0)
        if prune and now - ts > EXPIRE * 2:
            try:
                file.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        records[cid] = state
        files_by_cid[cid] = file
    return records, files_by_cid


def _read_state_files(state_dir: Path, now: float, prune: bool = True) -> dict[str, dict]:
    records, _ = _read_state_entries(state_dir, now, prune=prune)
    return records


def _build_group(
    root_id: str,
    group_cids: list[str],
    records: dict[str, dict],
    index: dict[str, ConversationMeta],
    now: float,
) -> ConversationGroup | None:
    # Determine whether ANY member in this root chat / swarm is currently active or still fading out.
    live_snaps: dict[str, ConversationSnapshot] = {}
    for cid in group_cids:
        meta = index.get(cid)
        not_idle = bool(meta.not_fully_idle) if meta else False
        snap = build_snapshot(records[cid], now=now, force_keep=False, not_fully_idle=not_idle)
        if snap is not None:
            live_snaps[cid] = snap

    if not live_snaps:
        return None

    # While ANY swarm member is still live (active or fading out), keep all siblings browsable so view never jumps.
    members: list[ConversationMember] = []
    for cid in group_cids:
        meta = index.get(cid)
        snap = live_snaps.get(cid)
        if snap is None:
            not_idle = bool(meta.not_fully_idle) if meta else False
            snap = build_snapshot(records[cid], now=now, force_keep=True, not_fully_idle=not_idle)
        if snap is None:
            continue
        is_root = cid == root_id
        agent_name = meta.agent_name if meta else ""
        if is_root:
            label = "主控"
        elif agent_name:
            label = agent_name
        else:
            label = f"子任务"
        first_seen = _safe_float(records[cid].get("firstSeenTs"), 0.0) or _safe_float(records[cid].get("ts"), 0.0)
        members.append(ConversationMember(cid, label, is_root, snap, first_seen, agent_name))

    if not members:
        return None

    # Deterministic order: coordinator first, then stable creation/name order (never jumps on timestamps!).
    members.sort(key=lambda m: (0 if m.is_root else 1, round(m.first_seen_ts, 3), m.agent_name, m.conversation_id))
    # Number unnamed sibling workers cleanly.
    unnamed_n = 0
    numbered: list[ConversationMember] = []
    for m in members:
        if not m.is_root and not m.agent_name:
            unnamed_n += 1
            numbered.append(ConversationMember(m.conversation_id, f"成员 {unnamed_n}", m.is_root, m.snapshot, m.first_seen_ts, m.agent_name))
        else:
            numbered.append(m)

    active_count = sum(1 for m in numbered if not m.snapshot.done)
    all_done = active_count == 0
    done_times = [m.snapshot.done_at for m in numbered if m.snapshot.done_at is not None]
    latest_done = max(done_times) if (all_done and done_times) else None
    latest_update = max(m.snapshot.updated_at for m in numbered)
    root_meta = index.get(root_id)
    title = root_meta.title if root_meta else ""
    return ConversationGroup(root_id, title, tuple(numbered), active_count, all_done, latest_done, latest_update)


def load_active_group(
    state_dir: Path = STATE_DIR,
    now: float | None = None,
    window_title: str | None = None,
    db_path: Path = SUMMARIES_DB,
    annotations_dir: Path = ANNOTATIONS_DIR,
) -> ConversationGroup | None:
    """Return the active ConversationGroup strictly bound to window_title (or freshest group if window_title is None)."""
    now = time.time() if now is None else now
    records, files_by_cid = _read_state_entries(state_dir, now, prune=False)
    if not records:
        return None

    index = load_conversation_index(
        db_path,
        annotations_dir,
        tuple(sorted(records)),
        include_all_roots=(window_title is not None),
    )
    groups_map: dict[str, list[str]] = {}
    for cid in records:
        root_id = resolve_root_id(cid, index)
        groups_map.setdefault(root_id, []).append(cid)

    # Prune > EXPIRE*2 state files only for groups with zero live/unexpired members
    # (skip pruning if DB exists but index lookup returned empty).
    can_prune = (not db_path) or (not db_path.is_file()) or bool(index)
    if can_prune:
        for cids in groups_map.values():
            old_cids = [cid for cid in cids if now - _safe_float(records[cid].get("ts"), 0.0) > EXPIRE * 2]
            if not old_cids:
                continue
            if any(
                build_snapshot(
                    records[cid],
                    now=now,
                    force_keep=False,
                    not_fully_idle=bool(index[cid].not_fully_idle) if cid in index else False,
                ) is not None
                for cid in cids
            ):
                continue
            for cid in old_cids:
                fp = files_by_cid.get(cid)
                if fp is not None:
                    try:
                        fp.unlink(missing_ok=True)
                    except OSError:
                        pass

    if window_title is not None:
        if not _norm_ws(window_title):
            return None
        # Check ALL root chats in DB (including inactive/fresh ones) to block prefix/truncation cross-chat bleed.
        matched_roots: list[str] = [
            rid for rid, meta in index.items()
            if not meta.parent_id and title_matches_window(meta.title, window_title)
        ]
        # Fail closed on 0 matches (brand-new / unrelated chat) or ambiguous 2+ matches!
        if len(matched_roots) != 1 or matched_roots[0] not in groups_map:
            return None
        rid = matched_roots[0]
        return _build_group(rid, groups_map[rid], records, index, now)

    # Headless / unit-test fallback (window_title=None): pick freshest active group.
    best: ConversationGroup | None = None
    for rid, cids in groups_map.items():
        grp = _build_group(rid, cids, records, index, now)
        if grp is None:
            continue
        if best is None or grp.latest_update > best.latest_update:
            best = grp
    return best


def load_active_snapshot(state_dir: Path = STATE_DIR, now: float | None = None) -> ConversationSnapshot | None:
    """Legacy helper returning the freshest active snapshot when window binding is not specified."""
    now = time.time() if now is None else now
    records = _read_state_files(state_dir, now)
    best: ConversationSnapshot | None = None
    for state in records.values():
        snap = build_snapshot(state, now=now)
        if snap is not None and (best is None or snap.updated_at > best.updated_at):
            best = snap
    return best
