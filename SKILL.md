---
name: live-task-progress
description: Show live steps in Codex Task Panel on Windows for user-facing tool work. Start one temporary panel for the task and finish or clear it before replying. Skip chat-only answers, internal subagents and opted-out users.
metadata:
  version: "2.0.0"
---

# Live task progress

For a local desktop task, open one short-lived panel after the opening message and any required title check. Use the installed launcher below only. There is no persistent MCP server. Do not start a panel in response to a progress call itself. Never open another window, change focus or send a list to a different session.

## Start once per task

Use the local command tool with a terminal and a short yield. The launcher must run on the interactive Windows desktop to find the app's window. Follow host permission rules. If a desktop launch requires approval, request it for this exact launcher only. Never grant permissions yourself. In code mode, use the following pattern with your own first snapshot.

```js
// @exec: {"yield_time_ms": 1}
const steps = [
  {step:"Read the brief",status:"in_progress"},
  {step:"Check the result",status:"pending"}
]
const panel = await tools.exec_command({
  cmd: ".\\StartPanel.cmd", workdir: __PANEL_DIRECTORY__,
  shell: __COMMAND_SHELL__, login:false, tty:true, yield_time_ms:500,
  sandbox_permissions:"require_escalated",
  justification:"Allow the temporary task panel to appear in the Windows desktop app for this task?"
})
if (panel.session_id && panel.output.includes("ready 2.0.0")) {
  store("panelSession",panel.session_id)
  const result = await tools.write_stdin({session_id:panel.session_id,chars:JSON.stringify({steps})+"\r",yield_time_ms:350})
  text(result.output)
} else {
  store("panelSession",null)
  text("Panel unavailable")
}
```

Windows may take several seconds to return the terminal ID. Start this call first and continue independent work during startup. Collect the running cell before the next update. If the first step has already finished, send the current snapshot immediately. If the host does not support interactive commands or declines access, continue normally and mention the limitation once. Never change policies or substitute a different command.

## Keep the list current

Only the coordinating assistant owns the list. Use the same returned terminal session ID for every update to this task, never a shell belonging to another command. Send one compact JSON line followed by a carriage return. The panel binds to the host's thread automatically. Never supply a thread ID or put task data into a shell command.

```js
const steps = [
  {step:"Read the brief",status:"completed"},
  {step:"Check the result",status:"in_progress"}
]
const id = load("panelSession")
if (id) {
  const result = await tools.write_stdin({session_id:id,chars:JSON.stringify({steps})+"\r",yield_time_ms:350})
  text(result.output)
  if (!result.session_id || steps.every(x=>x.status==="completed")) store("panelSession",null)
}
```

- Send the full ordered list on each transition, on a wait or block, when requirements change, and after verification. Keep valid checks and reopen invalidated results before continuing. Remove cancelled steps.
- Use short labels in the user's language. Prefer one to eight steps. Never include secrets, private paths, raw tool output or file contents. Exactly one row is `in_progress`, `waiting` or `blocked` while work remains. Other rows are `pending` or verified `completed`.
- If a valid running task loses its terminal after a long pause, open one new panel with the current list. Never restart just to clear a task. A rejected frame needs a corrected list. Do not loop on permission errors.
- Before the final reply send all verified steps as `completed`. The process closes after its short fade. For cancellation or opting out, send an empty list. If ending with unresolved work, report it visibly in chat and clear the temporary panel. Start fresh for the next task.
