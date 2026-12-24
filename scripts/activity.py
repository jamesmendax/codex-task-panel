"""Local UI identity, task state and liveness. The panel never persists task labels."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import unicodedata

HOME = Path(os.environ.get("LIVE_TASK_HOME") or os.environ.get("CODEX_HOME") or Path.home() / ".codex")
ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
EVENT = re.compile(rb'(?m)^\{"timestamp":"[^"\n]{10,45}","type":"event_msg","payload":\{"type":"(task_started|task_complete|turn_aborted)"')
TURN = re.compile(rb'"turn_id":"([0-9a-f-]{36})"')
STATES = ("pending", "in_progress", "completed", "waiting", "blocked")
FINISH_HOLD = 3.2
FADE = .18
STALE = 75
EXPIRE = 15 * 60


def direct(path):
    """Fail closed on redirects, junctions or nonlocal paths."""
    target = Path(path)
    if not target.is_absolute() or not re.fullmatch(r"[a-zA-Z]:", target.drive) or ".." in target.parts:
        raise ValueError("Expected a direct local path")
    for parent in (target, *target.parents):
        if parent.lstat().st_file_attributes & 0x400:
            raise ValueError("Redirected path")
    if target.resolve(strict=True) != target:
        raise ValueError("Indirect path")
    return target


def identifier(value):
    if isinstance(value, str) and ID.fullmatch(value.lower()):
        return value.lower()
    return ""


def identity(meta, supplied=None):
    if not isinstance(meta, dict):
        meta = {}
    info = meta.get("x-codex-turn-metadata", {})
    if isinstance(info, str):
        try:
            info = json.loads(info)
        except (ValueError, RecursionError):
            info = {}
    if not isinstance(info, dict):
        info = {}
    ids = {identifier(x) for x in (meta.get("threadId"), info.get("thread_id")) if x}
    if len(ids) > 1 or "" in ids:
        raise ValueError("Inconsistent chat metadata")
    if supplied is not None and (not identifier(supplied) or (ids and identifier(supplied) not in ids)):
        raise ValueError("Wrong chat identifier")
    thread = next(iter(ids), "") or identifier(supplied) or identifier(os.environ.get("CODEX_THREAD_ID"))
    if not thread:
        raise ValueError("Missing Codex chat metadata. Supply this chat's thread_id.")
    return thread, identifier(info.get("turn_id") or meta.get("turnId"))


def clean_rows(steps):
    if not isinstance(steps, list) or len(steps) > 16:
        raise ValueError("Use a list of up to 16 steps")
    rows = []
    for row in steps:
        if not isinstance(row, dict) or set(row) != {"step", "status"}:
            raise ValueError("Each row requires step and status")
        text, state = row["step"], row["status"]
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 96:
            raise ValueError("Use short, nonempty task labels of at most 96 characters")
        if state not in STATES:
            raise ValueError("Unknown step status")
        if any(unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp") or
               ch in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069" for ch in text):
            raise ValueError("Use a single plain line for each task")
        rows.append((" ".join(text.split()), "running" if state == "in_progress" else state))
    active = sum(state in ("running", "blocked", "waiting") for _, state in rows)
    if active > 1 or (active == 0 and any(state == "pending" for _, state in rows)):
        raise ValueError("Mark exactly one active, waiting or blocked task until all tasks are complete")
    return tuple(rows)


@dataclass(frozen=True)
class Update:
    thread: str
    turn: str
    rows: tuple
    when: float

    @property
    def done(self):
        return bool(self.rows) and all(state == "completed" for _, state in self.rows)

    @classmethod
    def parse(cls, meta, arguments):
        if not isinstance(arguments, dict) or set(arguments) - {"steps", "thread_id"}:
            raise ValueError("Expected steps and optional thread_id only")
        thread, turn = identity(meta, arguments.get("thread_id"))
        rows = clean_rows(arguments.get("steps"))
        return cls(thread, turn, rows, time.monotonic())


CHAT_ROUTE = re.compile(r"/(?:g/[^/?#]{1,180}/)?c/([A-Za-z0-9_-]{4,150})/?(?:[?#].*)?")
LOCAL_ROUTE = re.compile(r"/local/([0-9a-f-]{36})/?(?:[?#].*)?")


def parse_routes(items):
    local, chats = set(), set()
    for (text,) in items:
        try:
            value = json.loads(text)
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            value = value.get("route")
        if not isinstance(value, str):
            continue
        local_id = LOCAL_ROUTE.fullmatch(value)
        chat_id = CHAT_ROUTE.fullmatch(value)
        if local_id and identifier(local_id[1]):
            local.add(local_id[1])
        elif chat_id:
            chats.add(chat_id[1])
    return frozenset(local), frozenset(chats)


def navigation():
    """Only local and ChatGPT route identifiers. No conversation bodies or account data."""
    file = direct(HOME / ".codex-global-state.sqlite")
    # Another settings update can change this database while the route is being read.
    # Retry a fresh read rather than treating a changed timestamp as a closed chat.
    for _ in range(3):
        stamp = file.stat().st_mtime_ns
        db = sqlite3.connect(file.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=.04)
        try:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA temp_store=MEMORY")
            entries = db.execute("SELECT value FROM settings WHERE key='desktop-last-route-v1' AND length(value) < 1024")
            result = parse_routes(entries)
        finally:
            db.close()
        if stamp == file.stat().st_mtime_ns:
            return result
    return frozenset(), frozenset()


def window_routes():
    return navigation()[0]


def title_for(thread):
    """Look up only the specified thread's most recent name in the local title index."""
    if not identifier(thread):
        return None
    file = direct(HOME / "session_index.jsonl")
    key = thread.encode("ascii")
    end = file.stat().st_size
    suffix = b""
    with file.open("rb") as source:
        while end > 0:
            length = min(65536, end)
            end -= length
            source.seek(end)
            lines = (source.read(length) + suffix).split(b"\n")
            if end:
                suffix = lines.pop(0)
            for line in reversed(lines):
                if key not in line[:128]:
                    continue
                try:
                    value = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(value, dict) and value.get("id") == thread:
                    name = value.get("thread_name")
                    return name if isinstance(name, str) and 0 < len(name) < 512 else None
    return None


def event_file(thread):
    if not identifier(thread):
        return None
    try:
        date = datetime.fromtimestamp(int(thread.replace("-", "")[:12], 16)/1000, timezone.utc)
        for delta in (0, 1, -1):
            day = date + timedelta(days=delta)
            try:
                location = direct(HOME / "sessions" / day.strftime("%Y/%m/%d"))
            except FileNotFoundError:
                continue
            matches = list(location.glob("rollout-*-"+thread+".jsonl"))
            if len(matches) == 1:
                return direct(matches[0])
    except (ValueError, OSError, OverflowError):
        pass
    return None


class Activity:
    """The shown steps come only from explicit updates. Discard all non-lifecycle data."""

    def __init__(self, update):
        self.update = update
        self.path = event_file(update.thread)
        self.signal = update.when
        self.end = False
        self.offset = 0
        self.suffix = b""
        self.last_read = 0
        if self.path:
            try:
                self.offset = self.path.stat().st_size
            except OSError:
                self.path = None

    def observe(self, now):
        if now - self.last_read < .42 or self.end:
            return
        self.last_read = now
        if self.path is None:
            return
        try:
            file = direct(self.path)
            size = file.stat().st_size
            if size == self.offset:
                return
            if size < self.offset:
                self.end = True
                return
            delta = size - self.offset
            with file.open("rb") as source:
                start = max(self.offset, size-131072)
                source.seek(start)
                data = source.read(size-start)
            self.offset = start + len(data)
            if data:
                self.signal = now
            if delta > 131072:
                data = data.partition(b"\n")[2]
            else:
                data = self.suffix + data
            tail = data.rsplit(b"\n", 1)[-1]
            self.suffix = tail if len(tail) < 300 and tail.startswith(b'{"timestamp"') else b""
            for event in EVENT.finditer(data):
                turn = TURN.search(data, event.end(), event.end()+360)
                if not turn:
                    continue
                key = turn[1].decode("ascii")
                if event[1] == b"task_started":
                    if not self.update.turn or key != self.update.turn:
                        self.end = True
                elif not self.update.turn or key == self.update.turn:
                    self.end = True
        except (ValueError, OSError):
            self.path = None

    def expired(self, now):
        if self.update.done:
            return now - self.update.when >= FINISH_HOLD
        return self.end or now - self.signal >= EXPIRE

    def display(self, now, waiting=False):
        if self.expired(now):
            return ()
        late = now - self.signal >= STALE
        if not late and not waiting:
            return self.update.rows
        reason = "No recent update" if late else "Waiting"
        return tuple(((text + "  ·  " + reason, "waiting") if status == "running" else (text, status))
                     for text, status in self.update.rows)
