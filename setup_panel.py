"""Install the on-demand Windows skill. Run with an isolated, 64-bit Windows Python 3.11 or newer."""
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
SERVER = ROOT / "scripts" / "progress_session.py"
VERSION = "2.0.1"
MODULES = ("accessibility", "activity", "codex_window", "painting", "panel", "placement", "progress_session")
SKILL = "live-task-progress"
LABEL = "Codex Task Panel"
LEGACY_POLICY = """## Live task progress

For work that uses tools or commands, use the live-task-progress skill and
the live_task_progress server's set_tasks tool. Send the full ordered list
before starting, when a step or requirement changes, when waiting or blocked,
and after verification. Keep one current row until all work is complete.
Skip chat-only replies, internal subagents and requests to hide progress.
Continue normally if the tool is unavailable. Never include sensitive details."""


# Normalized hashes of the modules changed since the public 2.0.0 release.
PREVIOUS_MODULES = {
    "activity.py": "5485ca297805d5ee55929d2ac294014c4934cb34709b08b1c380422543d847a8",
    "accessibility.py": "86041438059b0c6e24afd9cf479cbb78fe1ca953c03cd63c9a69ce5699473ed2",
    "panel.py": "e06771726913a6d4ba96141de55f7e9e8e870a6ff34b184e33940090ee774e5d",
    "placement.py": "5111815da711834dce0ac5ed65dfb6f0ff23ce4c50ce8179df55d22155b77fc5",
    "progress_session.py": "cc8c68cb26fd0125f04967ffb480df3b5da91a24105ba01cdee22f29ac3a9141",
}
LEGACY_SKILL = "8e35c6e4e0091c5d562737bf472f75c7da23318fbcd314239463505c6be34875"
POLICY = """## Live task progress

Use the live-task-progress skill for user-facing local desktop tasks with tools.
Start its temporary StartPanel.cmd launcher once per task, keep the ordered
steps current through verification and finish or clear the panel before replying.
Skip chat-only replies, internal subagents and requests to hide progress.
If the launcher is unavailable, continue normally."""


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


def shell():
    return Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"


def skill_text(directory):
    template = read(ROOT / "SKILL.md")
    if not template:
        raise ValueError("Missing skill template. Extract the whole project.")
    text = template.decode("utf-8").replace("\r\n", "\n")
    for marker, value in [("__PANEL_DIRECTORY__", directory), ("__COMMAND_SHELL__", shell())]:
        if text.count(marker) != 1:
            raise ValueError("Unexpected skill template.")
        text = text.replace(marker, json.dumps(str(value)))
    return text.encode("utf-8")


def launcher(home, scratch=None):
    def quote(path):
        value = str(path)
        if any(ch in value for ch in '"\r\n\0'):
            raise ValueError("Unexpected path character.")
        return value.replace("%", "%%")

    executable = Path(sys.executable).with_name("python.exe")
    if not executable.is_file():
        raise ValueError("Use a standard Windows build of Python.")
    lines = ["@echo off", "setlocal DisableDelayedExpansion", "chcp 65001 >nul"]
    if scratch:
        for name in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                     "PYTHONPYCACHEPREFIX"):
            lines.append(f'set "{name}={quote(scratch)}"')
    lines.append(f'set "LIVE_TASK_HOME={quote(home)}"')
    lines.append(f'"{quote(executable)}" -I -B -S -u -X utf8 "%~dp0scripts\\progress_session.py"')
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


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


def legacy_config(data):
    """Only remove a self-identified 1.1.3 block with an intact checksum."""
    parsed = tomllib.loads((data or b"").decode("utf-8-sig"))
    servers = parsed.get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("Unexpected server table.")
    if "live_task_progress" not in servers:
        return data
    error = "A different or edited progress server exists. Review it before installing."
    if not data or data.count(b"# BEGIN Codex Task Panel ") != 1:
        raise ValueError(error)
    block = data.split(b"# BEGIN Codex Task Panel ", 1)[1]
    if b"\n" not in block or b"# END Codex Task Panel" not in block:
        raise ValueError(error)
    body = block.split(b"\n", 1)[1].split(b"# END Codex Task Panel", 1)[0]
    body = body.decode().replace("\r\n", "\n").removesuffix("\n")
    record = tomllib.loads(body)
    only = record.get("mcp_servers", {})
    if set(record) != {"mcp_servers"} or set(only) != {"live_task_progress"}:
        raise ValueError(error)
    args = only["live_task_progress"].get("args", [])
    if not args or not isinstance(args[-1], str) or Path(args[-1]).name != "progress_server.py":
        raise ValueError(error)
    after = managed(data, body, False, True)
    del servers["live_task_progress"]
    if not servers:
        parsed.pop("mcp_servers", None)
    check = tomllib.loads((after or b"").decode("utf-8-sig"))
    if not check.get("mcp_servers"):
        check.pop("mcp_servers", None)
    if check != parsed:
        raise ValueError(error)
    return after


def payload(home, folder, scratch=None):
    result = {folder / "SKILL.md": skill_text(folder),
              folder / "StartPanel.cmd": launcher(home, scratch)}
    for module in MODULES:
        name = module + ".py"
        data = read(ROOT / "scripts" / name)
        if not data:
            raise ValueError(f"Missing {name}. Extract the whole project.")
        result[folder / "scripts" / name] = data
    return result


def plan(home, user, remove=False):
    validate(home)
    folder = validate(user / ".agents" / "skills" / SKILL)
    skill = folder / "SKILL.md"
    override, ordinary = home / "AGENTS.override.md", home / "AGENTS.md"
    legacy = home / "skills" / SKILL
    if not remove and (legacy.exists() or legacy.is_symlink()):
        raise ValueError(f"Existing custom installation at {legacy}. Review it first.")
    if ROOT == folder or ROOT.is_relative_to(folder):
        raise ValueError("Run setup from a folder outside the installed skill.")
    previous = read(skill)
    existing = previous is not None
    is_old = existing and hashlib.sha256(previous.replace(b"\r\n", b"\n")).hexdigest() == LEGACY_SKILL
    config = home / "config.toml"
    before = read(config)
    after = before if remove and not is_old else legacy_config(before)
    if is_old != (before != after):
        raise ValueError("Incomplete original installation. Review the old server and skill first.")
    changes = []
    if before != after:
        changes.append((config, before, after))
    a, b = read(ordinary), read(override)
    selected = override if (b or b"").decode("utf-8-sig").strip() else ordinary
    if is_old and sum(b"BEGIN Codex Task Panel" in (v or b"") for v in (a, b)) != 1:
        raise ValueError("Original panel instruction missing or duplicated.")
    for dest, data in [(ordinary, a), (override, b)]:
        result = managed(data, LEGACY_POLICY, True, True) if is_old else data
        if (remove and not is_old) or (not remove and dest == selected):
            result = managed(result, POLICY, True, remove)
        elif b"BEGIN Codex Task Panel" in (result or b""):
            raise ValueError("The global instruction file changed. Uninstall first.")
        if data != result:
            changes.append((dest, data, result))
    files = payload(home, folder)
    # Only upgrade known release files. Never overwrite user edits.
    previous_skill = files[skill].replace(VERSION.encode(), b"2.0.0")
    upgrading = not remove and previous == previous_skill
    if folder.exists() and not existing and not remove and any(folder.iterdir()):
        raise ValueError(f"Another installation occupies {folder}")
    if not remove and (folder / "scripts").exists():
        validate(folder / "scripts")
        if any(x not in files for x in (folder / "scripts").iterdir()):
            raise ValueError("Unexpected file in the installed scripts directory.")
    for path, content in files.items():
        current = read(path)
        if current is not None and current != content:
            compatible = (is_old or upgrading) and path == skill
            if upgrading and path.parent == folder / "scripts":
                normalized = current.replace(b"\r\n", b"\n")
                compatible = (normalized == content.replace(b"\r\n", b"\n") or
                              hashlib.sha256(normalized).hexdigest() == PREVIOUS_MODULES.get(path.name))
            if not compatible:
                raise ValueError(f"Existing or edited file. Review {path}")
        if current is not None and not existing:
            raise ValueError(f"Cannot verify ownership of {path}")
        next_data = None if remove else content
        if next_data != current:
            changes.append((path, current, next_data))
    return changes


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


def apply(changes, verify=None):
    applied = []
    try:
        for path, before, after in changes:
            replace(path, before, after)
            applied.append((path, before, after))
        if verify:
            verify()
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
                (path.parent / "scripts").rmdir()
            with suppress(OSError):
                path.parent.rmdir()


def check(home, folder):
    script = folder / "scripts" / "progress_session.py"
    test = subprocess.run([sys.executable, "-I", "-B", "-S", "-X", "utf8", str(script), "--check"],
                          cwd=folder, capture_output=True, check=True, timeout=12)
    if f"TaskPanel ready {VERSION}".encode() not in test.stdout:
        raise ValueError("Unexpected panel version.")
    sample = {"steps": [{"step": "Verify startup", "status": "in_progress"}]}
    result = subprocess.run([str(shell()), "/d", "/c", ".\\StartPanel.cmd"],
                            cwd=folder, capture_output=True, timeout=12,
                            env={**os.environ, "CODEX_THREAD_ID": "00000000-0000-4000-8000-000000000001"},
                            input=(json.dumps(sample) + '\n{"steps":[]}\n').encode())
    if result.returncode or b"accepted 0/1" not in result.stdout or b"cleared" not in result.stdout:
        raise ValueError("Launcher did not accept and clear the sample. Check your Python installation.")
    print(f"Panel {VERSION} started and exited successfully.")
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
    folder = user / ".agents" / "skills" / SKILL
    print(f"Codex home is {home}")
    changes = plan(home, user, args.action == "uninstall")
    for path, _, _ in changes:
        print(f"Would change {path}")
    if args.dry_run:
        return
    if args.action == "check":
        if changes:
            raise ValueError("Installation incomplete. Review the paths above and run install.")
        check(home, folder)
        return
    if changes:
        verify = (lambda: check(home, folder)) if args.action == "install" else None
        apply(changes, verify)
        print("Done. Restart the desktop app after saving your work.")
    else:
        print("Already in the requested state.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError, KeyError) as error:
        raise SystemExit(f"Setup stopped. {error}") from None
