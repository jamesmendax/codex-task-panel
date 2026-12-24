# Antigravity Task Panel (`antigravity` branch)

Live, click-through task progress for the Windows **Antigravity 2.0** desktop app.

![Antigravity Task Panel overview and composer preview](preview.png)

| Right `Overview` rail | Composer toolbar | Light theme |
| :---: | :---: | :---: |
| <img src="sidebar.png" width="280" alt="Two of four tasks complete below Overview"> | <img src="toolbar.png" width="280" alt="Compact running pill with 2 / 4 counter"> | <img src="sidebar-light.png" width="280" alt="Light theme rail card"> |

### Side-by-side with Codex Task Panel (`main`)

![Codex vs Antigravity real GDI+ rendering comparison](compare.png)

- **Zero extra clicks**: When the right `Overview` card is open with free vertical space below it, a full checklist card aligns directly underneath `Overview`. When an Artifact/Preview document opens in the right pane or the pane closes, the active step moves into the open gap in the composer toolbar below the message box.
- **Zero idle memory**: No persistent MCP server or background daemon stays alive when idle. Antigravity lifecycle hooks spawn one lightweight `pythonw.exe -I -B -S` overlay only while work is active, then the overlay fades out ~3.2 s after completion (+2.0 s grace) and exits automatically (also exits if Antigravity closes or after 15 minutes without updates).
- **Native data source**: Reads Antigravity's own `hooks.json` events (`SessionStart`, `PreInvocation`, `PostToolUse`, `PostInvocation`, `Stop` — **never** registers `PreToolUse`, so approval policies are untouched) plus the local `transcript.jsonl` / `transcript_full.jsonl` tail for built-in `update_steps` / `update_focus`.
- **No overlap & bilingual**: Python-side truncation measures full candidate strings (including ellipsis and mixed CJK/Latin font fallback) with a guaranteed 12 px gap before the completion counter.

## Requirements

- Windows with **64-bit Python 3.11 or newer** including `pythonw.exe`.
- No pip packages, administrator rights, or network listeners are required.

## Install

```console
py -3 -I -B -S -X utf8 setup_panel.py probe
py -3 -I -B -S -X utf8 setup_panel.py install --dry-run --with-rule
py -3 -I -B -S -X utf8 setup_panel.py install --with-rule
py -3 -I -B -S -X utf8 setup_panel.py check
```

Pass `--data-dir <path>` (or set `AGY_PANEL_DATA`) if you want runtime state, backups, and optional `anchors.json` stored outside `%LOCALAPPDATA%\antigravity-task-panel`.

Optional calibration settings live in `<data_dir>\anchors.json`:

- `mode`: `"auto"` (default) | `"strip_only"` | `"rail_only"` | `"corner"`
- `theme`: `"auto"` (default) | `"dark"` | `"light"`
- `allow_corner_fallback`: `false`
- `overview_gap`: `12`
- `toolbar_max_width`: `380`

## Uninstall

```console
py -3 -I -B -S -X utf8 setup_panel.py uninstall --dry-run
py -3 -I -B -S -X utf8 setup_panel.py uninstall
```

Only the `"antigravity-task-panel"` key in `~/.gemini/config/hooks.json` and `~/.gemini/config/rules/live-task-panel.md` are removed; other hooks (such as `ai-memory`) and rules remain intact. Backups are saved under `<data_dir>\backups\`.

## Privacy

No network listener, telemetry, or external packages. `hook_bridge.py` strips `lastUserInput`, raw `CommandLine`, and full file contents, persisting only minimal per-conversation state (`conversationId`, timestamp, status, short tool label/basename, transcript path) while active, and prunes expired state files automatically.

## Tests

Run the full Windows test suite (18 checks covering install/uninstall/conflicts, hook CLI subprocess protocol & secret stripping, real-time appear/update/stale/fade/disappear lifecycle, Overview rail & composer toolbar placement, anti-flicker cache, mixed CJK/Latin truncation, dual-theme native GDI+ rendering, live Win32 `Popup` window flags, and real daemon auto-exit):

```console
py -3 -I -B -S -X utf8 test_panel.py -v
```

[Permission to use the panel](LICENSE)
