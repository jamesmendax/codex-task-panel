"""Windows test suite for Antigravity Task Panel (isolated temp profiles, no network)."""
from __future__ import annotations

import ctypes as c
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
sys.path.extend([str(SCRIPTS), str(ROOT)])

import config_paths
import hook_bridge
import painting
import panel
import placement
import setup_panel as setup
import transcript_state as ts

CHAT = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"
BAD_ID = "not-a-uuid"


class Install(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="agy-panel-test-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.gemini_cfg = self.root / "gemini-config"
        self.data_dir = self.root / "panel-data"
        self.hooks_file = self.gemini_cfg / "hooks.json"
        self.rule_file = self.gemini_cfg / "rules" / "live-task-panel.md"
        self.env = dict(
            os.environ,
            AGY_GEMINI_CONFIG=str(self.gemini_cfg),
            AGY_PANEL_DATA=str(self.data_dir),
            AGY_PANEL_AUTOSTART="0",
            AGY_PANEL_WAKE_EVENT=rf"Local\AntigravityTaskPanel.TestWake.{os.getpid()}",
        )

    def run_cli(self, *args, expect_code=0):
        res = subprocess.run(
            [sys.executable, "-I", "-B", "-S", "-X", "utf8", str(ROOT / "setup_panel.py"), *args],
            capture_output=True,
            env=self.env,
            timeout=20,
        )
        self.assertEqual(res.returncode, expect_code, res.stderr.decode("utf-8", "replace") + res.stdout.decode("utf-8", "replace"))
        return res.stdout.decode("utf-8", "replace")

    def test_clean_install_check_repeat_and_uninstall(self):
        self.assertIn("dry-run", self.run_cli("install", "--dry-run", "--with-rule"))
        self.assertFalse(self.hooks_file.exists())
        self.assertFalse(self.rule_file.exists())

        self.run_cli("install", "--with-rule")
        self.assertTrue(self.hooks_file.is_file())
        self.assertTrue(self.rule_file.is_file())
        self.assertIn("Server OK", self.run_cli("check"))

        # Repeat install is idempotent.
        self.assertIn("Already installed", self.run_cli("install", "--with-rule"))

        # Uninstall dry-run preserves files.
        self.assertIn("dry-run", self.run_cli("uninstall", "--dry-run"))
        self.assertTrue(self.hooks_file.is_file())
        self.assertTrue(self.rule_file.is_file())

        # Uninstall removes managed key and rule.
        self.run_cli("uninstall")
        self.assertFalse(self.rule_file.exists())
        self.assertNotIn(setup.HOOK_KEY, json.loads(self.hooks_file.read_text(encoding="utf-8")))
        self.assertIn("Already uninstalled", self.run_cli("uninstall"))

    def test_preserves_other_hooks_and_creates_backup(self):
        self.gemini_cfg.mkdir(parents=True)
        existing = {"ai-memory": {"Stop": [{"type": "command", "command": "ai-memory.exe"}]}}
        self.hooks_file.write_text(json.dumps(existing, indent=2), encoding="utf-8")

        self.run_cli("install")
        saved = json.loads(self.hooks_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["ai-memory"], existing["ai-memory"])
        self.assertIn(setup.HOOK_KEY, saved)
        self.assertNotIn("PreToolUse", saved[setup.HOOK_KEY])
        backups = list((self.data_dir / "backups").glob("hooks.json.*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), existing)

    def test_refuses_corrupt_hooks_json(self):
        self.gemini_cfg.mkdir(parents=True)
        bad = "{not valid json"
        self.hooks_file.write_text(bad, encoding="utf-8")
        out = self.run_cli("install", expect_code=1)
        self.assertIn("ERROR", out)
        self.assertEqual(self.hooks_file.read_text(encoding="utf-8"), bad)
        out_un = self.run_cli("uninstall", expect_code=1)
        self.assertIn("ERROR", out_un)
        self.assertEqual(self.hooks_file.read_text(encoding="utf-8"), bad)

    def test_uninstall_keeps_unrelated_hooks_and_user_rules(self):
        other_rule = self.gemini_cfg / "rules" / "custom-user.md"
        other_rule.parent.mkdir(parents=True)
        other_rule.write_text("keep me", encoding="utf-8")
        self.hooks_file.write_text(json.dumps({"other-hook": {"Stop": []}}), encoding="utf-8")

        self.run_cli("install", "--with-rule")
        self.run_cli("uninstall")
        self.assertEqual(json.loads(self.hooks_file.read_text(encoding="utf-8")), {"other-hook": {"Stop": []}})
        self.assertEqual(other_rule.read_text(encoding="utf-8"), "keep me")
        self.assertFalse(self.rule_file.exists())

    def test_hook_bridge_cli_subprocess_protocol(self):
        cases = [
            b'{"hookEventName":"SessionStart","conversationId":"' + CHAT.encode() + b'"}',
            "\ufeff".encode("utf-8") + json.dumps({
                "hookEventName": "PostToolUse",
                "conversationId": CHAT,
                "lastUserInput": "TOP_SECRET_USER_TEXT",
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "curl -H 'Bearer TOP_SECRET_TOKEN'", "toolSummary": "运行检查"},
                },
            }).encode("utf-8"),
            b"{invalid json",
            json.dumps({"hookEventName": "PostToolUse", "conversationId": BAD_ID}).encode("utf-8"),
            json.dumps({"hookEventName": "PostToolUse", "conversationId": CHAT, "error": "exit 1"}).encode("utf-8"),
            json.dumps({"hookEventName": "PostInvocation", "conversationId": CHAT}).encode("utf-8"),
            json.dumps({"hookEventName": "Stop", "conversationId": CHAT, "terminationReason": "NO_TOOL_CALL"}).encode("utf-8"),
        ]
        for payload in cases:
            res = subprocess.run(
                [sys.executable, "-I", "-B", "-S", "-X", "utf8", str(SCRIPTS / "hook_bridge.py")],
                input=payload,
                capture_output=True,
                env=self.env,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", "replace"))
            self.assertEqual(json.loads(res.stdout.decode("utf-8")), {})

        state_file = self.data_dir / "state" / f"{CHAT}.json"
        raw = state_file.read_text(encoding="utf-8")
        self.assertNotIn("TOP_SECRET", raw)
        self.assertEqual(json.loads(raw)["status"], "done")
        self.assertEqual(list((self.data_dir / "state").glob("*.tmp")), [])
        self.assertFalse((self.data_dir / "state" / f"{BAD_ID}.json").exists())

    def test_hook_bridge_strips_control_and_bidi_chars(self):
        rec = hook_bridge.process_payload(
            {
                "hookEventName": "PostToolUse",
                "conversationId": CHAT,
                "toolCall": {
                    "name": "run_command",
                    "args": {"toolSummary": "步骤\n换行\u202e反转" + ("甲" * 100)},
                },
            },
            state_dir=self.data_dir / "state",
            now=100.0,
        )
        self.assertNotIn("\n", rec["toolHint"])
        self.assertNotIn("\u202e", rec["toolHint"])
        self.assertLessEqual(len(rec["toolHint"]), 64)

    def test_chinese_tool_fallback_and_ignores_meta_tools(self):
        rec = hook_bridge.process_payload(
            {
                "hookEventName": "PostToolUse",
                "conversationId": CHAT,
                "toolCall": {"name": "some_future_english_tool", "args": {}},
            },
            state_dir=self.data_dir / "state",
            now=100.0,
        )
        self.assertEqual(rec["toolHint"], "执行工具")
        rec2 = hook_bridge.process_payload(
            {
                "hookEventName": "PostToolUse",
                "conversationId": CHAT,
                "toolCall": {"name": "update_steps", "args": {}},
            },
            state_dir=self.data_dir / "state",
            now=101.0,
        )
        self.assertEqual(rec2["toolHint"], "执行工具")
        tf = self.dir_unused if hasattr(self, "dir_unused") else (self.data_dir / "t.jsonl")
        tf.write_text(
            json.dumps({"tool_calls": [{"name": "brand_new_tool", "args": {}}]}) + "\n",
            encoding="utf-8",
        )
        parsed = ts.parse_transcript_tail(tf)
        self.assertEqual(parsed["last_tool"], "执行工具")

    def test_hook_bridge_concurrency_monotonic_and_retry(self):
        import threading
        from unittest.mock import patch

        sd = self.data_dir / "state_hb"
        sd.mkdir(parents=True)
        tf = self.data_dir / "hb.jsonl"
        tf.write_text("", encoding="utf-8")

        # Monotonic guard: late PostToolUse cannot regress Stop/done; same-ts PostToolUse/PostInvocation ignored.
        r_start = hook_bridge.process_payload(
            {"hookEventName": "SessionStart", "conversationId": CHAT, "transcriptPath": str(tf)},
            state_dir=sd, now=190.0,
        )
        self.assertEqual(r_start["firstSeenTs"], 190.0)
        r_stop = hook_bridge.process_payload(
            {"hookEventName": "Stop", "conversationId": CHAT, "terminationReason": "NO_TOOL_CALL"},
            state_dir=sd, now=200.0,
        )
        self.assertEqual(r_stop["status"], "done")
        self.assertEqual(r_stop["doneAt"], 200.0)

        for stale_ev, stale_ts in (("PostToolUse", 199.0), ("PostToolUse", 200.0), ("PostInvocation", 200.0)):
            kept = hook_bridge.process_payload(
                {"hookEventName": stale_ev, "conversationId": CHAT, "toolCall": {"name": "run_command", "args": {"toolSummary": "迟到"}}},
                state_dir=sd, now=stale_ts,
            )
            self.assertEqual(kept["status"], "done")
            self.assertEqual(kept["doneAt"], 200.0)

        # Newer PreInvocation wakes back to running while preserving firstSeenTs and transcriptPath.
        r_wake = hook_bridge.process_payload(
            {"hookEventName": "PreInvocation", "conversationId": CHAT},
            state_dir=sd, now=201.0,
        )
        self.assertEqual(r_wake["status"], "running")
        self.assertEqual(r_wake["firstSeenTs"], 190.0)
        self.assertEqual(r_wake["transcriptPath"], str(tf))

        # Persistent read error refuses to clobber firstSeenTs / transcriptPath.
        orig_read = Path.read_text
        def fail_read(self_path, *args, **kwargs):
            if self_path.name == f"{CHAT}.json":
                raise PermissionError("locked")
            return orig_read(self_path, *args, **kwargs)
        with patch.object(Path, "read_text", fail_read), patch.object(hook_bridge.time, "sleep", lambda _s: None):
            self.assertIsNone(
                hook_bridge.process_payload({"hookEventName": "PostToolUse", "conversationId": CHAT}, state_dir=sd, now=202.0)
            )
        persisted = json.loads((sd / f"{CHAT}.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["firstSeenTs"], 190.0)
        self.assertEqual(persisted["transcriptPath"], str(tf))

        # Transient os.replace PermissionError retries and commits cleanly without .tmp leftovers.
        orig_replace = os.replace
        calls = [0]
        def flaky_replace(src, dst):
            calls[0] += 1
            if calls[0] <= 2:
                raise PermissionError("sharing violation")
            return orig_replace(src, dst)
        with patch.object(hook_bridge.os, "replace", flaky_replace), patch.object(hook_bridge.time, "sleep", lambda _s: None):
            rec = hook_bridge.process_payload(
                {"hookEventName": "PostToolUse", "conversationId": CHAT, "toolCall": {"name": "read_file", "args": {"Path": "a.py"}}},
                state_dir=sd, now=203.0,
            )
        self.assertIsNotNone(rec)
        self.assertGreaterEqual(calls[0], 3)
        self.assertEqual(list(sd.glob("*.tmp")), [])

        # Dirty ts/doneAt/firstSeenTs values do not crash process_payload.
        bad_id = "00000000-0000-4000-8000-0000000000aa"
        (sd / f"{bad_id}.json").write_text(
            json.dumps({"conversationId": bad_id, "ts": "bad", "doneAt": True, "firstSeenTs": "nan", "status": "running"}),
            encoding="utf-8",
        )
        recovered = hook_bridge.process_payload(
            {"hookEventName": "PostToolUse", "conversationId": bad_id, "transcriptPath": str(tf)},
            state_dir=sd, now=210.0,
        )
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered["firstSeenTs"], 210.0)

        # Concurrent 8-thread updates preserve firstSeenTs/transcriptPath and leave zero .tmp files.
        errors = []
        barrier = threading.Barrier(8)
        def worker(i):
            try:
                barrier.wait(timeout=5)
                for step in range(2):
                    hook_bridge.process_payload(
                        {"hookEventName": "PostToolUse", "conversationId": CHAT, "toolCall": {"name": "run_command", "args": {"toolSummary": f"并发{i}_{step}"}}},
                        state_dir=sd, now=220.0 + i * 0.01 + step * 0.1,
                    )
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(errors, [])
        final_rec = json.loads((sd / f"{CHAT}.json").read_text(encoding="utf-8"))
        self.assertEqual(final_rec["firstSeenTs"], 190.0)
        self.assertEqual(final_rec["transcriptPath"], str(tf))
        self.assertEqual(list(sd.glob("*.tmp")), [])


class Lifecycle(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="agy-lifecycle-")
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)

    def test_new_user_turn_clears_previous_completed_steps(self):
        tf = self.dir / "transcript.jsonl"
        lines = [
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "update_steps", "args": {"steps": [{"title": "旧任务", "status": "done"}]}},
                    {"name": "update_focus", "args": {"focus": "旧焦点"}},
                ],
            }),
            json.dumps({"type": "USER_INPUT", "content": "新问题"}),
            json.dumps({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "update_focus", "args": {"focus": "新焦点"}}]}),
        ]
        tf.write_text("\n".join(lines) + "\n", encoding="utf-8")
        parsed = ts.parse_transcript_tail(tf)
        self.assertEqual(parsed["steps"], ())
        self.assertEqual(parsed["focus"], "新焦点")

    def test_mid_task_user_followup_keeps_in_progress_steps(self):
        tf = self.dir / "transcript.jsonl"
        lines = [
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "update_steps", "args": {"steps": [
                        {"title": "读取配置", "status": "done"},
                        {"title": "修改脚本", "status": "in_progress"},
                    ]}},
                ],
            }),
            json.dumps({"type": "USER_INPUT", "content": "继续"}),
        ]
        tf.write_text("\n".join(lines) + "\n", encoding="utf-8")
        parsed = ts.parse_transcript_tail(tf)
        self.assertEqual(parsed["steps"], (("读取配置", "completed"), ("修改脚本", "running")))

    def test_parses_json_stringified_steps_and_focus_and_tool_count(self):
        tf = self.dir / "transcript.jsonl"
        lines = [
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": r"D:\demo\a.py"}},
                    {"name": "run_command", "args": {"toolSummary": "执行测试"}},
                    {"name": "update_focus", "args": {"focus": json.dumps("正在验证")}},
                ],
            }),
        ]
        tf.write_text("\n".join(lines) + "\n", encoding="utf-8")
        parsed = ts.parse_transcript_tail(tf)
        self.assertEqual(parsed["tool_count"], 2)
        self.assertEqual(parsed["last_tool"], "执行命令 · 执行测试")
        now = time.time()
        snap = ts.build_snapshot(
            {"conversationId": CHAT, "status": "running", "ts": now, "transcriptPath": str(tf)},
            now=now,
        )
        self.assertEqual(snap.source, "hook")
        self.assertEqual(snap.counter_text, "第 2 步")

        # Now add JSON-stringified update_steps.
        with tf.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "update_steps", "args": {"steps": json.dumps([
                        {"title": "读取配置", "status": "done"},
                        {"title": "运行测试", "status": "in_progress"},
                        {"title": "完成验收", "status": "pending"},
                    ])}},
                ],
            }) + "\n")
        snap2 = ts.build_snapshot(
            {"conversationId": CHAT, "status": "running", "ts": time.time(), "transcriptPath": str(tf)},
            now=time.time(),
        )
        self.assertEqual(snap2.source, "steps")
        self.assertEqual(snap2.counter_text, "1 / 3")

    def test_realtime_appear_update_stale_fade_disappear(self):
        tf = self.dir / "transcript.jsonl"
        now = 2_000_000_000.0
        # 1. Appear with 0 / 2 running.
        tf.write_text(json.dumps({"tool_calls": [{"name": "update_steps", "args": {"steps": [
            {"title": "步骤一", "status": "in_progress"},
            {"title": "步骤二", "status": "pending"},
        ]}}]}) + "\n", encoding="utf-8")
        os.utime(tf, (now, now))
        s1 = ts.build_snapshot({"conversationId": CHAT, "status": "running", "ts": now, "transcriptPath": str(tf)}, now=now)
        self.assertEqual(s1.counter_text, "0 / 2")
        self.assertFalse(s1.done)

        # 2. Update to 1 / 2 running.
        with tf.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"tool_calls": [{"name": "update_steps", "args": {"steps": [
                {"title": "步骤一", "status": "done"},
                {"title": "步骤二", "status": "in_progress"},
            ]}}]}) + "\n")
        os.utime(tf, (now + 2, now + 2))
        s2 = ts.build_snapshot({"conversationId": CHAT, "status": "running", "ts": now + 2, "transcriptPath": str(tf)}, now=now + 2)
        self.assertEqual(s2.counter_text, "1 / 2")

        # 3. Stale after 75s without signal -> marked waiting.
        s_stale = ts.build_snapshot({"conversationId": CHAT, "status": "running", "ts": now + 2, "transcriptPath": str(tf)}, now=now + 80)
        self.assertTrue(s_stale.waiting)
        self.assertEqual(s_stale.rows[1][1], "waiting")

        # 4. Expire after 15m -> disappeared.
        self.assertIsNone(ts.build_snapshot({"conversationId": CHAT, "status": "running", "ts": now + 2, "transcriptPath": str(tf)}, now=now + 950))

        # 5. Stop -> hold 3.2s -> fade -> gone -> auto-exit after grace.
        t_stop = now + 1000
        s_done = ts.build_snapshot({"conversationId": CHAT, "status": "done", "ts": t_stop, "doneAt": t_stop, "transcriptPath": str(tf)}, now=t_stop + 1.0)
        self.assertTrue(s_done.done)
        self.assertEqual(s_done.counter_text, "2 / 2")
        s_fading = ts.build_snapshot({"conversationId": CHAT, "status": "done", "ts": t_stop, "doneAt": t_stop, "transcriptPath": str(tf)}, now=t_stop + 3.1)
        self.assertIsNotNone(s_fading)
        fade_alpha = max(0.0, (s_fading.done_at + config_paths.FINISH_HOLD - (t_stop + 3.1)) / config_paths.FADE)
        self.assertGreater(fade_alpha, 0.0)
        self.assertLess(fade_alpha, 1.0)
        s_gone = ts.build_snapshot({"conversationId": CHAT, "status": "done", "ts": t_stop, "doneAt": t_stop, "transcriptPath": str(tf)}, now=t_stop + 3.3)
        self.assertIsNone(s_gone)
        self.assertFalse(panel.should_auto_exit(has_active=False, idle_for=1.0, app_open=True, grace=2.0))
        self.assertTrue(panel.should_auto_exit(has_active=False, idle_for=2.0, app_open=True, grace=2.0))

    def test_transcript_tail_cache_skips_reread_until_changed(self):
        tf = self.dir / "cached_transcript.jsonl"
        tf.write_text(json.dumps({"tool_calls": [{"name": "update_focus", "args": {"focus": "初次"}}]}) + "\n", encoding="utf-8")
        first = ts.parse_transcript_tail(tf)
        self.assertEqual(first["focus"], "初次")
        # Mutating cached result copy must not corrupt cache.
        first["focus"] = "dirty"
        second = ts.parse_transcript_tail(tf)
        self.assertEqual(second["focus"], "初次")
        # Appending a new line with a larger size invalidates cache immediately.
        with tf.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"tool_calls": [{"name": "update_focus", "args": {"focus": "已更新"}}]}) + "\n")
        third = ts.parse_transcript_tail(tf)
        self.assertEqual(third["focus"], "已更新")

    def test_wake_event_signals_overlay_immediately(self):
        import ctypes as c
        from unittest.mock import patch
        ev_name = rf"Local\AntigravityTaskPanel.UnitWake.{os.getpid()}"
        k = c.WinDLL("kernel32", use_last_error=True)
        k.CreateEventW.restype = c.c_void_p
        k.CreateEventW.argtypes = [c.c_void_p, c.c_int, c.c_int, c.c_wchar_p]
        k.WaitForSingleObject.restype = c.c_uint32
        k.WaitForSingleObject.argtypes = [c.c_void_p, c.c_uint32]
        k.CloseHandle.argtypes = [c.c_void_p]
        h = k.CreateEventW(None, False, False, ev_name)
        self.assertTrue(h)
        try:
            with patch.object(hook_bridge, "WAKE_EVENT", ev_name):
                hook_bridge._signal_overlay_wake()
            # WAIT_OBJECT_0 == 0 proves instant wake without waiting for timeout.
            self.assertEqual(k.WaitForSingleObject(h, 50), 0)
        finally:
            k.CloseHandle(h)

    def test_multi_conversation_isolation_and_expiry_cleanup(self):
        sd = self.dir / "state"
        sd.mkdir()
        now = time.time()
        expired_file = sd / f"{OTHER}.json"
        expired_file.write_text(json.dumps({"conversationId": OTHER, "status": "running", "ts": now - 2500}), encoding="utf-8")
        (sd / f"{CHAT}.json").write_text(json.dumps({"conversationId": CHAT, "status": "running", "ts": now, "toolHint": "读取文件 · a.py"}), encoding="utf-8")

        active = ts.load_active_snapshot(state_dir=sd, now=now)
        self.assertIsNotNone(active)
        self.assertEqual(active.conversation_id, CHAT)
        self.assertFalse(expired_file.exists())

    def _make_summaries_db(self, rows, filename="conversation_summaries.db"):
        import sqlite3
        db = self.dir / filename
        con = sqlite3.connect(db)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS conversation_summaries ("
                "conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT, "
                "agent_name TEXT, parent_conversation_id TEXT, status TEXT, not_fully_idle INTEGER)"
            )
            con.execute("DELETE FROM conversation_summaries")
            con.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
            con.commit()
        finally:
            con.close()
        return db

    def test_window_binding_isolates_unrelated_and_new_chats(self):
        sd = self.dir / "state_bind"
        sd.mkdir()
        ann = self.dir / "annotations"
        ann.mkdir()
        now = time.time()
        chat_b = "00000000-0000-4000-8000-000000000003"
        chat_dup = "00000000-0000-4000-8000-000000000004"
        (sd / f"{CHAT}.json").write_text(json.dumps({"conversationId": CHAT, "status": "running", "ts": now - 10, "firstSeenTs": now - 50, "toolHint": "读取文件 · a.py"}), encoding="utf-8")
        (sd / f"{OTHER}.json").write_text(json.dumps({"conversationId": OTHER, "status": "running", "ts": now, "firstSeenTs": now - 40, "toolHint": "执行命令 · b"}), encoding="utf-8")
        db = self._make_summaries_db([
            (CHAT, "Alpha Refactor", "Alpha Refactor", "", "", "CASCADE_RUN_STATUS_RUNNING", 1),
            (OTHER, "Beta Feature", "Beta Feature", "", "", "CASCADE_RUN_STATUS_RUNNING", 1),
        ])
        # Annotation title overrides DB title when present.
        (ann / f"{CHAT}.pbtxt").write_text('title:"Alpha Custom Title"  last_user_view_time:{seconds:1}', encoding="utf-8")

        g_alpha = ts.load_active_group(state_dir=sd, now=now, window_title="Alpha Custom Title - proj...", db_path=db, annotations_dir=ann)
        self.assertIsNotNone(g_alpha)
        self.assertEqual(g_alpha.root_id, CHAT)
        self.assertEqual(len(g_alpha.members), 1)

        # Brand-new or unrelated window NEVER sees Alpha or Beta tasks.
        self.assertIsNone(ts.load_active_group(state_dir=sd, now=now, window_title="New Conversation - proj...", db_path=db, annotations_dir=ann))
        self.assertIsNone(ts.load_active_group(state_dir=sd, now=now, window_title="Antigravity", db_path=db, annotations_dir=ann))

        # Ambiguous duplicate root titles fail closed.
        (sd / f"{chat_b}.json").write_text(json.dumps({"conversationId": chat_b, "status": "running", "ts": now, "toolHint": "任务一"}), encoding="utf-8")
        (sd / f"{chat_dup}.json").write_text(json.dumps({"conversationId": chat_dup, "status": "running", "ts": now, "toolHint": "任务二"}), encoding="utf-8")
        db_dup = self._make_summaries_db([
            (chat_b, "Same Title", "", "", "", "CASCADE_RUN_STATUS_RUNNING", 1),
            (chat_dup, "Same Title", "", "", "", "CASCADE_RUN_STATUS_RUNNING", 1),
        ], filename="conversation_summaries_dup.db")
        self.assertIsNone(ts.load_active_group(state_dir=sd, now=now, window_title="Same Title - te...", db_path=db_dup, annotations_dir=ann))

        # Truncated Electron title still uniquely matches.
        self.assertIsNotNone(ts.load_active_group(state_dir=sd, now=now, window_title="Beta Feat...", db_path=db, annotations_dir=ann))

    def test_swarm_grouping_stable_order_and_pinned_switcher(self):
        sd = self.dir / "state_swarm"
        sd.mkdir()
        ann = self.dir / "ann_swarm"
        ann.mkdir()
        now = time.time()
        root = "10000000-0000-4000-8000-000000000001"
        w1 = "10000000-0000-4000-8000-000000000002"
        w2 = "10000000-0000-4000-8000-000000000003"
        w3 = "10000000-0000-4000-8000-000000000004"  # nested helper under w2
        other = "20000000-0000-4000-8000-000000000099"
        # Root already stopped (doneAt 60s ago), w1 finished 20s ago, w2 & nested w3 still running!
        (sd / f"{root}.json").write_text(json.dumps({"conversationId": root, "status": "done", "doneAt": now - 60, "ts": now - 60, "firstSeenTs": now - 100, "toolHint": "主任务"}), encoding="utf-8")
        (sd / f"{w1}.json").write_text(json.dumps({"conversationId": w1, "status": "done", "doneAt": now - 20, "ts": now - 20, "firstSeenTs": now - 90, "toolHint": "查资料"}), encoding="utf-8")
        (sd / f"{w2}.json").write_text(json.dumps({"conversationId": w2, "status": "running", "ts": now - 2, "firstSeenTs": now - 80, "toolHint": "改文稿"}), encoding="utf-8")
        (sd / f"{w3}.json").write_text(json.dumps({"conversationId": w3, "status": "running", "ts": now, "firstSeenTs": now - 70, "toolHint": "做核验"}), encoding="utf-8")
        (sd / f"{other}.json").write_text(json.dumps({"conversationId": other, "status": "running", "ts": now, "firstSeenTs": now - 60, "toolHint": "别的对话"}), encoding="utf-8")
        db = self._make_summaries_db([
            (root, "蜂群示例任务", "", "", "", "CASCADE_RUN_STATUS_IDLE", 0),
            (w1, "", "", "worker-a", root, "CASCADE_RUN_STATUS_IDLE", 0),
            (w2, "", "", "worker-b", root, "CASCADE_RUN_STATUS_RUNNING", 1),
            (w3, "", "", "worker-c", w2, "CASCADE_RUN_STATUS_RUNNING", 1),
            (other, "无关对话", "", "", "", "CASCADE_RUN_STATUS_RUNNING", 1),
        ])

        g1 = ts.load_active_group(state_dir=sd, now=now, window_title="蜂群示例任务 - te...", db_path=db, annotations_dir=ann)
        self.assertIsNotNone(g1)
        self.assertEqual([m.label for m in g1.members], ["主控", "worker-a", "worker-b", "worker-c"])
        self.assertFalse(g1.all_done)
        self.assertEqual(g1.active_count, 2)

        # Updating w1's ts to be newest must NOT reshuffle the roster order!
        w1_data = json.loads((sd / f"{w1}.json").read_text(encoding="utf-8"))
        w1_data["ts"] = now + 5
        (sd / f"{w1}.json").write_text(json.dumps(w1_data), encoding="utf-8")
        g2 = ts.load_active_group(state_dir=sd, now=now + 5, window_title="蜂群示例任务 - te...", db_path=db, annotations_dir=ann)
        self.assertEqual([m.conversation_id for m in g2.members], [root, w1, w2, w3])

        # Pinned selection stays rock-solid; left/right wrap cleanly.
        self.assertEqual(panel.select_member_index(g2.members, root, 0), 0)
        self.assertEqual(panel.select_member_index(g2.members, w2, 0), 2)
        self.assertEqual(panel.select_member_index(g2.members, root, -1), 3)
        self.assertEqual(panel.select_member_index(g2.members, w3, 1), 0)

        # During final fadeout (all done, DB reports not_fully_idle=0, one member within FINISH_HOLD), siblings remain browsable.
        for cid, done_at in ((w2, now - 10), (w3, now + 4)):
            rec = json.loads((sd / f"{cid}.json").read_text(encoding="utf-8"))
            rec["status"] = "done"
            rec["doneAt"] = done_at
            rec["ts"] = done_at
            (sd / f"{cid}.json").write_text(json.dumps(rec), encoding="utf-8")
        db_fade = self._make_summaries_db([
            (root, "蜂群示例任务", "", "", "", "CASCADE_RUN_STATUS_IDLE", 0),
            (w1, "", "", "worker-a", root, "CASCADE_RUN_STATUS_IDLE", 0),
            (w2, "", "", "worker-b", root, "CASCADE_RUN_STATUS_IDLE", 0),
            (w3, "", "", "worker-c", w2, "CASCADE_RUN_STATUS_IDLE", 0),
            (other, "无关对话", "", "", "", "CASCADE_RUN_STATUS_RUNNING", 1),
        ], filename="conversation_summaries_fade.db")
        g_fade = ts.load_active_group(state_dir=sd, now=now + 6, window_title="蜂群示例任务 - te...", db_path=db_fade, annotations_dir=ann)
        self.assertIsNotNone(g_fade)
        self.assertTrue(g_fade.all_done)
        self.assertEqual(len(g_fade.members), 4)
        self.assertIsNone(ts.load_active_group(state_dir=sd, now=now + 10, window_title="蜂群示例任务 - te...", db_path=db_fade, annotations_dir=ann))

    def test_waiting_background_task_stays_visible_and_respects_task_logs(self):
        now = 2_000_000_000.0
        logs_dir = self.dir / ".system_generated" / "logs"
        tasks_dir = self.dir / ".system_generated" / "tasks"
        logs_dir.mkdir(parents=True)
        tasks_dir.mkdir(parents=True)

        # 1. Stop/done + not_fully_idle=True + unfinished steps (4 done / 1 in_progress / 1 pending) stays waiting_bg past FINISH_HOLD.
        tf_partial = logs_dir / "transcript_partial.jsonl"
        tf_partial.write_text(json.dumps({"tool_calls": [{"name": "update_steps", "args": {"steps": [
            {"title": "步骤一", "status": "done"},
            {"title": "步骤二", "status": "done"},
            {"title": "步骤三", "status": "done"},
            {"title": "步骤四", "status": "done"},
            {"title": "渲染视频", "status": "in_progress"},
            {"title": "交付总结", "status": "pending"},
        ]}}]}) + "\n", encoding="utf-8")
        os.utime(tf_partial, (now, now))
        s_wait = ts.build_snapshot(
            {"conversationId": CHAT, "status": "done", "ts": now, "doneAt": now, "transcriptPath": str(tf_partial)},
            now=now + 200,
            not_fully_idle=True,
        )
        self.assertIsNotNone(s_wait)
        self.assertFalse(s_wait.done)
        self.assertTrue(s_wait.waiting)
        self.assertEqual(s_wait.source, "waiting_bg")
        self.assertEqual(s_wait.counter_text, "4 / 6")
        self.assertEqual(s_wait.rows[4], ("渲染视频 · 等待后台", "waiting"))
        self.assertEqual(s_wait.rows[5], ("交付总结", "pending"))

        # 2. Stop/done + not_fully_idle=True + no steps shows waiting_bg with "等待中".
        s_nosteps = ts.build_snapshot(
            {"conversationId": CHAT, "status": "done", "ts": now, "doneAt": now, "toolHint": "执行命令 · 渲染"},
            now=now + 200,
            not_fully_idle=True,
        )
        self.assertIsNotNone(s_nosteps)
        self.assertFalse(s_nosteps.done)
        self.assertTrue(s_nosteps.waiting)
        self.assertEqual(s_nosteps.source, "waiting_bg")
        self.assertEqual(s_nosteps.counter_text, "等待中")
        self.assertTrue(s_nosteps.rows[0][0].endswith("等待后台"))
        self.assertEqual(s_nosteps.rows[0][1], "waiting")

        # 3. Stop/done + not_fully_idle=True + all completed steps still exits after FINISH_HOLD.
        tf_done = logs_dir / "transcript_done.jsonl"
        tf_done.write_text(json.dumps({"tool_calls": [{"name": "update_steps", "args": {"steps": [
            {"title": "步骤一", "status": "done"},
            {"title": "步骤二", "status": "done"},
        ]}}]}) + "\n", encoding="utf-8")
        os.utime(tf_done, (now, now))
        self.assertIsNone(ts.build_snapshot(
            {"conversationId": CHAT, "status": "done", "ts": now, "doneAt": now, "transcriptPath": str(tf_done)},
            now=now + config_paths.FINISH_HOLD + 1.0,
            not_fully_idle=True,
        ))

        # 4. Stop/done + not_fully_idle=False follows normal FINISH_HOLD fade-out/exit.
        s_idle_hold = ts.build_snapshot(
            {"conversationId": CHAT, "status": "done", "ts": now, "doneAt": now, "transcriptPath": str(tf_partial)},
            now=now + 1.0,
            not_fully_idle=False,
        )
        self.assertIsNotNone(s_idle_hold)
        self.assertTrue(s_idle_hold.done)
        self.assertIsNone(ts.build_snapshot(
            {"conversationId": CHAT, "status": "done", "ts": now, "doneAt": now, "transcriptPath": str(tf_partial)},
            now=now + config_paths.FINISH_HOLD + 1.0,
            not_fully_idle=False,
        ))

        # 5. Sibling tasks/*.log mtime refreshes last_signal past EXPIRE; stale logs still expire.
        task_log = tasks_dir / "task-1.log"
        task_log.write_text("rendering", encoding="utf-8")
        old_stop = now - config_paths.EXPIRE - 120.0
        os.utime(tf_partial, (old_stop, old_stop))
        os.utime(task_log, (now - 10.0, now - 10.0))
        s_bg_alive = ts.build_snapshot(
            {"conversationId": CHAT, "status": "done", "ts": old_stop, "doneAt": old_stop, "transcriptPath": str(tf_partial)},
            now=now,
            not_fully_idle=True,
        )
        self.assertIsNotNone(s_bg_alive)
        self.assertEqual(s_bg_alive.source, "waiting_bg")
        self.assertAlmostEqual(s_bg_alive.updated_at, now - 10.0, places=2)

        stale_log_ts = now - config_paths.EXPIRE - 30.0
        os.utime(task_log, (stale_log_ts, stale_log_ts))
        self.assertIsNone(ts.build_snapshot(
            {"conversationId": CHAT, "status": "done", "ts": old_stop, "doneAt": old_stop, "transcriptPath": str(tf_partial)},
            now=now,
            not_fully_idle=True,
        ))

    def test_inactive_root_prefix_truncation_collision_and_pbtxt_invalidation(self):
        sd = self.dir / "state_prefix"
        sd.mkdir()
        ann = self.dir / "ann_prefix"
        ann.mkdir()
        now = time.time()
        chat_a = "30000000-0000-4000-8000-000000000001"
        chat_b = "30000000-0000-4000-8000-000000000002"
        chat_c = "30000000-0000-4000-8000-000000000003"
        chat_d = "30000000-0000-4000-8000-000000000004"
        # Only chat_a and chat_c have active state files; chat_b and chat_d are inactive.
        (sd / f"{chat_a}.json").write_text(json.dumps({"conversationId": chat_a, "status": "running", "ts": now, "toolHint": "任务A"}), encoding="utf-8")
        (sd / f"{chat_c}.json").write_text(json.dumps({"conversationId": chat_c, "status": "running", "ts": now, "toolHint": "任务C"}), encoding="utf-8")
        db = self._make_summaries_db([
            (chat_a, "Fix Authentication Token Refresh Flow", "", "", "", "CASCADE_RUN_STATUS_RUNNING", 1),
            (chat_b, "Fix Authentication Token Refresh Bug", "", "", "", "CASCADE_RUN_STATUS_IDLE", 0),
            (chat_c, "Fix Login", "", "", "", "CASCADE_RUN_STATUS_RUNNING", 1),
            (chat_d, "Fix Login - Part 2", "", "", "", "CASCADE_RUN_STATUS_IDLE", 0),
        ], filename="summaries_prefix.db")

        # 28-char truncated title matches both active A and inactive B -> must fail closed.
        self.assertIsNone(ts.load_active_group(state_dir=sd, now=now, window_title="Fix Authentication Token Ref...", db_path=db, annotations_dir=ann))
        # Prefix " - " collision between active C and inactive D -> must fail closed.
        self.assertIsNone(ts.load_active_group(state_dir=sd, now=now, window_title="Fix Login - Part 2", db_path=db, annotations_dir=ann))
        # Unique exact title of active A still matches.
        g_a = ts.load_active_group(state_dir=sd, now=now, window_title="Fix Authentication Token Refresh Flow", db_path=db, annotations_dir=ann)
        self.assertIsNotNone(g_a)
        self.assertEqual(g_a.root_id, chat_a)

        # In-place .pbtxt update invalidates _META_CACHE without touching DB/WAL.
        pb = ann / f"{chat_a}.pbtxt"
        pb.write_text('title:"Unique Renamed Title A"', encoding="utf-8")
        os.utime(pb, (now + 10, now + 10))
        g_ren = ts.load_active_group(state_dir=sd, now=now, window_title="Unique Renamed Title A", db_path=db, annotations_dir=ann)
        self.assertIsNotNone(g_ren)
        self.assertEqual(g_ren.root_id, chat_a)
        pb.write_text('title:"Second Renamed Title A"', encoding="utf-8")
        os.utime(pb, (now + 20, now + 20))
        g_ren2 = ts.load_active_group(state_dir=sd, now=now, window_title="Second Renamed Title A", db_path=db, annotations_dir=ann)
        self.assertIsNotNone(g_ren2)
        self.assertEqual(g_ren2.root_id, chat_a)

    def test_db_lock_fallback_and_conversation_parents_table(self):
        import sqlite3
        from unittest.mock import patch

        ann = self.dir / "ann_db"
        ann.mkdir()
        root = "40000000-0000-4000-8000-000000000001"
        child = "40000000-0000-4000-8000-000000000002"
        db = self.dir / "summaries_parents.db"
        con = sqlite3.connect(db)
        try:
            con.execute(
                "CREATE TABLE conversation_summaries ("
                "conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT, "
                "agent_name TEXT, parent_conversation_id TEXT, status TEXT, not_fully_idle INTEGER)"
            )
            con.execute("CREATE TABLE conversation_parents (conversation_id TEXT, parent_id TEXT)")
            con.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)", [
                (root, "Parent Via Table", "", "", "", "CASCADE_RUN_STATUS_IDLE", 1),
                (child, "", "", "child-w", "", "CASCADE_RUN_STATUS_RUNNING", 1),
            ])
            con.execute("INSERT INTO conversation_parents VALUES (?, ?)", (child, root))
            con.commit()
        finally:
            con.close()

        # Passing only child resolves parent via conversation_parents BEFORE ancestor walk.
        idx = ts.load_conversation_index(db_path=db, annotations_dir=ann, cids=(child,))
        self.assertIn(root, idx)
        self.assertEqual(idx[child].parent_id, root)
        self.assertEqual(ts.resolve_root_id(child, idx), root)

        # Transient SQLite lock timeout returns cached index instead of empty dict.
        os.utime(db, (time.time() + 30, time.time() + 30))
        with patch.object(ts.sqlite3, "connect", side_effect=sqlite3.OperationalError("database is locked")):
            fallback = ts.load_conversation_index(db_path=db, annotations_dir=ann, cids=(child,))
        self.assertIn(root, fallback)
        self.assertEqual(fallback[child].parent_id, root)

    def test_stale_running_not_revived_and_active_group_keeps_old_done(self):
        sd = self.dir / "state_stale"
        sd.mkdir()
        ann = self.dir / "ann_stale"
        ann.mkdir()
        now = time.time()
        root = "50000000-0000-4000-8000-000000000001"
        w_live = "50000000-0000-4000-8000-000000000002"
        w_dead_run = "50000000-0000-4000-8000-000000000003"
        dead_solo = "50000000-0000-4000-8000-000000000099"
        old_done_path = sd / f"{root}.json"
        dead_solo_path = sd / f"{dead_solo}.json"

        old_ts = now - config_paths.EXPIRE * 2 - 120
        old_done_path.write_text(json.dumps({"conversationId": root, "status": "done", "doneAt": old_ts, "ts": old_ts, "firstSeenTs": old_ts - 20, "toolHint": "主控完成"}), encoding="utf-8")
        (sd / f"{w_live}.json").write_text(json.dumps({"conversationId": w_live, "status": "running", "ts": now, "firstSeenTs": old_ts - 10, "toolHint": "活跃"}), encoding="utf-8")
        (sd / f"{w_dead_run}.json").write_text(json.dumps({"conversationId": w_dead_run, "status": "running", "ts": now - config_paths.EXPIRE - 60, "firstSeenTs": old_ts - 5, "toolHint": "卡死"}), encoding="utf-8")
        dead_solo_path.write_text(json.dumps({"conversationId": dead_solo, "status": "done", "doneAt": old_ts, "ts": old_ts, "firstSeenTs": old_ts, "toolHint": "旧死组"}), encoding="utf-8")

        db = self._make_summaries_db([
            (root, "Long Swarm Run", "", "", "", "CASCADE_RUN_STATUS_IDLE", 1),
            (w_live, "", "", "live", root, "CASCADE_RUN_STATUS_RUNNING", 1),
            (w_dead_run, "", "", "dead-run", root, "CASCADE_RUN_STATUS_IDLE", 0),
            (dead_solo, "Dead Solo Run", "", "", "", "CASCADE_RUN_STATUS_IDLE", 0),
        ], filename="summaries_stale.db")

        g = ts.load_active_group(state_dir=sd, now=now, window_title="Long Swarm Run", db_path=db, annotations_dir=ann)
        self.assertIsNotNone(g)
        ids = [m.conversation_id for m in g.members]
        self.assertIn(root, ids)
        self.assertIn(w_live, ids)
        self.assertNotIn(w_dead_run, ids)
        self.assertEqual(g.active_count, 1)
        # Active group retains old done member file; dead solo group is pruned.
        self.assertTrue(old_done_path.exists())
        self.assertFalse(dead_solo_path.exists())

        # Dirty numeric fields in state json do not crash build_snapshot / load_active_group.
        dirty = "50000000-0000-4000-8000-0000000000aa"
        (sd / f"{dirty}.json").write_text(json.dumps({"conversationId": dirty, "status": "running", "ts": "oops", "doneAt": True, "firstSeenTs": "nan"}), encoding="utf-8")
        self.assertIsNone(ts.build_snapshot({"conversationId": dirty, "status": "running", "ts": "oops", "doneAt": True}, now=now))
        self.assertIsNotNone(ts.load_active_group(state_dir=sd, now=now, window_title="Long Swarm Run", db_path=db, annotations_dir=ann))


class Display(unittest.TestCase):
    def tearDown(self):
        painting.stop()

    def test_overview_rail_exact_container_and_chat_button_immunity(self):
        window = (1001, 2002, 0, 0, 2560, 1528, 144)
        controls = [
            (50000, (1600, 320, 1710, 360), "", "", "button", "Review"),
            (50026, (1962, 108, 2527, 505), "", "", "group", ""),
            (50020, (1982, 122, 2060, 147), "", "", "heading", "Overview"),
            (50000, (1974, 156, 2515, 200), "", "", "button", "Review"),
            (50000, (1974, 205, 2515, 250), "", "", "button", "Files"),
            (50000, (1974, 255, 2515, 300), "", "", "button", "Terminal"),
            (50000, (1974, 305, 2515, 350), "", "", "button", "Plugins"),
            (50020, (1982, 368, 2140, 395), "", "", "", "Background Tasks 2"),
            (50020, (1982, 418, 2080, 445), "", "", "", "Artifacts 1"),
            (50000, (1974, 455, 2515, 495), "", "", "button", "Sample Artifact"),
        ]
        spot = placement._find_overview_rail(window, CHAT, controls, 1.5, placement.DEFAULT_ANCHORS)
        self.assertIsNotNone(spot)
        self.assertEqual(spot.form, "rail")
        self.assertTrue(spot.anchor_top)
        self.assertEqual(spot.center, (1962 + 2527) // 2)
        self.assertEqual(spot.width, round((2527 - 1962) / 1.5))
        self.assertEqual(spot.base, 505 + round(12 * 1.5))

        # Fallback without 50026 container still excludes chat [Review] button.
        no_box = [c for c in controls if c[0] != 50026]
        spot2 = placement._find_overview_rail(window, CHAT, no_box, 1.5, placement.DEFAULT_ANCHORS)
        self.assertIsNotNone(spot2)
        self.assertGreater(spot2.center - spot2.width * spot2.scale / 2, 1900)

        # Opening a right-pane WebView/Artifact document suppresses the rail card.
        with_doc = controls + [(50030, (1816, 165, 2549, 1517), "RootWebArea", "", "document", "")]
        self.assertIsNone(placement._find_overview_rail(window, CHAT, with_doc, 1.5, placement.DEFAULT_ANCHORS))

        # Antigravity 2.0 floating Overview popover (role="dialog", name="Overview") is recognized and not self-blocked.
        pop_win = (1001, 2002, 1, 0, 2558, 1503, 192)
        pop_controls = [
            (50032, (1880, 116, 2520, 710), "", "animate-overview-panel origin-top-right absolute top-2 right-2", "dialog", "Overview"),
            (50020, (1906, 135, 2014, 165), "", "", "description", "Overview"),
            (50000, (1890, 176, 2510, 240), "", "", "button", "Files"),
            (50000, (1890, 242, 2510, 306), "", "", "button", "Browser"),
            (50000, (1890, 456, 2510, 504), "", "", "button", "Uploads 3"),
        ]
        self.assertTrue(placement._is_overview_dialog(pop_controls[0], pop_win, 2.0))
        pop_spot = placement._find_overview_rail(pop_win, CHAT, pop_controls, 2.0, placement.DEFAULT_ANCHORS, editor_box=(772, 1302, 2288, 1382))
        self.assertIsNotNone(pop_spot)
        self.assertEqual(pop_spot.form, "rail")
        self.assertTrue(pop_spot.anchor_top)
        self.assertEqual(pop_spot.center, (1880 + 2520) // 2)
        self.assertEqual(pop_spot.base, 710 + 24)
        self.assertEqual(pop_spot.width, 320)
        self.assertEqual(pop_spot.maximum, (1302 - 24 - 734) // 2)
        # Real modal dialogs (e.g., Settings) are NOT treated as Overview panel.
        settings_dlg = (50032, (257, 150, 2305, 1354), "", "agy-dialog settings-modal-container", "dialog", "")
        self.assertFalse(placement._is_overview_dialog(settings_dlg, pop_win, 2.0))
        self.assertIsNone(placement._find_overview_rail(pop_win, CHAT, pop_controls + [settings_dlg], 2.0, placement.DEFAULT_ANCHORS))

    def test_overview_bounds_degrade_to_strip_and_modal_blocks(self):
        from unittest.mock import patch

        win = (1, 2, 0, 0, 1000, 900, 96)
        ed = (50003, (100, 760, 900, 820), "", "rounded-md cursor-text", "combobox", "")
        decoy = (50003, (100, 520, 400, 560), "", "dropdown-select", "combobox", "")
        b1 = (50000, (100, 830, 180, 860), "", "btn", "button", "")
        b2 = (50000, (820, 830, 900, 860), "", "btn", "button", "")

        # Narrow, slide-in, tall, and tiny Overview popovers degrade to strip instead of hiding everything.
        for label, box in (
            ("narrow", (500, 60, 990, 400)),
            ("slide_in", (700, 60, 1080, 400)),
            ("tall", (560, 60, 990, 850)),
            ("tiny_anim", (700, 60, 800, 100)),
        ):
            ov = (50032, box, "", "animate-overview-panel", "dialog", "Overview")
            inner_ov = (50020, (box[0] + 10, box[1] + 10, box[0] + 90, box[1] + 30), "", "", "heading", "Overview")
            controls = [ov, inner_ov, ed, decoy, b1, b2]
            self.assertTrue(placement._is_overview_identity(ov), label)
            self.assertFalse(placement._is_overview_dialog(ov, win, 1.0), label)
            self.assertIsNone(placement._find_overview_rail(win, CHAT, controls, 1.0, placement.DEFAULT_ANCHORS, ed), label)
            with patch.object(placement, "find_controls", return_value=controls):
                spot = placement.locate(None, win, CHAT, placement.DEFAULT_ANCHORS)
            self.assertIsNotNone(spot, label)
            self.assertEqual(spot.form, "strip", label)

        # Two simultaneous Overview dialogs during cross-fade also degrade cleanly to strip.
        ov1 = (50032, (620, 60, 990, 420), "", "animate-overview-panel", "dialog", "Overview")
        ov2 = (50032, (640, 60, 990, 400), "", "animate-overview-panel", "dialog", "Overview")
        with patch.object(placement, "find_controls", return_value=[ov1, ov2, ed, b1, b2]):
            spot_dual = placement.locate(None, win, CHAT, placement.DEFAULT_ANCHORS)
        self.assertIsNotNone(spot_dual)
        self.assertEqual(spot_dual.form, "strip")

        # Real modal dialogs and alertdialog (even named Overview) STILL block.
        settings = (50032, (100, 100, 900, 800), "", "agy-dialog settings-modal-container", "dialog", "")
        alert = (50032, (200, 200, 600, 400), "", "", "alertdialog", "Overview")
        for blocker in (settings, alert):
            with patch.object(placement, "find_controls", return_value=[ov1, ed, b1, b2, blocker]):
                self.assertIsNone(placement.locate(None, win, CHAT, placement.DEFAULT_ANCHORS))

        # Multiple comboboxes disambiguate editor_box using composer_class_substrings.
        captured = {}
        orig_rail = placement._find_overview_rail
        def spy_rail(window, thread, controls, scale, cfg, editor_box=None):
            captured["editor_box"] = editor_box
            return orig_rail(window, thread, controls, scale, cfg, editor_box)
        with patch.object(placement, "find_controls", return_value=[ov1, ed, decoy, b1, b2]), patch.object(placement, "_find_overview_rail", side_effect=spy_rail):
            placement.locate(None, win, CHAT, placement.DEFAULT_ANCHORS)
        self.assertEqual(captured["editor_box"], ed[1])

    def test_locator_thread_safety_pinned_survival_popup_reuse_and_clickzone(self):
        import contextlib
        import threading
        from unittest.mock import patch

        win = (1, 2, 0, 0, 1000, 900, 96)
        cfg_a = dict(placement.DEFAULT_ANCHORS, mode="auto")
        cfg_b = dict(placement.DEFAULT_ANCHORS, mode="strip_only")

        # 1. Real Locator thread: cross-root_id and cross-cfg submit clears answer and resets misses.
        evt = threading.Event()
        with patch.object(panel, "automation", side_effect=lambda: contextlib.nullcontext(None)), \
             patch.object(panel, "get_foreground", return_value=1), \
             patch.object(panel, "locate", return_value=placement.Place(CHAT, 500, 500, 300, 26, 1.0, "strip")):
            loc = panel.Locator(evt.set)
            try:
                loc.submit((win, CHAT, cfg_a))
                deadline = time.monotonic() + 2.0
                while loc.current_answer() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertIsNotNone(loc.current_answer())
                with loc._lock:
                    loc.misses = 1
                loc.submit((win, OTHER, cfg_a))
                self.assertIsNone(loc.current_answer())
                with loc._lock:
                    self.assertEqual(loc.misses, 0)
                with loc._lock:
                    loc.answer = ((win, OTHER, cfg_a), time.monotonic(), placement.Place(OTHER, 500, 500, 300, 26, 1.0, "strip"))
                    loc.misses = 1
                loc.submit((win, OTHER, cfg_b))
                self.assertIsNone(loc.current_answer())
                with loc._lock:
                    self.assertEqual(loc.misses, 0)
            finally:
                loc.close()

        # 2. run_daemon preserves pinned[root_id] across transient member disappearance.
        w1 = "00000000-0000-4000-8000-000000000010"
        snap_root = ts.ConversationSnapshot(CHAT, (("主任务", "running"),), False, False, 1.0, None, "steps", "0 / 1")
        snap_w1 = ts.ConversationSnapshot(w1, (("子任务", "running"),), False, False, 1.0, None, "steps", "0 / 1")
        m_root = ts.ConversationMember(CHAT, "主控", True, snap_root, 1.0)
        m_w1 = ts.ConversationMember(w1, "worker-1", False, snap_w1, 2.0, "worker-1")
        g_both = ts.ConversationGroup(CHAT, "Pin Test", (m_root, m_w1), 2, False, None, 2.0)
        g_drop = ts.ConversationGroup(CHAT, "Pin Test", (m_root,), 1, False, None, 2.0)
        groups = [g_both, g_both, g_drop, g_both]
        drawn_members = []
        tick = [0]
        on_step_ref = [None]

        class FakePopup:
            def __init__(self, on_step=None):
                on_step_ref[0] = on_step
                self.picture = type("Pic", (), {"active": None, "arrivals": []})()
                self.alpha = 255
            def pump(self):
                if tick[0] == 1 and on_step_ref[0]:
                    on_step_ref[0](1)
            def draw(self, place, *args, **kwargs):
                drawn_members.append(place.thread)
            def hide(self):
                pass
            def close(self):
                pass

        class FakeLocator:
            def __init__(self, _notify):
                self._job = None
            def submit(self, job):
                self._job = job
            def current_answer(self):
                if not self._job:
                    return None
                return (self._job, time.monotonic(), placement.Place(self._job[1], 500, 500, 300, 26, 1.0, "strip"))
            def close(self):
                pass

        def next_group(now=None, window_title=None):
            return groups[min(tick[0], len(groups) - 1)]

        def stop_after_four(_h, _ms):
            tick[0] += 1
            if tick[0] >= 4:
                raise KeyboardInterrupt()
            return 0

        with tempfile.TemporaryDirectory(prefix="agy-pin-test-") as td, \
             patch.object(panel, "DATA_DIR", Path(td)), \
             patch.object(panel, "OVERLAY_MUTEX", rf"Local\AntigravityTaskPanel.PinTest.{os.getpid()}"), \
             patch.object(panel, "WAKE_EVENT", rf"Local\AntigravityTaskPanel.PinWake.{os.getpid()}"), \
             patch.object(panel, "load_anchors", return_value=cfg_a), \
             patch.object(panel, "get_foreground", return_value=1), \
             patch.object(panel, "desktop_window", return_value=win), \
             patch.object(panel, "window_title", return_value="Pin Test"), \
             patch.object(panel, "load_active_group", side_effect=next_group), \
             patch.object(panel, "Popup", FakePopup), \
             patch.object(panel, "Locator", FakeLocator), \
             patch.object(panel, "wait_single", side_effect=stop_after_four):
            self.assertEqual(panel.run_daemon(), 0)
        self.assertEqual(drawn_members, [CHAT, w1, CHAT, w1])

        # 3. ClickZone ignores orphaned WM_LBUTTONUP and clears press on WM_MOUSELEAVE.
        hits = []
        panel._CLICK_ZONES[999] = hits.append
        panel._PRESSED_ZONES.clear()
        try:
            panel._click_zone_proc(999, 0x0202, 0, 0)
            self.assertEqual(hits, [])
            panel._click_zone_proc(999, 0x0201, 0, 0)
            panel._click_zone_proc(999, 0x02A3, 0, 0)
            panel._click_zone_proc(999, 0x0202, 0, 0)
            self.assertEqual(hits, [])
            panel._click_zone_proc(999, 0x0201, 0, 0)
            panel._click_zone_proc(999, 0x0202, 0, 0)
            self.assertEqual(hits, [0])
        finally:
            panel._CLICK_ZONES.pop(999, None)
            panel._PRESSED_ZONES.discard(999)

        # 4. Popup reuses Surface on harmless maximum change, throttles arrivals at 1/48s, keeps animation across member_pos change, hides ClickZones at leaving=0.
        pop = panel.Popup(on_step=lambda _d: None)
        try:
            t0 = time.monotonic()
            pl = placement.Place(CHAT, 400, 400, 320, 300, 1.0, "rail", True)
            r0 = (("步骤一", "running"),)
            r1 = (("步骤一", "completed"),)
            pop.draw(pl, r0, t0, 1.0, False, "0 / 1", "主控", (1, 2))
            pic0 = pop.picture
            pop.draw(placement.Place(CHAT, 400, 400, 320, 260, 1.0, "rail", True), r0, t0 + 0.20, 1.0, False, "0 / 1", "主控", (1, 2))
            self.assertIs(pop.picture, pic0)
            self.assertEqual(pop.alpha, 255)
            pop.draw(pl, r1, t0 + 0.25, 1.0, False, "1 / 1", "主控", (1, 2))
            self.assertTrue(pop.picture.arrivals)
            self.assertEqual(pop.changed, t0 + 0.25)
            with patch.object(panel, "update_layered", side_effect=AssertionError("should throttle")):
                pop.draw(pl, r1, t0 + 0.26, 1.0, False, "1 / 1", "主控", (1, 2))
            pop.draw(pl, r1, t0 + 0.29, 1.0, False, "1 / 1", "主控", (1, 3))
            self.assertTrue(pop.picture.arrivals)
            self.assertEqual(pop.changed, t0 + 0.25)
            pop.draw(pl, r1, t0 + 0.50, 1.0, False, "1 / 1", "主控", (1, 3))
            self.assertFalse(pop.picture.arrivals)
            pop.draw(pl, r1, t0 + 0.55, 0.0, False, "1 / 1", "主控", (1, 3))
            self.assertFalse(pop.prev_zone.shown)
            self.assertFalse(pop.next_zone.shown)
        finally:
            pop.close()

    def test_composer_toolbar_gap_and_edge_cases(self):
        window = (1001, 2002, 0, 0, 2560, 1528, 144)
        controls = [
            (50003, (532, 1377, 1670, 1438), "", "max-h-[300px] rounded-md cursor-text", "combobox"),
            (50000, (535, 1440, 578, 1483), "r1", "p-1.5 rounded-full", "button"),
            (50000, (577, 1440, 837, 1483), "r2", "flex cursor-pointer items-center h-7", "button"),
            (50000, (1452, 1440, 1571, 1483), "r3", "flex cursor-pointer items-center h-7", "button"),
            (50000, (1573, 1440, 1616, 1483), "r4", "flex items-center rounded-full", "button"),
            (50000, (1624, 1440, 1667, 1483), "r5", "h-7 w-7 rounded-full", "button"),
        ]
        spot = placement._find_composer_strip(window, CHAT, controls, 1.5, placement.DEFAULT_ANCHORS)
        self.assertIsNotNone(spot)
        self.assertEqual(spot.form, "strip")
        self.assertEqual(spot.width, 380)
        self.assertGreater(spot.center - spot.width * spot.scale / 2, 837)
        self.assertLess(spot.center + spot.width * spot.scale / 2, 1452)
        self.assertGreaterEqual(spot.base - 26 * spot.scale, 1440)
        self.assertLessEqual(spot.base, 1483)

        # Occupied gap returns None.
        blocked = controls + [(50000, (837, 1440, 1452, 1483), "blk", "bar", "button")]
        self.assertIsNone(placement._find_composer_strip(window, CHAT, blocked, 1.5, placement.DEFAULT_ANCHORS))
        # Narrow gap shrinks safely.
        self.assertIsNone(placement.pick_gap(80, 200, [(100, 190)], scale=1.0))

    def test_corner_place_bounds_and_modes(self):
        win = (1, 2, 100, 50, 1600, 900, 120)
        p = placement.corner_place(win, CHAT, placement.DEFAULT_ANCHORS)
        self.assertEqual(p.form, "rail")
        self.assertGreater(p.center, 100)
        self.assertLess(p.base, 950)
        self.assertEqual(placement.locate(None, win, CHAT, dict(placement.DEFAULT_ANCHORS, mode="corner")).form, "rail")

    def test_anti_flicker_locator_cache_and_newly_completed(self):
        former = (("A", "completed"), ("B", "running"), ("C", "pending"))
        now_rows = (("X", "pending"), ("A", "completed"), ("B", "completed"), ("C", "running"))
        self.assertEqual(panel.newly_completed(former, now_rows), [2])
        self.assertFalse(panel.should_auto_exit(has_active=True, idle_for=0.0, app_open=True))
        self.assertTrue(panel.should_auto_exit(has_active=True, idle_for=0.0, app_open=False))

    def test_truncate_never_overlaps_counter_mixed_scripts(self):
        s = painting.Surface(8, 8, 1.5)
        try:
            samples = [
                "Diagnosing why the floating pill did not render and checking every detail",
                "修复右侧栏卡片斜向对齐以及输入框胶囊英文太长遮挡进度计数的问题",
                "Mixed 英文和中文 super long status text with dots... 1234567890",
            ]
            for max_w in (120, 160, 200, 320):
                for txt in samples:
                    clipped = painting.truncate_to_width(s, txt, max_w, 12.0)
                    self.assertLessEqual(s.measure(clipped, 12.0), max_w + 0.5)
                    if s.measure(txt, 12.0) > max_w:
                        self.assertTrue(clipped.endswith("…"))
        finally:
            s.close()

    def test_native_rendering_both_themes_and_all_states(self):
        rows = (
            ("读取说明与脚本", "completed"),
            ("运行单元测试", "running"),
            ("解析 Hook 事件", "waiting"),
            ("连接测试失败", "blocked"),
            ("输出交付总结", "pending"),
        )
        for light in (False, True):
            rail = painting.Drawing(rows, 320, 280, 1.5, changed=(0,), form="rail", light=light, counter_text="1 / 5")
            try:
                self.assertGreater(rail.surface.w, 400)
                self.assertIsNotNone(rail.active)
                rail.frame(0.5, 0.25)
            finally:
                rail.close()
            for w in (380, 260, 115, 88, 28):
                strip = painting.Drawing(rows, w, 26, 1.5, form="strip", light=light, counter_text="1 / 5")
                try:
                    self.assertEqual(strip.height, 26)
                    self.assertIsNotNone(strip.active)
                    strip.frame(0.4, 0.1)
                finally:
                    strip.close()

    def test_win32_popup_live_lifecycle_and_daemon_auto_exit(self):
        # 1. Real Win32 layered click-through popup create -> draw -> fade -> hide -> close.
        get_ex = c.windll.user32.GetWindowLongW
        popup = panel.Popup()
        try:
            ex = get_ex(popup.hwnd, -20)
            for flag in (0x00080000, 0x00000080, 0x08000000, 0x00000020):
                self.assertTrue(ex & flag, f"Missing WS_EX flag {hex(flag)} on popup hwnd")
            place = placement.Place(CHAT, 400, 400, 260, 26, 1.25, "strip")
            rows = (("读取配置", "completed"), ("运行测试", "running"))
            now = time.monotonic()
            popup.draw(place, rows, now, leaving=1.0, light=False, counter_text="1 / 2")
            self.assertTrue(popup.shown)
            # Smooth fade-in reaches full opacity after 0.14s.
            popup.draw(place, rows, now + 0.2, leaving=1.0, light=False, counter_text="1 / 2")
            self.assertEqual(popup.alpha, 255)
            popup.draw(place, rows, now + 0.4, leaving=0.4, light=False, counter_text="1 / 2")
            self.assertGreater(popup.alpha, 0)
            self.assertLess(popup.alpha, 255)
            popup.hide()
            self.assertFalse(popup.shown)
        finally:
            popup.close()

        # 1b. Switcher rendering creates non-activating hit zones ONLY when >= 2 members.
        for form, width, has_zones in (("rail", 327, True), ("rail", 260, True), ("strip", 360, True), ("strip", 220, True), ("strip", 160, False)):
            d = painting.Drawing(
                (("步骤一", "completed"), ("步骤二", "running")),
                width, 240 if form == "rail" else 26, 1.5,
                form=form, light=False, counter_text="1 / 2",
                member_label="worker-1", member_pos=(2, 7),
            )
            try:
                if has_zones:
                    self.assertIsNotNone(d.prev_rect)
                    self.assertIsNotNone(d.next_rect)
                    self.assertLess(d.prev_rect[0] + d.prev_rect[2], d.next_rect[0])
                    self.assertLessEqual(d.next_rect[0] + d.next_rect[2], width)
                else:
                    self.assertIsNone(d.prev_rect)
                    self.assertIsNone(d.next_rect)
            finally:
                d.close()

        sw_steps = []
        sw_popup = panel.Popup(on_step=sw_steps.append)
        try:
            place = placement.Place(CHAT, 400, 400, 327, 240, 1.5, "rail", anchor_top=True)
            rows = (("读取配置", "completed"), ("运行测试", "running"))
            sw_popup.draw(place, rows, time.monotonic(), leaving=1.0, light=False, counter_text="1 / 2", member_label="主控", member_pos=(1, 7))
            self.assertIsNotNone(sw_popup.prev_zone)
            self.assertIsNotNone(sw_popup.next_zone)
            self.assertTrue(sw_popup.prev_zone.shown)
            self.assertTrue(sw_popup.next_zone.shown)
            # ClickZone keeps WS_EX_NOACTIVATE (0x08000000) and omits WS_EX_TRANSPARENT (0x20).
            z_ex = get_ex(sw_popup.prev_zone.hwnd, -20)
            self.assertTrue(z_ex & 0x08000000)
            self.assertFalse(z_ex & 0x00000020)
            # Main Popup hwnd remains 100% click-through.
            self.assertTrue(get_ex(sw_popup.hwnd, -20) & 0x00000020)
            sw_popup.hide()
            self.assertFalse(sw_popup.prev_zone.shown)
        finally:
            sw_popup.close()

        # 2. Real panel.py daemon starts with empty temp state and exits cleanly on its own (0 lingering RAM).
        with tempfile.TemporaryDirectory(prefix="agy-daemon-exit-") as td:
            data_dir = Path(td)
            (data_dir / "state").mkdir()
            env = dict(
                os.environ,
                AGY_PANEL_DATA=str(data_dir),
                AGY_PANEL_MUTEX=rf"Local\AntigravityTaskPanel.Test.{os.getpid()}",
                AGY_PANEL_WAKE_EVENT=rf"Local\AntigravityTaskPanel.TestWake.{os.getpid()}",
            )
            t0 = time.monotonic()
            res = subprocess.run(
                [sys.executable, "-I", "-B", "-S", "-X", "utf8", str(SCRIPTS / "panel.py")],
                env=env,
                capture_output=True,
                timeout=12,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", "replace"))
            self.assertLess(elapsed, 8.0)
            status = json.loads((data_dir / "last_status.json").read_text(encoding="utf-8"))
            self.assertEqual(status["event"], "auto_exit")


if __name__ == "__main__":
    unittest.main(verbosity=2)
