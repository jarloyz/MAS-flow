"""METHOD-RELEASE-1 slice 5: `masflow.py release status` through masflow.main()."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import stat
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import masflow
import releasestatus
from tests.test_pipeline import CliCase

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
RUN_KEYS = {"date", "cadence", "weekday", "goal", "days_left", "capacity_hours_week", "counts", "ids", "unknown",
            "late", "tracks", "verdict", "drop"}


def block(offset: int = 3, **extra) -> dict:
    day = date.today() + timedelta(days=offset)
    found = {"cadence": "weekly", "weekday": WEEKDAYS[day.weekday()], "next": day.isoformat(), "goal": "ship it",
             "commit": ["A", "B"]}
    found.update(extra)
    return found


def snapshot(root: Path) -> dict:
    found = {}
    for current, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(current) / name
            info = os.lstat(path)
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if stat.S_ISREG(info.st_mode) else None
            found[str(path.relative_to(root))] = (stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns, digest)
    return found


class ReleaseCliTest(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.state = self.root / ".masflow"
        self.configure(block())

    def configure(self, release: object) -> None:
        path = self.root / "masflow.config.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        project = config["projects"][0]
        if release is None:
            project.pop("release", None)
        else:
            project["release"] = release
        path.write_text(json.dumps(config), encoding="utf-8")

    def cards(self, *ids: str) -> None:
        folder = self.state / "cards"
        (folder / "archive").mkdir(parents=True, exist_ok=True)
        (folder / "view.json").write_text("{}", encoding="utf-8")
        for card_id in ids:
            (folder / f"{card_id}.md").write_text(f"---\nid: {card_id}\ntitle: T\nstatus: ready\ntrack: full\n---\n",
                                                  encoding="utf-8")

    def status(self, *args: str) -> tuple[int, str]:
        return self.run_cli("release", "status", *args)

    def test_probe_emit_exit_codes(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
            masflow.emit({"status": "needs_human", "summary": "caf\u00e9 \u202e"}, ascii_only=True)
        self.assertNotEqual(raised.exception.code, 0)
        self.assertTrue(out.getvalue().isascii())
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            masflow.emit({"status": "success"}, ascii_only=True)
        self.assertEqual(raised.exception.code, 0)

    def test_text_report_without_capacity(self):
        self.cards("A", "B")
        code, output = self.status()
        self.assertEqual(code, 0, output)
        self.assertIn("project app", output)
        self.assertIn(block()["next"], output)
        self.assertIn("goal: ship it", output)
        self.assertIn("verdict:", output)
        self.assertNotIn("capacity", output)

    def test_invalid_block_refuses_without_partial_report(self):
        bad = block()
        del bad["goal"]
        self.configure(bad)
        for args in ((), ("--json",)):
            with self.subTest(args=args):
                code, output = self.status(*args)
                self.assertNotEqual(code, 0)
                self.assertNotIn("verdict", output)
                self.assertIn("goal is required", output)
        code, output = self.status("--json")
        self.assertEqual(json.loads(output)["status"], "needs_human")

    def test_json_document_shape_and_null_release(self):
        self.cards("A", "B")
        self.configure(block(-7))
        code, output = self.status("--json")
        self.assertEqual(code, 0)
        result = json.loads(output)
        self.assertEqual(result["status"], "success")
        release = result["data"]["projects"][0]["release"]
        self.assertEqual(set(release), RUN_KEYS)
        self.assertEqual(release["days_left"], -7)
        self.configure(None)
        code, output = self.status("--json")
        self.assertEqual(code, 0)
        self.assertIsNone(json.loads(output)["data"]["projects"][0]["release"])
        code, output = self.status()
        self.assertEqual(code, 0)
        self.assertIn("no release configured", output)

    def test_no_state_file_changes_on_any_run(self):
        events = self.state / "events.jsonl"
        bad = block()
        del bad["goal"]
        runs = [(block(), False), (bad, False), (None, False), (block(), True)]
        for release, migrated in runs:
            self.configure(release)
            if migrated:
                self.cards("A", "B")
            before = snapshot(self.state)
            for args in ((), ("--json",)):
                self.status(*args)
            self.assertEqual(snapshot(self.state), before)
        self.configure(block())
        events.unlink(missing_ok=True)
        before = snapshot(self.state)
        self.status()
        self.assertEqual(snapshot(self.state), before)
        self.assertFalse(events.exists())
        self.assertFalse(list(self.state.rglob("index.sqlite")))

    def test_untrusted_text_is_ascii_escaped(self):
        hostile = "caf\u00e9\u202e\x1b"
        self.configure(block(commit=[f"A{hostile}"], goal=f"g{hostile}"))
        for args in ((), ("--json",)):
            with self.subTest(args=args):
                code, output = self.status(*args)
                self.assertTrue(output.isascii(), output)
                self.assertNotIn("\x1b", output)
                self.assertNotEqual(code, 0)
                if args:
                    self.assertEqual(json.loads(output)["status"], "needs_human")
        self.configure(block(goal=f"g{hostile}"))
        code, output = self.status()
        self.assertEqual(code, 0)
        self.assertTrue(output.isascii(), output)
        self.assertIn("\\u202e", output)
        self.assertIn("\\xe9", output)
        self.assertNotIn("\x1b", output)

    def test_json_output_is_ascii_even_for_non_ascii_result(self):
        raw = {"agent": "masflow", "status": "success", "summary": "caf\u00e9 \u202e", "data": {}, "handoff_log": "l"}
        with mock.patch.object(releasestatus, "run", return_value=raw):
            code, output = self.status("--json")
        self.assertEqual(code, 0)
        self.assertTrue(output.isascii(), output)

    def test_module_is_imported_lazily(self):
        source = Path(masflow.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?m)^(import|from) release(status|config|pace)\b")
        self.assertIn('add_parser("release"', source)

    def test_broken_module_is_an_error_envelope(self):
        with mock.patch.dict(sys.modules, {"releasestatus": None}):
            code, output = self.status("--json")
            text_code, text = self.status()
        result = json.loads(output)
        self.assertEqual((code, result["status"]), (1, "error"))
        self.assertIn("release status failed", result["summary"])
        self.assertEqual(text_code, 1)
        self.assertNotIn("Traceback", text)

    def test_unexpected_exception_is_error_envelope(self):
        with mock.patch.object(releasestatus, "run", side_effect=RuntimeError("\u202e")):
            code, output = self.status("--json")
            text_code, text = self.status()
        result = json.loads(output)
        self.assertEqual((code, result["status"]), (1, "error"))
        self.assertTrue(output.isascii())
        self.assertIn("\\u202e", result["summary"])
        self.assertEqual(text_code, 1)
        self.assertTrue(text.isascii())
        self.assertNotIn("Traceback", output + text)

    def test_unknown_status_exits_one(self):
        bogus = {"agent": "masflow", "status": "bogus", "summary": "s", "data": {}, "handoff_log": "l"}
        with mock.patch.object(releasestatus, "run", return_value=bogus):
            code, _ = self.status()
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
