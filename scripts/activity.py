"""Local UI identity, task state and liveness. The panel never persists task labels."""
from collections import namedtuple
from functools import lru_cache
import json
import os
from pathlib import Path
import re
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
EXPIRE = 180
MAX_AGE = 30 * 60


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


def clean_rows(steps):
    if not isinstance(steps, list) or len(steps) > 16:
        raise ValueError("Use a list of up to 16 steps")
    rows = []
    for row in steps:
        if not isinstance(row, dict) or set(row) != {"step", "status"}:
            raise ValueError("Each row requires step and status")
        text, state = row["step"], row["status"]
        if not isinstance(text, str) or not text.strip() or len(text) > 96:
            raise ValueError("Use short, nonempty task labels of at most 96 characters")
        if not isinstance(state, str) or state not in STATES:
            raise ValueError("Unknown step status")
        if any(unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp") or
               ch in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069" for ch in text):
            raise ValueError("Use a single plain line for each task")
        rows.append((" ".join(text.split()), "running" if state == "in_progress" else state))
    active = sum(state in ("running", "blocked", "waiting") for _, state in rows)
    if active > 1 or (active == 0 and any(state == "pending" for _, state in rows)):
        raise ValueError("Mark exactly one active, waiting or blocked task until all tasks are complete")
    return tuple(rows)


class Update(namedtuple("Update", "thread turn rows when")):
    __slots__ = ()

    @property
    def done(self):
        return bool(self.rows) and all(state == "completed" for _, state in self.rows)


def decode(line, thread, turn=""):
    """Bind every frame to the host identity. Input cannot select a chat."""
    if not identifier(thread):
        raise ValueError("Missing host chat identifier")
    if len(line) > 16384:
        raise ValueError("Frame too large")
    try:
        value = json.loads(line)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Expected one JSON line") from None
    if not isinstance(value, dict) or set(value) != {"steps"}:
        raise ValueError("Expected steps only")
    return Update(thread, turn, clean_rows(value["steps"]), time.monotonic())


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


def stamp(path):
    info = path.stat()
    return (info.st_mtime_ns, info.st_size, info.st_ino)


class StateChanged(OSError):
    """The host updated its desktop state while a read was in progress."""


@lru_cache(maxsize=1)
def _navigation(file, revision):
    import sqlite3
    direct(file)
    db = sqlite3.connect(file.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=.04)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        entries = db.execute("SELECT value FROM settings WHERE key='desktop-last-route-v1' AND length(value) < 1024")
        result = parse_routes(entries)
    finally:
        db.close()
    if stamp(file) != revision:
        raise StateChanged("Navigation changed")
    return result


def navigation():
    """Cache identifiers only until the desktop state changes. Ignore stale snapshots."""
    file = HOME / ".codex-global-state.sqlite"
    journal = Path(str(file) + "-wal")
    for attempt in range(2):
        try:
            if journal.exists() and journal.stat().st_size > 32:
                raise OSError("Unexpected pending route journal")
            return _navigation(file, stamp(file))
        except StateChanged:
            # A concurrent settings write can coincide with the first read.
            # Verify a fresh snapshot once before treating the route as unavailable.
            if attempt:
                raise


def window_routes():
    local, chats = navigation()
    return local | frozenset(k for k in chats if identifier(k))


@lru_cache(maxsize=1)
def _titles(file, revision, keys):
    """Read the index once for all current routes, bounding partial records."""
    direct(file)
    outstanding = set(keys)
    result = {}
    end = revision[1]
    suffix = b""
    with file.open("rb") as source:
        while end > 0 and outstanding:
            length = min(65536, end)
            end -= length
            source.seek(end)
            lines = (source.read(length) + suffix).split(b"\n")
            if end:
                suffix = lines.pop(0)[:4096]
            for line in reversed(lines):
                if not any(k.encode("ascii") in line[:128] for k in outstanding):
                    continue
                try:
                    value = json.loads(line)
                except (ValueError, TypeError, RecursionError):
                    continue
                if not isinstance(value, dict):
                    continue
                key = value.get("id")
                if isinstance(key, str) and key in outstanding:
                    name = value.get("thread_name")
                    if isinstance(name, str) and 0 < len(name) < 512 and "\0" not in name:
                        result[key] = name
                    outstanding.remove(key)
    if stamp(file) != revision:
        raise OSError("Index changed")
    return result


def titles(keys):
    if len(keys) > 32 or not all(identifier(k) for k in keys):
        return {}
    file = HOME / "session_index.jsonl"
    return _titles(file, stamp(file), tuple(sorted(keys)))


def event_file(thread):
    if not identifier(thread):
        return None
    try:
        epoch = int(thread.replace("-", "")[:12], 16) / 1000
        for delta in (0, 1, -1):
            try:
                day = time.strftime("%Y/%m/%d", time.gmtime(epoch + 86400 * delta))
                location = direct(HOME / "sessions" / day)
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
        if now - self.last_read < .55 or self.end or self.update.done:
            return
        self.last_read = now
        if self.path is None:
            return
        try:
            size = self.path.stat().st_size
            if size == self.offset:
                return
            if size < self.offset:
                self.end = True
                return
            delta = size - self.offset
            with direct(self.path).open("rb") as source:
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
        return self.end or now - self.signal >= EXPIRE or now - self.update.when >= MAX_AGE

    def display(self, now, waiting=False):
        if self.expired(now):
            return ()
        late = now - self.update.when >= STALE
        if not late and not waiting:
            return self.update.rows
        reason = "No recent update" if late else "Waiting"
        return tuple(((text + "  ·  " + reason, "waiting") if status == "running" else (text, status))
                     for text, status in self.update.rows)
