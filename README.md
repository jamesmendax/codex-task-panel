# Codex Task Panel

See what Codex is working on without scrolling back through a long chat. A small, click-through checklist sits in the unused part of the **right summary pane** on Windows. When that space is full or closed, the current step moves into a free gap between the buttons below the message box.

## Preview

<img src="demo.gif" width="780" alt="The live checklist checks off four steps as the compact toolbar updates its label and count.">

The Windows renderer draws both examples from the same four sample steps. They are shown side by side for comparison. In the app you see **one view at a time**. The surrounding composer is illustrative. In a narrow gap the panel can shrink to a count or a status icon. If neither location fits, it hides.

<details>
<summary>View still images of each layout</summary>

| Summary pane | Composer toolbar |
| --- | --- |
| <img src="sidebar.png" width="300" alt="Two of four tasks complete, with Run the tests in progress"> | <img src="toolbar.png" width="276" alt="Compact Run the tests indicator with completion count"> |

</details>

## What's new in 2.0.1

The panel stays visible while Windows finishes a slow layout check. It still hides when you leave the app, switch chats, open a menu or run out of room. A stalled scan expires after two seconds. The installer can upgrade an unmodified 2.0.0 installation in place. Finish active tasks before updating so the next launch uses the new renderer.

## On-demand mode in 2.0

The assistant launches one temporary Windows process for a task using local tools. It sends full snapshots over that process's input stream. The panel ends when the last check fades, the assistant clears the list, a matching cancellation is detected, or the input closes. Each new task starts a fresh process. No panel service, startup entry, scheduled task or network listener is installed.

| Situation | What to expect |
| --- | --- |
| Ordinary chat or no task running | No panel process after shutdown. |
| One task | One Python panel with a temporary command terminal. Desktop approval may be required. Windows can take about 10 seconds to return the terminal ID. |
| Several tasks | A separate temporary session per task. Only a verified foreground conversation can draw. |
| Switching windows | The panel hides. An unfinished task can stay in memory so the list can return when you switch back. |
| Lost connection | Closing input ends the process. With an open but abandoned terminal, the panel times out as described below. |

### Requirements

Use **Windows**, **64-bit CPython 3.11 or newer** and a local Codex chat in the desktop package `OpenAI.Codex_2p2nqsd0c76g0` running `ChatGPT.exe` or `Codex.exe`. The assistant needs interactive local command tools, a host-provided `CODEX_THREAD_ID` and permission to access your Windows desktop. A command running on an isolated desktop cannot see the app window.

This independent add-on uses Windows accessibility information and local desktop data. Changes to either can affect placement. Standard chats without local tools, the web app, other ChatGPT packages, the standalone CLI, macOS and Linux are unsupported. The previous always-on indicator for ordinary chats was removed so the panel can exit completely.

## Install or upgrade

1. Save your work and fully quit the desktop app, especially when upgrading from 1.1.3. Closing a chat tab may leave an old tool connection running.
2. [Download the ZIP](https://github.com/jamesmendax/codex-task-panel/archive/refs/heads/main.zip), extract it to a regular local directory and open a terminal in the folder containing `setup_panel.py`. Use a standard user account. No pip packages are needed.
3. If you use a custom `CODEX_HOME`, use the same value as your app. Run the preview, installation and check.

```console
py -3 -I -B -S setup_panel.py install --dry-run
py -3 -I -B -S setup_panel.py install
py -3 -I -B -S setup_panel.py check
```

Use `python` in place of `py -3` if it selects the correct Python. Keep that Python installation available. The check launches a sample, clears it, and waits for the process to exit. It also reports whether the desktop data files exist. Those files may appear only after opening a local chat.

4. Reopen the app and start a new local Codex chat in a project. Try the prompt below. Review the launcher path and any desktop permission request before accepting. A project can override the global instruction.

> Use the live-task-progress skill. List the top-level files, read the README and summarise the installation. Show the steps as you go. Do not edit the project.

Keep that chat in front. Open the right summary pane to see the full list. Close it to try the compact view with enough room between the toolbar buttons.

### Files and upgrades

The installer places the skill, `StartPanel.cmd` and its seven Python modules in `~/.agents/skills/live-task-progress`. It adds a marked instruction to `$CODEX_HOME/AGENTS.md` or to the nonempty `AGENTS.override.md` that takes precedence. The default Codex home is `~/.codex`. See [skill discovery](https://developers.openai.com/codex/skills/) and [global instructions](https://developers.openai.com/codex/guides/agents-md/).

A clean installation leaves `config.toml` alone. Upgrading an intact official 1.1.3 installation removes the old marked `live_task_progress` server registration and replaces the skill and instruction. Modified or conflicting installations require review. Keep your other tools and settings. The new launcher uses the installed copy, so you can remove the extracted folder after checking. Keep the version number for future removal.

## Uninstall

Finish active work, quit the app and open a terminal in an extracted copy of the same release. Use the same Python installation and profile.

```console
py -3 -I -B -S setup_panel.py uninstall --dry-run
py -3 -I -B -S setup_panel.py uninstall
```

The uninstaller checks for edits before removing the installed files and marked instruction. It leaves unrelated files alone. If you moved Python or edited an installed file, review the paths from the dry run. Remove only the matching launcher, skill, modules and the instruction between the matching `BEGIN Codex Task Panel` and `END Codex Task Panel` lines.

## Privacy and troubleshooting

- **Task data** travels through normal tool calls, which may appear in chat history. The launcher accepts steps only over standard input. The panel keeps its own state in memory and writes no task log. Never put secrets in labels.
- **Window matching** uses the local route in `.codex-global-state.sqlite`, titles in `session_index.jsonl` and Windows UI Automation. It checks geometry, focus and specific control names. It does not type, click or fetch editor values. To notice cancellation, it scans newly appended bytes of the matching session log for lifecycle events. Those bytes may contain message text. No data is uploaded by the panel.
- **No display** can mean desktop access was declined, the tool is unavailable, the route or title does not match, multiple conversations share a title, or there is no safe space. A receipt confirms input only. Check a new local chat with the window in front and no open menus.
- **Timeouts** protect against abandoned sessions. The first input is due within 90 seconds. After 75 seconds without an explicit update the active row can show a waiting state. With neither updates nor session activity the process expires after 3 minutes. It also expires after 30 minutes without a new snapshot even if the log keeps growing. The next live update can start a new panel.
- **Missing or edited files** stop installation. Use direct local paths. Avoid junctions, symlinks, hard links and synced directories. The launcher does not grant itself elevated access.

## Development

Run `py -3 -I -B -S test_panel.py` on Windows. Tests use temporary profiles, independent child processes and off-screen rendering. The [skill template](SKILL.md) shows the request format. Send a single JSON object with an ordered `steps` array and a line ending. Up to 16 steps are allowed. Exactly one must be active, waiting or blocked until all are complete. An empty list clears the panel and ends the process.

[Permission to use the panel](LICENSE)
