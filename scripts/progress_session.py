"""One bounded, stdin-only task session. The caller owns the input lifetime."""
import os
import sys

if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
    raise SystemExit("Use the installed launcher or Python -I -B -S.")
if os.name != "nt" or sys.maxsize <= 2**32 or sys.version_info < (3, 11):
    raise SystemExit("Use 64-bit Python 3.11 or later on Windows.")

from pathlib import Path
import queue
import threading
import time

VERSION = "2.0.1"
LIMIT = 16384
FIRST_FRAME_TIMEOUT = 90
HERE = Path(__file__).absolute().parent
if len(HERE.drive) != 2 or HERE.resolve(strict=True) != HERE:
    raise SystemExit("Use a direct local folder.")
for folder in (HERE, *HERE.parents):
    if folder.lstat().st_file_attributes & 0x400:
        raise SystemExit("Indirect startup directory.")
for name in ("accessibility", "activity", "codex_window", "painting", "panel", "placement", "progress_session"):
    file = HERE / (name + ".py")
    info = file.lstat()
    if info.st_file_attributes & 0x400 or info.st_nlink != 1 or file.resolve(strict=True) != file:
        raise SystemExit("Invalid component path.")
sys.path.append(str(HERE))

from activity import Activity, decode, identifier


def console():
    """Use cooked Unicode lines without echoing task labels to the terminal."""
    if not sys.stdin.isatty():
        return lambda: None
    import ctypes as c
    import msvcrt
    kernel = c.WinDLL("kernel32", use_last_error=True)
    handle = c.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    mode = c.c_ulong()
    if not kernel.GetConsoleMode(handle, c.byref(mode)):
        raise OSError("Console unavailable")
    if not kernel.SetConsoleMode(handle, (mode.value | 2) & ~4):
        raise OSError("Cannot disable input echo")
    return lambda: kernel.SetConsoleMode(handle, mode.value)


def receive(stream, put):
    """Bound input even if the caller sends a long line without a delimiter."""
    partial = bytearray()
    skipping = False
    try:
        while True:
            block = stream.read(4096)
            if not block:
                break
            for piece in block.splitlines(keepends=True):
                if not skipping:
                    partial.extend(piece)
                    if len(partial) > LIMIT:
                        partial.clear()
                        skipping = True
                if piece.endswith((b"\n", b"\r")):
                    if skipping:
                        put(b"!")
                    elif partial.strip():
                        put(bytes(partial).strip())
                    partial.clear()
                    skipping = False
    except (OSError, ValueError):
        pass
    finally:
        put(None)


class Inbox:
    def __init__(self, stream):
        self.wake = threading.Event()
        self.items = queue.Queue(maxsize=8)
        self.worker = threading.Thread(target=receive, args=(stream, self.put), daemon=True)

    def put(self, value):
        self.items.put(value)
        self.wake.set()


def output(message):
    # Never echo input or a chat identifier.
    print("TaskPanel " + message, flush=True)


def serve(inbox, thread, turn, display_factory, emit=output, clock=time.monotonic):
    started = clock()
    task = display = None
    last_heartbeat = started
    try:
        while True:
            inbox.wake.clear()
            now = clock()
            if task:
                task.observe(now)
                if task.expired(now):
                    return "finished" if task.update.done else "expired"
            elif now - started >= FIRST_FRAME_TIMEOUT:
                return "no input"
            for _ in range(8):
                try:
                    line = inbox.items.get_nowait()
                except queue.Empty:
                    break
                if line is None:
                    return "disconnected"
                try:
                    value = decode(line.decode("utf-8"), thread, turn)
                except (ValueError, TypeError):
                    emit("rejected")
                    continue
                if not value.rows:
                    emit("cleared")
                    return "cleared"
                if task is None:
                    task = Activity(value)
                else:
                    task.update = value
                    task.signal = value.when
                count = sum(status == "completed" for _, status in value.rows)
                emit(f"accepted {count}/{len(value.rows)}")
            if task is None:
                inbox.wake.wait(min(1, FIRST_FRAME_TIMEOUT))
                continue
            if display is None:
                display = display_factory(inbox.wake)
            now = clock()
            interval = display.tick(task, now)
            if now - last_heartbeat >= 2:
                last_heartbeat = now
                # A dead input reader should not strand a hidden window.
                if not inbox.worker.is_alive() and inbox.items.empty():
                    return "disconnected"
            inbox.wake.wait(interval)
    finally:
        if display:
            display.close()


def main():
    if sys.argv[1:] == ["--check"]:
        from panel import Display
        from painting import Drawing
        output("ready " + VERSION)
        return
    if sys.argv[1:]:
        raise SystemExit("This program only accepts updates on standard input.")
    thread = identifier(os.environ.get("CODEX_THREAD_ID"))
    if not thread:
        raise SystemExit("No local Codex thread. No panel started.")
    turn = identifier(os.environ.get("CODEX_TURN_ID"))
    restore = console()
    try:
        inbox = Inbox(sys.stdin.buffer.raw)
        inbox.worker.start()
        output("ready " + VERSION)

        def display_factory(changed):
            from panel import Display
            return Display(changed)

        serve(inbox, thread, turn, display_factory)
    finally:
        restore()


if __name__ == "__main__":
    try:
        main()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
