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
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import state  # noqa: E402
from tests import test_plancheck as plancheck_tests  # noqa: E402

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


class EventReadingCommandsTest(plancheck_tests.PlanCheckCase):
    """plan-check (not plan-seal): it fetches first, then reads the events under the lock, so a refusal here proves
    the reader itself refused. Run through `masflow.main` so the real `EventLogError` -> `refuse` wiring is used."""

    def run_main(self) -> tuple[int | None, str, list[BaseException]]:
        out = io.StringIO()
        result: dict = {}
        caught: list[BaseException] = []

        def work():
            try:
                masflow.main()
            except SystemExit as exc:
                result["code"] = exc.code
            except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
                caught.append(exc)

        argv = ["masflow.py", "plan-check", plancheck_tests.PLAN]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(masflow, "find_workspace", return_value=self.ws), \
                mock.patch("sys.stdout", out):
            thread = threading.Thread(target=work, daemon=True)
            thread.start()
            thread.join(20)
        self.assertFalse(thread.is_alive(), "plan-check blocked on events.jsonl")
        return result.get("code"), out.getvalue(), caught

    def test_event_reading_commands_refuse_fifo_and_directory_log(self):
        self.sealed_plan()
        events = self.state / "events.jsonl"
        handoff = self.state / "handoff.md"
        handoff.write_bytes(b"live handoff\n")
        events.unlink()
        for kind in ("fifo", "directory"):
            with self.subTest(kind=kind):
                if kind == "fifo":
                    os.mkfifo(events)
                else:
                    events.mkdir()
                try:
                    code, printed, caught = self.run_main()
                finally:
                    if events.is_dir():
                        events.rmdir()
                    else:
                        events.unlink()
                self.assertEqual(caught, [])
                self.assertEqual(code, 1, printed)
                envelope = json.loads(printed)
                self.assertEqual(envelope["status"], "error")
                self.assertIn("events.jsonl", envelope["summary"])
                self.assertNotIn("Traceback", printed)
                self.assertEqual(handoff.read_bytes(), b"live handoff\n")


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

    def test_template_and_sync_deny_state_protections(self):
        paths = ["index.sqlite*", "index.sqlite.tmp-*/**", ".gitignore", "classify-proposal.json"]
        literals = [f"{tool}(/{{workspace}}/.masflow/{path})" for path in paths for tool in ("Edit", "Write")]
        self.assertEqual(len(literals), 8)
        deny = self.config["claude_code"]["permissions"]["deny"]
        for literal in literals:
            self.assertIn(literal, deny)
        expanded = [literal.replace("{workspace}", str(self.root)) for literal in literals]
        self.assertIn(f"Edit(/{self.root}/.masflow/index.sqlite*)", expanded)
        masflow.write_claude_settings(masflow.Workspace(self.root, self.config))
        settings = self.root / ".claude" / "settings.json"
        written = json.loads(settings.read_text(encoding="utf-8"))["permissions"]["deny"]
        for rule in expanded:
            self.assertIn(rule, written)
        dropped = json.loads(json.dumps(self.config))
        dropped["claude_code"]["permissions"]["deny"].remove(literals[0])
        other = self.root / "other"
        other.mkdir()
        masflow.write_claude_settings(masflow.Workspace(other, dropped))
        written = json.loads((other / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]
        self.assertNotIn(expanded[0].replace(str(self.root), str(other)), written)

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


def tree(root: Path) -> dict:
    """Every path under `root` with its bytes (None for links and directories)."""
    result: dict[str, bytes | None] = {}
    for current, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(current) / name
            result[str(path.relative_to(root))] = (
                path.read_bytes() if path.is_file() and not path.is_symlink() else None)
    return result


class IntakeWiringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        self.ws = masflow.Workspace(self.root, self.config)
        cards = self.ws.state_dir / "cards"
        cards.mkdir(parents=True)
        (cards / "view.json").write_text("{}", encoding="utf-8")
        (self.ws.state_dir / "events.jsonl").write_text("", encoding="utf-8")
        self.proposal = self.root / "proposal.json"
        self.proposal.write_text('{"version": 1}', encoding="utf-8")

    def call(self, **fields) -> dict:
        out = io.StringIO()
        with mock.patch("sys.stdout", out), self.assertRaises(SystemExit):
            masflow.cmd_intake(self.ws, SimpleNamespace(**fields))
        return json.loads(out.getvalue())

    def test_intake_report_unchanged_without_apply(self):
        report = {"agent": "masflow", "status": "success", "summary": "s", "data": {}, "handoff_log": "l"}
        with mock.patch("intake.run", return_value=report) as run:
            result = self.call()
        run.assert_called_once()
        self.assertEqual(result["summary"], "s")

    def test_intake_approve_without_apply_rejected(self):
        with mock.patch("intake.run") as run:
            result = self.call(apply=None, approve="abc")
        self.assertEqual(result["status"], "rejected")
        run.assert_not_called()

    def test_intake_apply_import_failure_is_error_envelope(self):
        with mock.patch.dict(sys.modules, {"intakeapply": None}):
            result = self.call(apply=self.proposal, approve=None)
        self.assertEqual(result["status"], "error")
        self.assertIn("cannot be imported", result["summary"])

    def test_intake_apply_symlink_writes_nothing(self):
        link = self.root / "link.json"
        link.symlink_to(self.proposal)
        before = tree(self.ws.state_dir)
        result = self.call(apply=link, approve="deadbeef")
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(tree(self.ws.state_dir), before)

    def test_intake_approve_without_terminal_writes_nothing(self):
        digest = self.call(apply=self.proposal, approve=None)["data"]["digest"]
        before = tree(self.ws.state_dir)
        with mock.patch.object(masflow, "terminal_attached", return_value=False), \
                mock.patch("builtins.input") as typed:
            result = self.call(apply=self.proposal, approve=digest)
        typed.assert_not_called()
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(tree(self.ws.state_dir), before)

    def test_intake_apply_passes_human_confirms(self):
        done = {"agent": "masflow", "status": "success", "summary": "s", "data": {}, "handoff_log": "l"}
        with mock.patch("intakeapply.run", return_value=done) as run:
            self.call(apply=self.proposal, approve="abc")
        args, kwargs = run.call_args
        self.assertEqual(args[1], self.proposal)
        self.assertEqual(kwargs["approve"], "abc")
        self.assertIs(kwargs["confirm"], masflow.human_confirms)

    def test_template_and_sync_deny_intake_approve(self):
        rule = "Bash(*masflow*intake*--approve*)"
        self.assertIn(rule, self.config["claude_code"]["permissions"]["deny"])
        masflow.write_claude_settings(self.ws)
        written = json.loads((self.root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertIn(rule, written["permissions"]["deny"])
        self.assertTrue(fnmatch.fnmatchcase("python3 /x/masflow.py intake --apply p.json --approve d", "*masflow*intake*--approve*"))


class UnsafeStateWiringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        shutil.copy(TEMPLATE, self.root / masflow.CONFIG_NAME)
        self.cli("init", "--yes")
        self.state_dir = self.root / ".masflow"
        self.outside = self.root / "outside.txt"
        self.outside.write_text("keep\n", encoding="utf-8")

    def cli(self, *args: str) -> tuple[int, dict]:
        done = subprocess.run([sys.executable, str(SCRIPT), "--workspace", str(self.root), *args],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertNotIn("Traceback", done.stdout + done.stderr)
        try:
            return done.returncode, json.loads(done.stdout)
        except json.JSONDecodeError:
            return done.returncode, {}

    def test_log_and_board_note_refuse_hard_linked_event_log(self):
        cards = self.state_dir / "cards"
        cards.mkdir(exist_ok=True)
        (cards / "view.json").write_text("{}", encoding="utf-8")
        events = self.state_dir / "events.jsonl"
        events.unlink(missing_ok=True)
        events.write_text("one\n", encoding="utf-8")
        twin = self.root / "events-twin.jsonl"
        os.link(events, twin)
        handoff = self.state_dir / "handoff.md"
        handoff_before = handoff.read_bytes()
        cards_before = tree(cards)
        code, envelope = self.cli("log", "--agent", "x", "--status", "success", "--message", "m")
        self.assertEqual(code, 1)
        self.assertEqual(envelope["status"], "error")
        self.assertIn("events.jsonl", envelope["summary"])
        self.cli("board", "note", "C-1", "a remark")
        self.assertEqual(handoff.read_bytes(), handoff_before)
        self.assertEqual(tree(cards), cards_before)
        self.assertEqual(events.read_bytes(), b"one\n")
        self.assertEqual(twin.read_bytes(), b"one\n")

    def test_unsafe_lock_ends_in_envelope(self):
        lock = self.state_dir / ".lock"
        lock.write_text("content", encoding="utf-8")
        handoff = self.state_dir / "handoff.md"
        before = handoff.read_bytes()
        code, envelope = self.cli("log", "--agent", "x", "--status", "success", "--message", "m")
        self.assertEqual(code, 1)
        self.assertEqual(envelope["status"], "error")
        self.assertIn("unsafe state file refused", envelope["summary"])
        self.assertEqual(handoff.read_bytes(), before)
        lock.write_text("", encoding="utf-8")
        cards = self.state_dir / "cards"
        self.assertEqual(self.cli("board", "add", "C-1", "--title", "First")[1]["status"], "success")
        (cards / ".lock").write_text("outside-ish content", encoding="utf-8")
        code, envelope = self.cli("board", "note", "C-1", "a remark")
        self.assertEqual(envelope["status"], "needs_human")
        self.assertEqual((cards / ".lock").read_text(encoding="utf-8"), "outside-ish content")
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")


if __name__ == "__main__":
    unittest.main()
