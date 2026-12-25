"""Parse Antigravity hooks state, transcript.jsonl, and local metadata DB into window-bound task groups."""
from __future__ import annotations

from dataclasses import dataclass
import json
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
        if len(_ANN_CACHE) > 256:
            _ANN_CACHE.clear()
        _ANN_CACHE[key] = (sig, title)
        return title
    except OSError:
        return ""


def load_conversation_index(
    db_path: Path = SUMMARIES_DB,
    annotations_dir: Path = ANNOTATIONS_DIR,
    cids: tuple[str, ...] | None = None,
) -> dict[str, ConversationMeta]:
    """Read-only lookup of conversation title, parent_id, and swarm agent_name (never message bodies)."""
    if not db_path or not db_path.is_file():
        return {}
    wal = db_path.with_name(db_path.name + "-wal")
    try:
        st = db_path.stat()
        wst = wal.stat() if wal.is_file() else None
        sig = (st.st_mtime_ns, st.st_size, wst.st_mtime_ns if wst else 0, wst.st_size if wst else 0, tuple(sorted(cids)) if cids else None)
    except OSError:
        return {}

    key = str(db_path)
    cached = _META_CACHE.get(key)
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
        sel = [
            c if c in present else f"'' AS {c}"
            for c in ("conversation_id", "title", "preview", "agent_name", "parent_conversation_id", "status", "not_fully_idle")
        ]
        sql = f"SELECT {', '.join(sel)} FROM conversation_summaries"
        params: tuple = ()
        if cids:
            valid = [cid for cid in cids if VALID_ID.fullmatch(cid)]
            if valid:
                # Include potential ancestors via parent lookup loop below.
                ph = ",".join("?" * len(valid))
                sql += f" WHERE conversation_id IN ({ph})"
                params = tuple(valid)
        rows = con.execute(sql, params).fetchall()
        parents_needed: set[str] = set()
        for cid_raw, title, preview, agent_name, parent_id, status, not_idle in rows:
            cid = str(cid_raw or "").lower()
            if not VALID_ID.fullmatch(cid):
                continue
            pid = str(parent_id or "").lower()
            if pid and not VALID_ID.fullmatch(pid):
                pid = ""
            if pid:
                parents_needed.add(pid)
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
            parents_needed = set()
            if not more:
                break
            for cid_raw, title, preview, agent_name, parent_id, status, not_idle in more:
                cid = str(cid_raw or "").lower()
                if not VALID_ID.fullmatch(cid):
                    continue
                pid = str(parent_id or "").lower()
                if pid and not VALID_ID.fullmatch(pid):
                    pid = ""
                if pid:
                    parents_needed.add(pid)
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
        # Also consult conversation_parents table if present.
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversation_parents'").fetchone():
            for cid_raw, pid_raw in con.execute("SELECT conversation_id, parent_id FROM conversation_parents"):
                cid = str(cid_raw or "").lower()
                pid = str(pid_raw or "").lower()
                if cid in out and not out[cid].parent_id and VALID_ID.fullmatch(pid):
                    m = out[cid]
                    out[cid] = ConversationMeta(m.conversation_id, m.title, m.agent_name, pid, m.running, m.not_fully_idle)
    except (sqlite3.Error, OSError, ValueError):
        return {}
    finally:
        if con is not None:
            con.close()

    if len(_META_CACHE) > 8:
        _META_CACHE.clear()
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


def build_snapshot(state: dict, now: float | None = None, force_keep: bool = False) -> ConversationSnapshot | None:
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
        if not force_keep and (now - anchor_done >= FINISH_HOLD):
            return None
        rows = parsed["steps"]
        if rows:
            rows = tuple((label, "completed") for label, _ in rows)
            return ConversationSnapshot(cid, rows, True, False, last_signal, anchor_done, "done", f"{len(rows)} / {len(rows)}")
        label = parsed["last_tool"] or parsed["focus"] or state.get("toolHint") or "任务已完成"
        return ConversationSnapshot(cid, ((safe_text(label), "completed"),), True, False, last_signal, anchor_done, "done", "已完成")

    if not force_keep and (now - last_signal >= EXPIRE):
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


def _read_state_files(state_dir: Path, now: float) -> dict[str, dict]:
    records: dict[str, dict] = {}
    if not state_dir.is_dir():
        return records
    for file in state_dir.glob("*.json"):
        if file.name.startswith("."):
            continue
        try:
            state = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(state, dict):
            continue
        cid = str(state.get("conversationId") or "").lower()
        if not VALID_ID.fullmatch(cid):
            continue
        ts = float(state.get("ts") or 0.0)
        if now - ts > EXPIRE * 2:
            try:
                file.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        records[cid] = state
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
        snap = build_snapshot(records[cid], now=now, force_keep=False)
        if snap is not None:
            live_snaps[cid] = snap

    if not live_snaps:
        return None

    # While ANY swarm member is still live (active or fading out), keep all siblings browsable so view never jumps.
    members: list[ConversationMember] = []
    for cid in group_cids:
        snap = live_snaps.get(cid)
        if snap is None:
            snap = build_snapshot(records[cid], now=now, force_keep=True)
        if snap is None:
            continue
        meta = index.get(cid)
        is_root = cid == root_id
        agent_name = meta.agent_name if meta else ""
        if is_root:
            label = "主控"
        elif agent_name:
            label = agent_name
        else:
            label = f"子任务"
        first_seen = float(records[cid].get("firstSeenTs") or records[cid].get("ts") or 0.0)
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
    records = _read_state_files(state_dir, now)
    if not records:
        return None

    index = load_conversation_index(db_path, annotations_dir, tuple(sorted(records)))
    groups_map: dict[str, list[str]] = {}
    for cid in records:
        root_id = resolve_root_id(cid, index)
        groups_map.setdefault(root_id, []).append(cid)

    if window_title is not None:
        if not _norm_ws(window_title):
            return None
        matched_roots: list[str] = []
        for root_id in groups_map:
            meta = index.get(root_id)
            if meta and title_matches_window(meta.title, window_title):
                matched_roots.append(root_id)
        # Fail closed on 0 matches (brand-new / unrelated chat) or ambiguous 2+ matches!
        if len(matched_roots) != 1:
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
