"""Local Codex stdio tool for one live task list per chat. No network or file output."""
import os
import sys

if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
    raise SystemExit("Run this tool with Python -I -B -S.")

from pathlib import Path
import json
from queue import Full

HERE = Path(__file__).absolute().parent
if os.name != "nt" or sys.maxsize <= 2**32:
    raise SystemExit("Codex Task Panel requires 64-bit Python on Windows.")
if len(HERE.drive) != 2 or HERE.resolve(strict=True) != HERE:
    raise SystemExit("Use a direct local folder for the panel.")
for folder in (HERE, *HERE.parents):
    if folder.lstat().st_file_attributes & 0x400:
        raise SystemExit("Indirect startup directory.")
for file in ("desktop_chat.py", "activity.py", "codex_window.py", "painting.py", "placement.py", "accessibility.py", "panel.py", "progress_server.py"):
    script = HERE / file
    if script.lstat().st_file_attributes & 0x400 or script.resolve(strict=True) != script or script.stat().st_nlink != 1:
        raise SystemExit("Invalid tool file.")
sys.path.append(str(HERE))
from activity import Update, STATES

VERSION = "1.1.3"
NAME = "live_task_progress"
PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
LIMIT = 262144
TOOL = {
    "name": "set_tasks",
    "title": "Update task progress",
    "description": (
        "Update this chat's independent task list in the right summary panel of the ChatGPT desktop app or a free toolbar gap. Send a complete ordered snapshot "
        "before command work, on step changes, on waits or failures, and once verified. Any user correction, added "
        "requirement or cancellation needs an immediate revised snapshot before continuing. Retain verified results "
        "that still apply. Remove superseded work and reopen affected checks. Use short user-facing "
        "labels without sensitive content. Keep one in_progress, waiting or blocked row until all are completed. "
        "Use an empty list to dismiss cancelled work. No files, external services or commands are changed."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array", "maxItems": 16,
                "items": {
                    "type": "object",
                    "properties": {
                        "step": {"type": "string", "minLength": 1, "maxLength": 96},
                        "status": {"type": "string", "enum": list(STATES)}
                    },
                    "required": ["step", "status"], "additionalProperties": False,
                },
            },
            "thread_id": {"type": "string", "description": "Only if host metadata is unavailable. Current Codex thread UUID."},
        },
        "required": ["steps"], "additionalProperties": False,
    },
    "annotations": {"destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
}


def pack(message, error=False):
    return {"content": [{"type": "text", "text": message}], "isError": error}


class Service:
    def __init__(self):
        self.controller = None

    def close(self):
        if self.controller:
            self.controller.close()

    def desktop(self):
        if os.environ.get("LIVE_TASK_DESKTOP") != "1":
            return
        try:
            from panel import Controller
            panel = self.controller or Controller()
            if panel.enable_desktop():
                self.controller = panel
        except (OSError, RuntimeError, ImportError):
            # Losing the optional desktop observer must not block explicit updates.
            return

    def call(self, params):
        if params.get("name") != TOOL["name"]:
            return pack("Unknown progress tool.", True)
        try:
            value = Update.parse(params.get("_meta"), params.get("arguments"))
        except (TypeError, ValueError) as error:
            return pack(str(error), True)
        try:
            if not self.controller:
                self.desktop()
            if not self.controller:
                from panel import Controller
                self.controller = Controller()
            self.controller.publish(value)
            if not value.rows:
                return pack("Cleared the current docked list.")
            done = sum(1 for _, state in value.rows if state == "completed")
            return pack("Accepted %d of %d completed. Updated the list for this chat only." %
                        (done, len(value.rows)))
        except (Full, OSError, RuntimeError, ImportError):
            return pack("The local display is unavailable. Continue the underlying task.", True)

    def request(self, request):
        if not isinstance(request, dict):
            return self.error(None, -32600, "Invalid request")
        marker = request.get("id")
        method = request.get("method")
        if request.get("jsonrpc") != "2.0" or not isinstance(method, str):
            return self.error(marker, -32600, "Invalid request")
        if "id" not in request:
            if method == "notifications/initialized":
                self.desktop()
            return None
        params = request.get("params", {})
        if not isinstance(params, dict):
            return self.error(marker, -32602, "Expected object parameters")
        if method == "initialize":
            version = params.get("protocolVersion")
            answer = {
                "protocolVersion": version if version in PROTOCOLS else PROTOCOLS[-1],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": NAME, "version": VERSION, "title": "Live Task Progress"},
            }
        elif method == "ping":
            answer = {}
        elif method == "tools/list":
            answer = {"tools": [TOOL]}
        elif method == "tools/call":
            answer = self.call(params)
        elif method == "resources/list":
            answer = {"resources": []}
        elif method == "resources/templates/list":
            answer = {"resourceTemplates": []}
        elif method == "prompts/list":
            answer = {"prompts": []}
        else:
            return self.error(marker, -32601, "Method not found")
        return {"jsonrpc": "2.0", "id": marker, "result": answer}

    @staticmethod
    def error(marker, code, message):
        return {"jsonrpc": "2.0", "id": marker, "error": {"code": code, "message": message}}


def serve(source, output):
    server = Service()
    try:
        while True:
            line = source.readline(LIMIT+1)
            if not line:
                break
            if len(line) > LIMIT:
                while line and not line.endswith(b"\n"):
                    line = source.readline(LIMIT+1)
                response = server.error(None, -32600, "Request too large")
            else:
                try:
                    response = server.request(json.loads(line))
                except (ValueError, RecursionError, TypeError):
                    response = server.error(None, -32700, "Invalid JSON")
                except Exception:
                    response = server.error(None, -32603, "Progress request failed")
            if response is not None:
                output.write(json.dumps(response,ensure_ascii=True,separators=(",", ":")).encode("ascii")+b"\n")
                output.flush()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    finally:
        server.close()


if __name__ == "__main__":
    serve(sys.stdin.buffer, sys.stdout.buffer)
