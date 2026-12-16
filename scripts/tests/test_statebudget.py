"""statebudget: measuring state files against budgets, sections to split, config validation."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import statebudget  # noqa: E402


class StateBudgetTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def write_all(self, skip: tuple[str, ...] = ()) -> None:
        for name in statebudget.STATE_FILES:
            if name not in skip:
                (self.dir / name).write_text("# t\n\nsmall\n", encoding="utf-8")

    def record(self, config: dict, name: str) -> dict:
        return next(r for r in statebudget.measure(self.dir, config) if r["file"] == name)

    def test_probe_fifo_is_refused_without_blocking(self) -> None:
        os.mkfifo(self.dir / "lessons.md")
        result: list[dict] = []
        worker = threading.Thread(target=lambda: result.extend(statebudget.measure(self.dir, {})), daemon=True)
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        lessons = next(r for r in result if r["file"] == "lessons.md")
        self.assertEqual(lessons["state"], "unreadable")

    def test_reports_every_state_file_with_its_default(self) -> None:
        self.write_all()
        records = statebudget.measure(self.dir, {})
        self.assertEqual([r["file"] for r in records], list(statebudget.STATE_FILES))
        for record in records:
            self.assertEqual(record["source"], "default")
            self.assertEqual(record["budget"], statebudget.DEFAULT_STATE_BUDGETS[record["file"]])
            self.assertEqual(record["bytes"], len("# t\n\nsmall\n"))
        report = statebudget.check(self.dir, {})
        self.assertEqual(len(report["lines"]), 6)
        self.assertEqual((report["warnings"], report["problems"]), ([], []))

    def test_missing_file_is_absent_not_a_problem(self) -> None:
        self.write_all(skip=("history.md",))
        record = self.record({}, "history.md")
        self.assertEqual(record["state"], "absent")
        self.assertIsNone(record["bytes"])
        report = statebudget.check(self.dir, {})
        self.assertTrue(any(line.startswith("history.md: absent") for line in report["lines"]))
        self.assertEqual((report["warnings"], report["problems"]), ([], []))

    def test_configured_budget_applies_to_that_file_only(self) -> None:
        self.write_all()
        records = {r["file"]: r for r in statebudget.measure(self.dir, {"state_budgets": {"lessons.md": 100}})}
        self.assertEqual((records["lessons.md"]["budget"], records["lessons.md"]["source"]), (100, "config"))
        for name, record in records.items():
            if name != "lessons.md":
                self.assertEqual(record["source"], "default")
                self.assertEqual(record["budget"], statebudget.DEFAULT_STATE_BUDGETS[name])

    def over_config(self) -> dict:
        body = "preamble\n## small\nx\n## big\n" + "y" * 300 + "\n## accent\néééééééééé\n"
        (self.dir / "lessons.md").write_text(body, encoding="utf-8")
        return {"state_budgets": {"lessons.md": 50}}

    def test_over_budget_names_largest_sections_first(self) -> None:
        config = self.over_config()
        sections = self.record(config, "lessons.md")["sections"]
        self.assertEqual([h for h, _ in sections], ["## big", "## accent", "## small"])
        self.assertEqual(sections[0][1], len("## big\n") + 301)
        self.assertEqual(sections[1][1], len("## accent\n") + 20 + 1)
        long_heading = "## \x1b[31m" + "z" * 200
        (self.dir / "lessons.md").write_text(long_heading + "\nbody\n", encoding="utf-8")
        report = statebudget.check(self.dir, config)
        split = next(line for line in report["lines"] if "split or rotate:" in line)
        self.assertIn("\\x1b", split)
        self.assertNotIn("\x1b", split)
        heading = split.split("split or rotate: ")[1].rsplit(" (", 1)[0]
        self.assertLessEqual(len(heading), 80)
        (self.dir / "lessons.md").write_text("## Cuarentena — raíz y área\n" + "body\n" * 20, encoding="utf-8")
        report = statebudget.check(self.dir, config)
        split = next(line for line in report["lines"] if "split or rotate:" in line)
        self.assertIn("Cuarentena — raíz y área", split)
        self.assertNotIn("\\u", split)
        self.assertNotIn("\\x", split)

    def test_over_budget_without_sections_prints_no_split_line(self) -> None:
        (self.dir / "lessons.md").write_text("no sections here\n" * 20, encoding="utf-8")
        report = statebudget.check(self.dir, {"state_budgets": {"lessons.md": 50}})
        self.assertTrue(any(line.startswith("lessons.md: ") for line in report["lines"]))
        self.assertFalse(any("split or rotate" in line for line in report["lines"]))
        self.assertEqual(len(report["warnings"]), 1)

    def test_fenced_heading_is_not_a_section(self) -> None:
        text = "## real\n```\n## fake\n```\n~~~\n## fake2\n~~~\n## other\nx\n"
        self.assertEqual([h for h, _ in statebudget.largest_sections(text, 10)], ["## real", "## other"])

    def test_over_budget_is_a_warning_by_default(self) -> None:
        config = self.over_config()
        report = statebudget.check(self.dir, config)
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("lessons.md", report["warnings"][0])
        self.assertEqual(report["problems"], [])

    def test_strict_turns_the_warning_into_a_problem(self) -> None:
        config = self.over_config()
        config["state_budgets"]["strict"] = True
        report = statebudget.check(self.dir, config)
        self.assertEqual(report["warnings"], [])
        self.assertEqual(len(report["problems"]), 1)
        size = (self.dir / "lessons.md").stat().st_size
        self.assertIn(f"lessons.md is {size} B (state_budgets.lessons.md = 50)", report["problems"][0])

    def test_unreadable_file_under_strict_is_a_problem(self) -> None:
        self.write_all(skip=("history.md",))
        (self.dir / "history.md").mkdir()
        report = statebudget.check(self.dir, {"state_budgets": {"strict": True}})
        self.assertEqual(len(report["problems"]), 1)
        self.assertIn("history.md is unreadable (state_budgets.history.md =", report["problems"][0])
        self.assertEqual(report["warnings"], [])

    def test_bad_config_fails_closed(self) -> None:
        bad_blocks = [{"lessons.md": value} for value in (0, -1, "10", 1.5, True, None)]
        bad_blocks += [{"strict": "yes"}, {"strict": 1}, {"surprise": 5}]
        for block in bad_blocks:
            config = {"state_budgets": block}
            report = statebudget.check(self.dir, config)
            key = next(iter(block))
            self.assertEqual(report["lines"], [], block)
            self.assertTrue(report["problems"] and all(p.startswith("config.state_budgets") for p in report["problems"]))
            self.assertIn(key, report["problems"][0])
            with self.assertRaises(ValueError):
                statebudget.measure(self.dir, config)
        report = statebudget.check(self.dir, {"state_budgets": ["x"]})
        self.assertEqual(report["lines"], [])
        self.assertEqual(len(report["problems"]), 1)

    def test_unreadable_files_are_refused_without_blocking(self) -> None:
        self.write_all(skip=("lessons.md", "history.md"))
        target = self.dir / "target.md"
        target.write_text("x" * 100000, encoding="utf-8")
        os.symlink(target, self.dir / "lessons.md")
        (self.dir / "history.md").mkdir()
        records = {r["file"]: r for r in statebudget.measure(self.dir, {})}
        for name in ("lessons.md", "history.md"):
            self.assertEqual(records[name]["state"], "unreadable")
            self.assertIsNone(records[name]["bytes"])
        report = statebudget.check(self.dir, {})
        self.assertEqual(len(report["warnings"]), 2)
        self.assertEqual(report["problems"], [])

    def test_probe_read_capped_dir_fd_refuses_a_symlink(self) -> None:
        (self.dir / "real.md").write_text("secret", encoding="utf-8")
        os.symlink(self.dir / "real.md", self.dir / "link.md")
        descriptor = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, descriptor)
        self.assertEqual(statebudget.read_capped("real.md", dir_fd=descriptor), (6, b"secret"))
        with self.assertRaises(ValueError):
            statebudget.read_capped("link.md", dir_fd=descriptor)

    def test_read_capped_refuses_unsafe_files(self) -> None:
        (self.dir / "real.md").write_text("x" * 100, encoding="utf-8")
        os.symlink(self.dir / "real.md", self.dir / "link.md")
        os.mkfifo(self.dir / "pipe.md")
        (self.dir / "sub.md").mkdir()
        for name in ("link.md", "pipe.md", "sub.md"):
            outcome: list[object] = []

            def attempt(name: str = name, outcome: list[object] = outcome) -> None:
                try:
                    statebudget.read_capped(self.dir / name)
                except (OSError, ValueError) as exc:
                    outcome.append(exc)

            worker = threading.Thread(target=attempt, daemon=True)
            worker.start()
            worker.join(5)
            self.assertFalse(worker.is_alive(), name)
            self.assertEqual(len(outcome), 1, name)
        self.assertEqual(statebudget.read_capped(self.dir / "real.md", cap=10), (100, b"x" * 10))

    def area(self, name: str, size: int) -> dict:
        return {"file": name, "bytes": size, "text": "## big\n" + "y" * size}

    def test_split_budgets_warn_and_strict_fails(self) -> None:
        self.write_all()
        (self.dir / "lessons.md").write_text("## s\n" + "z" * 9000, encoding="utf-8")
        areas = [self.area("areas/lessons/a.md", 13000), self.area("areas/lessons/b.md", 10)]
        report = statebudget.check(self.dir, {}, indexes=["lessons.md"], areas=areas)
        self.assertTrue(any(line.startswith("lessons.md (index): ") and "budget 8192 B (default)" in line for line in report["lines"]))
        self.assertTrue(any(line.startswith("areas/lessons/a.md (area): 13000 B, budget 12288 B") for line in report["lines"]))
        self.assertEqual([line for line in report["lines"] if not line.startswith("  ")][6:8], [
            line for line in report["lines"] if "(area)" in line])
        self.assertEqual(len(report["warnings"]), 2)
        self.assertIn("(state_budgets.index = 8192)", report["warnings"][0])
        self.assertIn("areas/lessons/a.md is 13000 B (state_budgets.area = 12288)", report["warnings"][1])
        self.assertEqual(report["problems"], [])
        strict = {"state_budgets": {"strict": True, "index": 20000, "area": 5}}
        report = statebudget.check(self.dir, strict, indexes=["lessons.md"], areas=areas)
        self.assertEqual(report["warnings"], [])
        self.assertEqual(len(report["problems"]), 2)
        self.assertIn("state_budgets.area = 5", report["problems"][0])
        self.assertIn("budget 20000 B (config)", " ".join(report["lines"]))
        named = {"state_budgets": {"lessons.md": 10}}
        report = statebudget.check(self.dir, named, indexes=["lessons.md"])
        self.assertIn("budget 8192 B (default)", next(l for l in report["lines"] if l.startswith("lessons.md (index)")))
        escaped = statebudget.check(self.dir, {}, areas=[self.area("areas/x/\x1b[31m.md", 1)])
        self.assertTrue(any("\\x1b" in line for line in escaped["lines"]))
        self.assertFalse(any("\x1b" in line for line in escaped["lines"]))
        plain = statebudget.check(self.dir, {})
        self.assertEqual(plain, statebudget.check(self.dir, {}, indexes=(), areas=()))

    def test_bad_split_budget_is_a_config_problem(self) -> None:
        for key in ("index", "area"):
            for value in (0, -1, "10", 1.5, True, None):
                report = statebudget.check(self.dir, {"state_budgets": {key: value}})
                self.assertEqual(report["lines"], [], (key, value))
                self.assertEqual(report["problems"], [f"config.state_budgets.{key} must be a positive integer"])
            self.assertEqual(statebudget.config_problems({"state_budgets": {key: 5}}), [])


if __name__ == "__main__":
    unittest.main()
