"""CARDS-2 slice 2: events.jsonl is never followed through a link, and the board/deny wiring is in place."""
from __future__ import annotations

import fnmatch
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import state  # noqa: E402

SCRIPT = masflow.MASFLOW_DIR / "scripts" / "masflow.py"
TEMPLATE = masflow.TEMPLATES_DIR / masflow.CONFIG_NAME
BOARD_RULES = ["Bash(*masflow*board*migrate*--apply*)", "Edit(/{workspace}/.masflow/cards/**)",
               "Write(/{workspace}/.masflow/cards/**)"]


class EventLogGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state_dir = self.root / "state"
        self.state_dir.mkdir()
        self.outside = self.root / "outside.txt"
        self.outside.write_text("keep\n", encoding="utf-8")

    def test_append_event_refuses_symlink_target_unchanged(self):
        (self.state_dir / "events.jsonl").symlink_to(self.outside)
        before = self.outside.stat()
        with self.assertRaises(state.EventLogError):
            state.append_event(self.state_dir, {"a": 1})
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")
        self.assertEqual(self.outside.stat().st_mtime_ns, before.st_mtime_ns)

    def test_append_ascii_event_refuses_symlink(self):
        target = self.root / "missing-target.txt"
        (self.state_dir / "events.jsonl").symlink_to(target)
        with self.assertRaises(state.EventLogError):
            state.append_ascii_event(self.state_dir, {"a": 1})
        self.assertFalse(target.exists())

    def test_check_event_log_creates_nothing(self):
        missing = self.root / "nope"
        state.check_event_log(missing)
        self.assertFalse(missing.exists())
        state.check_event_log(self.state_dir)
        self.assertFalse((self.state_dir / "events.jsonl").exists())
        (self.state_dir / "events.jsonl").mkdir()
        with self.assertRaises(state.EventLogError):
            state.check_event_log(self.state_dir)
        (self.state_dir / "events.jsonl").rmdir()
        os.mkfifo(self.state_dir / "events.jsonl")
        with self.assertRaises(state.EventLogError):
            state.check_event_log(self.state_dir)

    def test_log_with_symlinked_events_is_error_envelope(self):
        shutil.copy(TEMPLATE, self.root / masflow.CONFIG_NAME)
        init = subprocess.run([sys.executable, str(SCRIPT), "--workspace", str(self.root), "init", "--yes"],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
        events = self.root / ".masflow" / "events.jsonl"
        events.unlink(missing_ok=True)
        events.symlink_to(self.outside)
        handoff = self.root / ".masflow" / "handoff.md"
        handoff_before = handoff.read_text(encoding="utf-8")
        done = subprocess.run([sys.executable, str(SCRIPT), "--workspace", str(self.root), "log", "--agent", "x",
                               "--status", "success", "--message", "m"],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["status"], "error")
        self.assertNotIn("Traceback", done.stdout + done.stderr)
        self.assertEqual(handoff.read_text(encoding="utf-8"), handoff_before)
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")


class BoardWiringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = json.loads(TEMPLATE.read_text(encoding="utf-8"))

    def test_template_and_sync_deny_board_migrate_apply(self):
        deny = self.config["claude_code"]["permissions"]["deny"]
        for rule in BOARD_RULES:
            self.assertIn(rule, deny)
        masflow.write_claude_settings(masflow.Workspace(self.root, self.config))
        written = json.loads((self.root / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]
        self.assertIn("Bash(*masflow*board*migrate*--apply*)", written)
        self.assertIn(f"Edit(/{self.root}/.masflow/cards/**)", written)
        self.assertIn(f"Write(/{self.root}/.masflow/cards/**)", written)
        body = "*masflow*board*migrate*--apply*"
        base = "python3 /x/MAS-Flow/scripts/masflow.py board migrate"
        self.assertTrue(fnmatch.fnmatchcase(base + " --apply", body))
        self.assertTrue(fnmatch.fnmatchcase(base + "  --apply", body))
        self.assertFalse(fnmatch.fnmatchcase(base, body))
        self.assertFalse(fnmatch.fnmatchcase("python3 /x/MAS-Flow/scripts/masflow.py board render", body))

    def test_board_passes_human_confirms(self):
        seen = {}

        def run(state_dir, args):
            seen["args"] = args
            return {"agent": "masflow", "status": "success", "summary": "s", "data": {}, "handoff_log": "l"}

        args = SimpleNamespace()
        ws = masflow.Workspace(self.root, self.config)
        with mock.patch.object(masflow, "_load_boardcli", return_value=SimpleNamespace(run=run)):
            with mock.patch("sys.stdout"), self.assertRaises(SystemExit):
                masflow.cmd_board(ws, args)
        self.assertIs(seen["args"].confirm, masflow.human_confirms)

    def test_board_without_board_command_emits_non_ascii(self):
        def run(state_dir, args):
            return {"agent": "masflow", "status": "success", "summary": "café", "data": {}, "handoff_log": "l"}

        ws = masflow.Workspace(self.root, self.config)
        out = io.StringIO()
        with mock.patch.object(masflow, "_load_boardcli", return_value=SimpleNamespace(run=run)):
            with mock.patch("sys.stdout", out), self.assertRaises(SystemExit):
                masflow.cmd_board(ws, SimpleNamespace())
        printed = out.getvalue()
        self.assertIn("café", printed)
        self.assertEqual(json.loads(printed)["summary"], "café")

    def test_human_confirms_false_without_terminal(self):
        with mock.patch.object(masflow, "terminal_attached", return_value=False), \
                mock.patch("builtins.input") as typed, mock.patch("sys.stdin") as stdin:
            self.assertFalse(masflow.human_confirms("MIGRATE 3", "q"))
        typed.assert_not_called()
        stdin.readline.assert_not_called()


if __name__ == "__main__":
    unittest.main()
