"""METHOD-9c slice 2: `masflow.py context --files` through masflow.main()."""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

import areafiles
import contextfiles
import masflow
from tests import test_areas_cli
from tests.test_pipeline import CliCase

MARKER = areafiles.MARKER


class ContextCliTest(CliCase):
    put = test_areas_cli.AreasCliTest.put
    split = test_areas_cli.AreasCliTest.split

    def setUp(self) -> None:
        super().setUp()
        self.state_dir = self.root / ".masflow"
        (self.root / "src").mkdir()
        (self.root / "src" / "a.py").write_text("a\n", encoding="utf-8")
        (self.root / "docs").mkdir()
        (self.root / "docs" / "d.md").write_text("d\n", encoding="utf-8")
        self.split("product_map.md", areas=("code", "docs"), covers="app:src/*.py")
        self.put("areas/product_map/docs.md", "---\ncovers: [app:docs/*.md]\n---\n### docs\n")

    def context(self, *args: str) -> tuple[int, dict, str]:
        code, output = self.run_cli("context", *args)
        return code, json.loads(output), output

    def snapshot(self) -> dict:
        result = {}
        for current, dirs, files in os.walk(self.root / ".masflow"):
            for name in dirs + files:
                path = Path(current) / name
                stat = os.lstat(path)
                result[str(path)] = (stat.st_mtime_ns, stat.st_size, path.read_bytes() if path.is_file() else None)
        return result

    def test_command_prints_the_selection(self):
        code, result, _ = self.context("--files", "src/a.py")
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "success")
        product = next(d for d in result["data"]["documents"] if d["document"] == "product_map.md")
        self.assertEqual(product["areas"], ["areas/product_map/code.md"])
        self.assertEqual(product["mode"], "areas")
        self.assertEqual(result["data"]["files"], ["app:src/a.py"])
        self.assertIn("product_map.md areas", result["summary"])

    def test_refusals_exit_non_zero_with_the_envelope(self):
        code, result, _ = self.context("--files", "../x.py")
        self.assertEqual((code, result["status"]), (2, "rejected"))
        self.assertEqual(result["data"]["refused"], [{"file": "../x.py", "reason": "'..' segment"}])
        code, result, _ = self.context()
        self.assertEqual((code, result["status"]), (2, "rejected"))
        self.put("areas/product_map/code.md", "no header\n")
        code, result, _ = self.context("--files", "src/a.py")
        self.assertEqual((code, result["status"]), (3, "needs_human"))
        self.assertNotIn("documents", result["data"])

    def test_repeated_files_option_adds_up(self):
        code, result, _ = self.context("--files", "tools/missing.sh", "--files", "src/a.py", "docs/d.md")
        self.assertEqual(code, 0)
        self.assertEqual(result["data"]["files"], ["app:tools/missing.sh", "app:src/a.py", "app:docs/d.md"])
        product = next(d for d in result["data"]["documents"] if d["document"] == "product_map.md")
        self.assertEqual((product["mode"], product["unmatched"]), ("all_areas", ["app:tools/missing.sh"]))
        self.assertEqual(len(product["areas"]), 2)

    def test_every_run_is_read_only(self):
        events = self.root / ".masflow" / "events.jsonl"
        self.assertTrue(events.exists())
        before = self.snapshot()
        statuses = []
        statuses.append(self.context("--files", "src/a.py")[1]["status"])
        statuses.append(self.context("--files", "")[1]["status"])
        with mock.patch.dict(sys.modules, {"contextfiles": None}):
            statuses.append(self.context("--files", "src/a.py")[1]["status"])
        self.assertEqual(self.snapshot(), before)
        self.put("areas/product_map/code.md", "no header\n")
        broken = self.snapshot()
        statuses.append(self.context("--files", "src/a.py")[1]["status"])
        self.assertEqual(self.snapshot(), broken)
        self.assertEqual(statuses, ["success", "rejected", "error", "needs_human"])

    def test_broken_module_is_an_error_envelope(self):
        with mock.patch.dict(sys.modules, {"contextfiles": None}):
            code, result, _ = self.context("--files", "src/a.py")
        self.assertEqual((code, result["status"]), (1, "error"))
        self.assertIn("context failed", result["summary"])
        with mock.patch.object(contextfiles, "run", side_effect=RuntimeError("boom ‮")):
            code, result, output = self.context("--files", "src/a.py")
        self.assertEqual((code, result["status"]), (1, "error"))
        self.assertEqual(result["summary"], "context failed: boom \\u202e")
        self.assertTrue(output.isascii())

    def test_module_is_imported_lazily(self):
        source = Path(masflow.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?m)^(import|from) contextfiles\b")
        self.assertIn('add_parser("context"', source)

    def test_output_is_ascii(self):
        hostile = "café‮\x85.py"
        code, result, output = self.context("--files", hostile)
        self.assertEqual(code, 0)
        self.assertTrue(output.isascii())
        self.assertEqual(result["data"]["files"], ["app:café\\u202e\\x85.py"])
        self.assertNotRegex(result["summary"] + result["handoff_log"], r"caf|\\u202e")
        self.assertEqual(result["summary"], result["handoff_log"])
        self.assertTrue(re.fullmatch(r"[ -~]+", result["summary"]))


if __name__ == "__main__":
    unittest.main()
