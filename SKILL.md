---
name: live-task-progress
description: Show live steps for this conversation in Codex Task Panel. Use for tool calls, commands and multi-step work in local desktop chats, unless the user opts out. Skip internal subagents and chat-only answers.
metadata:
  version: "1.1.3"
---

# Live task progress

Use the local `live_task_progress` server's `set_tasks` tool. In code mode its name is `mcp__live_task_progress__set_tasks`. One coordinating assistant owns the list. Keep normal progress messages for findings and important decisions.

1. Before tool work, send the full ordered list of short, concrete outcomes in the user's language. Include verification. Prefer one to eight steps. Leave out secrets, private paths, file contents and raw output.
2. Resend the complete list on each transition. Use `completed` for verified results and `pending` for future work. Mark exactly one current row `in_progress`, `waiting` or `blocked` until everything is complete. Use `waiting` for an actual dependency and `blocked` for work that cannot proceed. Keep running operations in progress.
3. When requirements change, update the list before continuing. Keep valid results, reopen invalidated checks and remove obsolete items. Never mark cancelled work complete. Send an empty list to dismiss cancelled work or when the user hides the panel.
4. When every result is verified, send all rows as `completed` before the final reply. Leave unresolved work visibly unfinished. Start a new list on the next request.
5. Let the host identify the chat. Supply `thread_id` only after a missing-metadata error and only if you know this exact thread's UUID. Never guess. If unavailable, continue the task and mention the limitation once. Do not open a new window or change focus.

Example input

```json
{"steps":[{"step":"Read the guide","status":"completed"},{"step":"Check examples","status":"in_progress"},{"step":"Report findings","status":"pending"}]}
```
