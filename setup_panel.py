"""Install in place. Run with an isolated, 64-bit Windows Python 3.11 or newer."""
import argparse
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).absolute().parent
SERVER = ROOT / "scripts" / "progress_server.py"
NAME = "live_task_progress"
SKILL = "live-task-progress"
LABEL = "Codex Task Panel"
POLICY = """## Live task progress

For work that uses tools or commands, use the live-task-progress skill and
the live_task_progress server's set_tasks tool. Send the full ordered list
before starting, when a step or requirement changes, when waiting or blocked,
and after verification. Keep one current row until all work is complete.
Skip chat-only replies, internal subagents and requests to hide progress.
Continue normally if the tool is unavailable. Never include sensitive details."""


def validate(path):
    if not path.is_absolute() or len(path.drive) != 2 or ".." in path.parts:
        raise ValueError(f"Choose a direct local path for {path}")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Redirected path, no changes made to {part}")
        if not stat.S_ISDIR(info.st_mode) and (part != path or info.st_nlink != 1):
            raise ValueError(f"Unexpected file or hard link at {part}")
    return path


def read(path):
    try:
        return validate(path).read_bytes()
    except FileNotFoundError:
        return None


def python():
    executable = Path(sys.executable).with_name("pythonw.exe")
    if not executable.is_file():
        raise ValueError("Install standard 64-bit CPython with pythonw.exe.")
    return executable


def configuration(home):
    def quote(value):
        return json.dumps(str(value), ensure_ascii=False)

    return f"""[mcp_servers.live_task_progress]
command = {quote(python())}
args = ["-I", "-B", "-S", "-u", "-X", "utf8", {quote(SERVER)}]
cwd = {quote(SERVER.parent)}
enabled = true
startup_timeout_sec = 8
tool_timeout_sec = 6

[mcp_servers.live_task_progress.env]
LIVE_TASK_HOME = {quote(home)}
LIVE_TASK_DESKTOP = "1"
PYTHONDONTWRITEBYTECODE = "1"
""".rstrip()


def managed(original, body, markdown, remove):
    """Remember whether the host file existed. Only remove an intact block."""
    data = original or b""
    data.decode("utf-8-sig")
    prefix, end = ("<!-- ", " -->") if markdown else ("# ", "")
    begin = (prefix + "BEGIN " + LABEL).encode()
    finish = (prefix + "END " + LABEL + end).encode()
    present = begin in data or finish in data
    if present:
        if data.count(begin) != 1 or data.count(finish) != 1:
            raise ValueError("Multiple or incomplete panel blocks. Inspect the file first.")
        start = data.index(begin)
        stop = data.index(finish) + len(finish)
        line = data[start:].split(b"\n", 1)[0]
        created = b" new " in line
        newline = b"\r\n" if line.endswith(b"\r") else b"\n"
    else:
        if remove:
            return original
        created = original is None
        newline = b"\r\n" if b"\r\n" in data else b"\n"
    state = b" new " if created else b" existing "
    raw = body.encode("utf-8").replace(b"\n", newline)
    digest = hashlib.sha256(state + raw).hexdigest().encode()
    block = newline * 2 + begin + state + digest + end.encode() + newline + raw + newline + finish + newline
    if not present:
        return data + block
    if remove:
        start -= len(newline) * 2
        stop += len(newline)
        if start < 0 or data[start:stop] != block:
            raise ValueError("Panel block differs. Use the original folder and Python or review changes manually.")
        remaining = data[:start] + data[stop:]
        return None if created and not remaining else remaining
    if block not in data:
        raise ValueError("Panel block differs. Uninstall the earlier installation before updating.")
    return data


def plan(home, user, remove=False):
    config = home / "config.toml"
    override = home / "AGENTS.override.md"
    ordinary = home / "AGENTS.md"
    skill = user / ".agents" / "skills" / SKILL / "SKILL.md"
    validate(SERVER)
    validate(home)
    legacy = home / "skills" / SKILL
    if not remove and (legacy.exists() or legacy.is_symlink()):
        raise ValueError(f"Existing skill at {legacy}. Keep only one installation.")
    before = read(config)
    after = managed(before, configuration(home), False, remove)
    old = tomllib.loads((before or b"").decode("utf-8-sig"))
    new = tomllib.loads((after or b"").decode("utf-8-sig"))
    if not remove and before != after and NAME in old.get("mcp_servers", {}):
        raise ValueError("A progress server already exists.")
    if not remove and NAME not in new.get("mcp_servers", {}):
        raise ValueError("Cannot configure the panel in this TOML file.")
    changes = [(config, before, after)]
    old_override, old_ordinary = read(override), read(ordinary)
    selected = override if (old_override or b"").decode("utf-8-sig").strip() else ordinary
    for target, data in [(ordinary, old_ordinary), (override, old_override)]:
        if remove or target == selected:
            changes.append((target, data, managed(data, POLICY, True, remove)))
        elif b"BEGIN Codex Task Panel" in (data or b""):
            raise ValueError("The active global instruction file changed. Uninstall first.")
    content = read(ROOT / "SKILL.md")
    if not content:
        raise ValueError("Missing SKILL.md. Extract the entire project.")
    previous = read(skill)
    if previous is not None and previous != content:
        raise ValueError(f"Another or edited skill exists at {skill}")
    if previous is not None and b"BEGIN Codex Task Panel" not in (before or b""):
        raise ValueError("Cannot confirm ownership of the existing skill.")
    if previous is None and skill.parent.exists() and not remove and any(skill.parent.iterdir()):
        raise ValueError(f"Skill directory already in use at {skill.parent}")
    changes.append((skill, previous, None if remove else content))
    return [item for item in changes if item[1] != item[2]]


def replace(path, original, target):
    if read(path) != original:
        raise ValueError(f"File changed during setup. Retry after closing the app. {path}")
    if target is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    validate(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="panel-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(target)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if read(path) != original:
            raise ValueError(f"File changed during setup. {path}")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def apply(changes):
    applied = []
    try:
        for path, before, after in changes:
            replace(path, before, after)
            applied.append((path, before, after))
    except BaseException:
        for path, before, after in reversed(applied):
            try:
                replace(path, after, before)
            except (ValueError, OSError):
                print(f"Check this file manually after rollback failed: {path}", file=sys.stderr)
        raise
    for path, _, after in changes:
        if path.name == "SKILL.md" and after is None:
            with suppress(OSError):
                path.parent.rmdir()


def check(home):
    server = tomllib.loads(configuration(home))["mcp_servers"][NAME]
    data = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}' + b"\n"
    result = subprocess.run([server["command"], *server["args"]], cwd=server["cwd"],
                            env={**os.environ, **server["env"]}, input=data,
                            capture_output=True, timeout=10, check=True)
    if json.loads(result.stdout)["result"]["tools"][0]["name"] != "set_tasks":
        raise ValueError("The server did not advertise set_tasks.")
    print("Server OK. The local set_tasks tool responded.")
    for name in (".codex-global-state.sqlite", "session_index.jsonl"):
        state = "found" if (home / name).is_file() else "missing"
        print(f"Desktop data {name} is {state}.")
    print("Check placement separately in a foreground desktop chat.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "uninstall", "check"])
    parser.add_argument("--dry-run", action="store_true", help="Show proposed file changes only")
    args = parser.parse_args()
    if os.name != "nt" or sys.maxsize <= 2**32 or sys.version_info < (3, 11):
        raise ValueError("Use 64-bit Python 3.11 or later on Windows.")
    user = Path.home()
    home = Path(os.environ.get("CODEX_HOME") or user / ".codex")
    print(f"Codex home is {home}")
    changes = plan(home, user, args.action == "uninstall")
    for path, _, _ in changes:
        print(f"Would change {path}")
    if args.dry_run:
        return
    if args.action == "check":
        if changes:
            raise ValueError("Installation incomplete. Review the paths above and run install.")
        check(home)
        return
    if changes:
        if args.action == "install":
            check(home)
        apply(changes)
        print("Done. Restart the desktop app after saving your work.")
    else:
        print("Already in the requested state.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError, KeyError) as error:
        raise SystemExit(f"Setup stopped. {error}") from None
