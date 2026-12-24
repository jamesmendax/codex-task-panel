# Codex Task Panel

See what Codex is working on without scrolling back through a long chat. A small, click-through checklist sits in the unused part of the **right summary pane** on Windows. When that space is full or closed, the current step moves into a free gap between the buttons below the message box.

| Summary pane | Composer toolbar |
| --- | --- |
| <img src="sidebar.png" width="300" alt="Two of four tasks complete, with Run the tests in progress"> | <img src="toolbar.png" width="276" alt="Compact Run the tests indicator with completion count"> |

Both examples use the Windows renderer with sample steps. In a narrow gap you may see just a count or a status icon. If neither location fits, the panel hides. It follows the foreground chat and fades away about three seconds after the last check.

## What works

- **Local Codex chats with tools** get a per-chat checklist when the assistant sends updates. The included skill and global instruction ask it to do this for tool work. They cannot force every model or project to comply.
- **Other chats in the same desktop app** may show a responding or approval indicator, or a step number when the app exposes one. A chat without local tools cannot supply its own detailed checklist. The local server must still be running.
- **Target** — the Windows desktop package `OpenAI.Codex_2p2nqsd0c76g0` running `ChatGPT.exe` or `Codex.exe`, with local MCP tools enabled. This independent add-on relies on that app's accessibility tree and local data format. Changes to either can hide the panel. It does not support a browser, the standalone CLI, macOS, Linux or unrelated ChatGPT packages.

## Install on Windows

1. Install standard **64-bit Python 3.11 or newer** with `pythonw.exe` and the Python launcher. No pip packages or administrator rights are needed. Use a regular user account.
2. [Download the ZIP](https://github.com/jamesmendax/codex-task-panel/archive/refs/heads/main.zip) and extract it to a **permanent local folder you control**. Avoid junctions, synced folders, network shares and virtual environments. The app runs Python files directly from this folder. Keep it in place.
3. Save your work and quit the desktop app. Open a terminal in the folder containing `setup_panel.py`. If you use a custom `CODEX_HOME`, make sure the terminal uses the same value as the desktop app.
4. Preview the paths, install and check the connection.

```console
py -3 -I -B -S setup_panel.py install --dry-run
py -3 -I -B -S setup_panel.py install
py -3 -I -B -S setup_panel.py check
```

Use `python` in place of `py -3` if it selects the right 64-bit installation. An initial check can report missing desktop data before the app has opened a local chat. The server check verifies the tool connection separately from on-screen placement.

5. Restart the app, open a **new local Codex chat** in a project and try this prompt. Allow the local tool if the app asks.

> Use the live-task-progress skill. Plan three steps, list the top-level files, read the README and summarise the installation. Update the panel before each step and after verification. Do not change any files.

Keep the window in front. Open the right summary pane if you want the full list. For a compact view, close the pane and make the window wide enough to leave space between the toolbar buttons.

## What changes on disk

The installer checks for conflicts and parses the proposed TOML before writing. It adds marked sections to two files and installs one skill. Existing settings outside the sections are preserved. Repeating the same installation makes no changes.

| Location | Purpose |
| --- | --- |
| `$CODEX_HOME/config.toml` | Launch the local `live_task_progress` server over standard input and output. |
| `$CODEX_HOME/AGENTS.md` | Request updates across projects. If a nonempty global `AGENTS.override.md` takes precedence, that file gets the instruction instead. |
| `~/.agents/skills/live-task-progress/SKILL.md` | Explain when to call `set_tasks` and how to keep the list current. |

Here `~` is your Windows profile. The default Codex home is `~/.codex`. See the official guides to [MCP configuration](https://developers.openai.com/codex/mcp/), [skill discovery](https://developers.openai.com/codex/skills/) and [global instructions](https://developers.openai.com/codex/guides/agents-md/).

## Uninstall or update

Quit the app first. From the original folder, using the same Python installation, run

```console
py -3 -I -B -S setup_panel.py uninstall --dry-run
py -3 -I -B -S setup_panel.py uninstall
```

Restart the app. You can now delete the extracted folder. To upgrade, uninstall the old copy before installing a new download. If a managed section has changed or the original folder is gone, review the files above. Remove only the sections between the matching `BEGIN Codex Task Panel` and `END Codex Task Panel` lines and the matching installed skill. Preserve your other settings.

## Privacy and troubleshooting

The server has no network listener, telemetry, package downloads or separate task log. Task labels travel through the host's normal tool calls and may appear in chat history. Keep them free of secrets. Windows UI Automation checks window identity, control bounds, specific button names and status signals. The overlay does not type, click, read editor values or modify the desktop app.

To avoid showing another conversation's list, the server reads the last route from `.codex-global-state.sqlite` and looks up the local chat title in `session_index.jsonl`. It scans newly appended bytes of a matching session log for lifecycle events to dismiss stale work. Those bytes can include message text. The panel keeps only short-lived state in memory and sends none of that file data out over the network.

- **No tool** — run `check`, compare the displayed home with the app's home, check whether local MCP servers are allowed and restart in a new chat. A project can override global instructions.
- **Tool responds but nothing appears** — check both desktop data files, focus one supported window and allow enough space. Duplicate chat titles, menus, missing accessibility information or an unfamiliar layout can prevent a confident match. An accepted update does not guarantee that pixels were displayed.
- **No recent update** — the panel marks inactive work as waiting after 75 seconds and drops it after 15 minutes without a signal. Ask the assistant to resend its full list.
- **Setup stops** — inspect the reported path. Resolve duplicate `live_task_progress` server or `live-task-progress` skill entries before trying again. Avoid editing the marked blocks while setup runs.

## Development

Run `py -3 -I -B -S test_panel.py` on Windows. The tests use a disposable profile and synthetic steps. The server accepts up to 16 ordered rows with one active, waiting or blocked row until all are complete. An empty array clears the current chat. See [SKILL.md](SKILL.md) for a sample request.

[Permission to use the panel](LICENSE)
