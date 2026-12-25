"""Paths and constants for Antigravity Task Panel."""
from __future__ import annotations

import os
from pathlib import Path

VERSION = "0.2.0"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
_DEFAULT_DATA = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "antigravity-task-panel"
DATA_DIR = Path(os.environ.get("AGY_PANEL_DATA") or _DEFAULT_DATA)
STATE_DIR = DATA_DIR / "state"
BACKUP_DIR = DATA_DIR / "backups"
ANCHORS_FILE = DATA_DIR / "anchors.json"
PROBE_REPORT = DATA_DIR / "probe_report.json"

GEMINI_CONFIG_DIR = Path(os.environ.get("AGY_GEMINI_CONFIG") or (Path.home() / ".gemini" / "config"))
AGY_HOME = Path(os.environ.get("AGY_HOME") or (Path.home() / ".gemini" / "antigravity"))
SUMMARIES_DB = AGY_HOME / "conversation_summaries.db"
ANNOTATIONS_DIR = AGY_HOME / "annotations"
HOOKS_JSON = GEMINI_CONFIG_DIR / "hooks.json"
RULES_DIR = GEMINI_CONFIG_DIR / "rules"
RULE_FILE = RULES_DIR / "live-task-panel.md"
HOOK_KEY = "antigravity-task-panel"
OVERLAY_MUTEX = os.environ.get("AGY_PANEL_MUTEX") or r"Local\AntigravityTaskPanel.Overlay.1"
WAKE_EVENT = os.environ.get("AGY_PANEL_WAKE_EVENT") or r"Local\AntigravityTaskPanel.Wake.1"

FINISH_HOLD = 3.2
FADE = 0.18
STALE = 75.0
EXPIRE = 15 * 60.0
IDLE_EXIT_GRACE = 2.0
