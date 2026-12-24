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
