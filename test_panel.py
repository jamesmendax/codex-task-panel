"""Windows checks with a temporary profile. No desktop input or network calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).absolute().parent
sys.path.extend([str(ROOT), str(ROOT / "scripts")])
import setup_panel as setup
from activity import Activity, Update, clean_rows, identity, parse_routes
from painting import Drawing, stop
from placement import Anchor, rail, toolbar

CHAT = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"
TASK = {"step": "Test placement", "status": "in_progress"}


class Install(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="panel-test-")
        self.addCleanup(folder.cleanup)
        self.user = Path(folder.name) / "Example User"
        self.home = self.user / "Custom Home"
        self.home.mkdir(parents=True)
        self.conf = self.home / "config.toml"
        self.notes = self.home / "AGENTS.md"
        self.override = self.home / "AGENTS.override.md"
        self.skill = self.user / ".agents" / "skills" / setup.SKILL / "SKILL.md"
        self.env = dict(os.environ, USERPROFILE=str(self.user), HOME=str(self.user),
                        CODEX_HOME=str(self.home), LIVE_TASK_HOME=str(self.home),
                        LIVE_TASK_DESKTOP="0")

    def call(self, *options):
        result = subprocess.run([sys.executable, "-I", "-B", "-S", "-X", "utf8",
                                 str(ROOT / "setup_panel.py"), *options],
                                capture_output=True, env=self.env, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_clean_install_check_repeat_and_remove(self):
        self.call("install", "--dry-run")
        self.assertFalse(self.conf.exists() or self.skill.exists())
        self.call("install")
        self.assertIn(b"Server OK", self.call("check"))
        self.assertEqual(self.skill.read_bytes(), (ROOT / "SKILL.md").read_bytes())
        self.assertIn(b"Already", self.call("install"))
        self.call("uninstall")
        self.assertFalse(any(p.exists() for p in [self.conf, self.notes, self.skill]))
        self.assertIn(b"Already", self.call("uninstall"))

    def test_keep_user_edits_and_override(self):
        initial = b'[mcp_servers.other]\r\ncommand = "other"'
        self.conf.write_bytes(initial)
        self.notes.write_bytes(b"Global notes")
        self.override.write_bytes(b"My rules\r\n")
        self.call("install")
        self.assertIn(b"BEGIN Codex Task Panel", self.override.read_bytes())
        self.conf.write_bytes(self.conf.read_bytes() + b"\r\n# keep me")
        self.call("uninstall")
        self.assertEqual(self.conf.read_bytes(), initial + b"\r\n# keep me")
        self.assertEqual(self.notes.read_bytes(), b"Global notes")
        self.assertEqual(self.override.read_bytes(), b"My rules\r\n")

    def test_existing_server_is_preserved(self):
        initial = b'[mcp_servers.live_task_progress]\ncommand = "mine"'
        self.conf.write_bytes(initial)
        with self.assertRaises(ValueError):
            setup.plan(self.home, self.user)
        self.assertEqual(self.conf.read_bytes(), initial)
        self.assertFalse(self.notes.exists())

    def test_existing_skill_is_preserved(self):
        self.skill.parent.mkdir(parents=True)
        self.skill.write_bytes(b"Mine")
        with self.assertRaises(ValueError):
            setup.plan(self.home, self.user)
        self.assertEqual(self.skill.read_bytes(), b"Mine")
        self.assertFalse(self.conf.exists())

    def test_edited_block_stops_removal(self):
        setup.apply(setup.plan(self.home, self.user))
        self.notes.write_bytes(self.notes.read_bytes().replace(b"Skip", b"Keep"))
        with self.assertRaises(ValueError):
            setup.plan(self.home, self.user, True)
        self.assertTrue(self.conf.exists())

    def test_roll_back_on_conflict(self):
        self.conf.write_bytes(b"# existing")
        changes = setup.plan(self.home, self.user)
        self.notes.write_bytes(b"Concurrent edit")
        with self.assertRaises(ValueError):
            setup.apply(changes)
        self.assertEqual(self.conf.read_bytes(), b"# existing")
        self.assertEqual(self.notes.read_bytes(), b"Concurrent edit")

    def test_protocol_and_window_worker(self):
        def send(steps):
            return ("tools/call", {"name": "set_tasks", "_meta": {"threadId": CHAT},
                                   "arguments": {"steps": steps}})
        messages = [("initialize", {"protocolVersion": "2025-06-18"}),
                    ("tools/list", {}), send([TASK]), send([TASK, TASK]),
                    send([dict(TASK, status="completed")]), send([])]
        payload = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": v})
                          + "\n" for i, (m, v) in enumerate(messages))
        result = subprocess.run([sys.executable, "-I", "-B", "-S", "-u", "-X", "utf8",
                                 str(setup.SERVER)], input=payload.encode(),
                                capture_output=True, env=self.env, timeout=12, check=True)
        answers = [json.loads(row)["result"] for row in result.stdout.splitlines()]
        self.assertEqual(answers[0]["serverInfo"]["version"], "1.1.3")
        self.assertEqual(answers[1]["tools"][0]["name"], "set_tasks")
        self.assertEqual([x["isError"] for x in answers[2:]], [False, True, False, False])


class Display(unittest.TestCase):
    def test_identity_and_routes(self):
        with self.assertRaises(ValueError):
            identity({"threadId": CHAT}, OTHER)
        self.assertEqual(identity({"x-codex-turn-metadata": {"thread_id": CHAT}})[0], CHAT)
        self.assertEqual(parse_routes([(json.dumps("/local/" + CHAT),),
                                       (json.dumps("/c/example"),)]), ({CHAT}, {"example"}))

    def test_invalid_rows(self):
        for rows in ([TASK] * 17, [TASK, TASK], [dict(TASK, status="pending")],
                     [dict(TASK, step="two\nlines")], [dict(TASK, step="\u202erow")]):
            with self.assertRaises(ValueError):
                clean_rows(rows)

    def test_stale_and_finished(self):
        with patch("activity.event_file", return_value=None):
            live = Activity(Update(CHAT, "", clean_rows([TASK]), 0))
            done = Activity(Update(CHAT, "", (("Step", "completed"),), 0))
        self.assertEqual(live.display(76)[0][1], "waiting")
        self.assertFalse(live.display(901))
        self.assertFalse(done.display(4))
        self.assertTrue(done.display(1))

    def test_rail_and_toolbar(self):
        anchor = Anchor(CHAT, (30, 400, 600, 445), 1, False, True, False)
        items = [(50000, (660, 20, 740, 60), "", "group/summary-panel-item", ""),
                 (50026, (650, 20, 900, 180), "", "overscroll-contain", "group")]
        self.assertEqual(rail(anchor, (640, 0, 960, 620), items).form, "rail")
        self.assertIsNone(rail(anchor, (640, 0, 960, 220), items))
        self.assertIsNone(rail(anchor, (640, 0, 960, 620), items + [(50004, anchor.editor, "", "", "")]))
        bar = [(50004, anchor.editor, "", "", "textbox"),
               (50000, (30, 460, 60, 488), "", "button-composer", ""),
               (50000, (570, 460, 600, 488), "", "button-composer", "")]
        bounds = (20, 395, 610, 490)
        spot = toolbar(anchor, bounds, bar)
        self.assertEqual(spot.form, "strip")
        self.assertGreater(spot.base - spot.maximum, anchor.editor[3])
        self.assertIsNone(toolbar(anchor, bounds, bar + [(50000, (60, 460, 570, 488), "", "", "")]))

    def test_native_rendering(self):
        rows = (("Read", "completed"), ("Test", "running"), ("Report", "pending"))
        try:
            for mode, width in [("rail", 260), ("strip", 280), ("strip", 74), ("strip", 27)]:
                drawing = Drawing(rows, width, 240, 1.5, form=mode)
                try:
                    drawing.frame(.4, .1)
                    self.assertGreater(drawing.surface.w, 0)
                    self.assertTrue(drawing.active)
                finally:
                    drawing.close()
        finally:
            stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
