"""Windows checks with a temporary profile. No desktop input or network calls."""
import io
import json
import hashlib
import sqlite3
import time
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
import activity
import progress_session
from activity import Activity, Update, clean_rows, decode, parse_routes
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
                        CODEX_THREAD_ID=CHAT)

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
        self.assertIn(b"started and exited", self.call("check"))
        self.assertFalse(self.conf.exists())
        self.assertEqual(self.skill.read_bytes(), setup.skill_text(self.skill.parent))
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
        self.assertTrue(self.skill.exists())

    def test_roll_back_on_conflict(self):
        self.conf.write_bytes(b"# existing")
        changes = setup.plan(self.home, self.user)
        self.notes.write_bytes(b"Concurrent edit")
        with self.assertRaises(ValueError):
            setup.apply(changes)
        self.assertEqual(self.conf.read_bytes(), b"# existing")
        self.assertEqual(self.notes.read_bytes(), b"Concurrent edit")

    def test_upgrade_without_overwriting_other_settings(self):
        original = b'[mcp_servers.other]\ncommand = "other"'
        body = '[mcp_servers.live_task_progress]\nargs = ["progress_server.py"]'
        self.conf.write_bytes(setup.managed(original, body, False, False))
        self.notes.write_bytes(setup.managed(b"Global notes", setup.LEGACY_POLICY, True, False))
        self.skill.parent.mkdir(parents=True)
        self.skill.write_bytes(b"old test skill")
        with patch.object(setup, "LEGACY_SKILL", hashlib.sha256(self.skill.read_bytes()).hexdigest()):
            setup.apply(setup.plan(self.home, self.user))
        self.assertEqual(self.conf.read_bytes(), original)
        self.assertNotIn(b"set_tasks", self.notes.read_bytes())
        self.assertIn(b"StartPanel.cmd", self.skill.read_bytes())
        setup.apply(setup.plan(self.home, self.user, True))
        self.assertEqual(self.notes.read_bytes(), b"Global notes")
        self.assertFalse(self.skill.parent.exists())

    def test_rollback_on_failed_launch(self):
        def fail():
            raise OSError("Launch failed")
        self.notes.write_bytes(b"My instructions")
        with self.assertRaises(OSError):
            setup.apply(setup.plan(self.home, self.user), fail)
        self.assertEqual(self.notes.read_bytes(), b"My instructions")
        self.assertFalse(self.skill.exists())

    def test_edited_launcher_is_preserved(self):
        setup.apply(setup.plan(self.home, self.user))
        cmd = self.skill.with_name("StartPanel.cmd")
        cmd.write_bytes(b"custom command")
        with self.assertRaises(ValueError):
            setup.plan(self.home, self.user, True)
        self.assertEqual(cmd.read_bytes(), b"custom command")

    def test_no_task_rejected_and_repeat_start(self):
        cmd = [sys.executable, "-I", "-B", "-S", "-u", "-X", "utf8", str(setup.SERVER)]
        failed = subprocess.run(cmd, env={**self.env, "CODEX_THREAD_ID": ""}, input=b"",
                                capture_output=True, timeout=10)
        self.assertNotEqual(failed.returncode, 0)
        for _ in range(3):
            request = b'{"steps":42}\n' + json.dumps({"steps": [TASK]}).encode() + b'\r{"steps":[]}\r'
            result = subprocess.run(cmd, env=self.env, input=request, capture_output=True,
                                    timeout=10, check=True)
            self.assertIn(b"rejected", result.stdout)
            self.assertIn(b"accepted 0/1", result.stdout)
            self.assertIn(b"cleared", result.stdout)
            self.assertNotIn(TASK["step"].encode(), result.stdout)

    def child(self, thread):
        proc = subprocess.Popen([sys.executable, "-I", "-B", "-S", "-u", "-X", "utf8",
                                 str(setup.SERVER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env={**self.env, "CODEX_THREAD_ID": thread})
        def cleanup():
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                stream.close()
        self.addCleanup(cleanup)
        return proc

    def test_concurrent_cancel_and_finish(self):
        first, second = self.child(CHAT), self.child(OTHER)
        frame = json.dumps({"steps": [TASK]}).encode() + b"\n"
        for proc in (first, second):
            proc.stdin.write(frame)
            proc.stdin.flush()
        first.stdin.write(b'{"steps":[]}\r')
        first.stdin.flush()
        self.assertEqual(first.wait(timeout=10), 0)
        self.assertIsNone(second.poll())
        second.stdin.write(frame.replace(b"in_progress", b"completed"))
        second.stdin.flush()
        self.assertEqual(second.wait(timeout=10), 0)
        self.assertIn(b"cleared", first.stdout.read())
        self.assertIn(b"accepted 1/1", second.stdout.read())

    def test_host_disconnect(self):
        proc = self.child(CHAT)
        proc.stdin.write(json.dumps({"steps": [TASK]}).encode() + b"\n")
        proc.stdin.close()
        self.assertEqual(proc.wait(timeout=8), 0)
        self.assertIn(b"accepted 0/1", proc.stdout.read())

    def test_routes_refresh_when_data_changes(self):
        file = self.home / ".codex-global-state.sqlite"
        db = sqlite3.connect(file)
        with patch.object(activity, "HOME", self.home):
            try:
                db.execute("CREATE TABLE settings (key,value)")
                for key in [CHAT, OTHER]:
                    db.execute("DELETE FROM settings")
                    db.execute("INSERT INTO settings VALUES ('desktop-last-route-v1',?)",
                               (json.dumps("/local/" + key),))
                    db.commit()
                    os.utime(file, (time.time(), time.time() + (1 if key == OTHER else 0)))
                    self.assertEqual(activity.window_routes(), {key})
            finally:
                db.close()

    def test_cancel_event_ends_session(self):
        sample = self.home / "example.jsonl"
        sample.write_bytes(b"")
        with patch("activity.event_file", return_value=sample):
            task = Activity(Update(CHAT, OTHER, clean_rows([TASK]), 0))
        event = json.dumps({"timestamp":"2026-01-01T00:00:00Z","type":"event_msg",
                            "payload":{"type":"turn_aborted","turn_id":OTHER}}, separators=(",", ":")).encode()
        sample.write_bytes(event[:45])
        task.observe(1)
        self.assertFalse(task.expired(1))
        with sample.open("ab") as f:
            f.write(event[45:]+b"\n")
        task.observe(2)
        self.assertTrue(task.expired(2))


class Display(unittest.TestCase):
    def test_frames_cannot_target_another_thread(self):
        with self.assertRaises(ValueError):
            decode(json.dumps({"steps": [TASK], "thread_id": OTHER}), CHAT)
        valid = decode(json.dumps({"steps": [TASK]}), CHAT)
        self.assertEqual(valid.thread, CHAT)
        self.assertEqual(parse_routes([(json.dumps("/local/" + CHAT),),
                                       (json.dumps("/c/example"),)]), ({CHAT}, {"example"}))

    def test_oversize_recovery(self):
        frames = []
        progress_session.receive(io.BytesIO(b"x"*22000+b'\r\n{"steps":[]}\n'), frames.append)
        self.assertEqual(frames, [b"!", b'{"steps":[]}', None])

    def test_task_deadlines(self):
        with patch("activity.event_file", return_value=None):
            task = Activity(Update(CHAT, "", clean_rows([TASK]), 0))
        self.assertTrue(task.expired(activity.EXPIRE + 1))
        task.signal = activity.MAX_AGE
        self.assertTrue(task.expired(activity.MAX_AGE + 1))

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
