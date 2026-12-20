from __future__ import annotations

import contextlib
import copy
import datetime
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import releaseconfig  # noqa: E402


def block(**changes: object) -> dict:
    base: dict = {"cadence": "weekly", "weekday": "friday", "next": "2026-12-25", "goal": "Ship it", "commit": ["A", "B"]}
    base.update(changes)
    return base


def project(release: object = None, name: str = "demo", with_release: bool = True) -> dict:
    result: dict = {"name": name}
    if with_release:
        result["release"] = block() if release is None else release
    return result


def run_check(ws: masflow.Workspace) -> tuple[int | str | None, str]:
    out = io.StringIO()
    code = None
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            masflow.cmd_check(ws)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue()


def workspace(root: Path, release: object) -> masflow.Workspace:
    config = json.loads((masflow.TEMPLATES_DIR / masflow.CONFIG_NAME).read_text(encoding="utf-8"))
    config = copy.deepcopy(config)
    config["projects"][0]["release"] = release
    return masflow.Workspace(root, config)


class ReleaseConfigTest(unittest.TestCase):
    def test_valid_block_without_capacity_has_no_problems(self) -> None:
        self.assertEqual(releaseconfig.problems(project()), [])
        parsed = releaseconfig.parse(project())
        assert parsed is not None
        self.assertIsNone(parsed.capacity_hours_week)
        self.assertEqual(parsed.next, datetime.date(2026, 12, 25))
        self.assertEqual(parsed.commit, ("A", "B"))
        with_capacity = releaseconfig.parse(project(block(capacity_hours_week=17)))
        assert with_capacity is not None
        self.assertEqual(with_capacity.capacity_hours_week, 17.0)

    def test_each_bad_key_is_named_with_project(self) -> None:
        missing = block()
        del missing["goal"]
        cases: list[tuple[str, object, str]] = [
            ("unknown cadence", block(cadence="daily"), "cadence"),
            ("case matters", block(cadence="Weekly"), "cadence"),
            ("unknown weekday", block(weekday="funday"), "weekday"),
            ("bad month", block(next="2026-13-01"), "next"),
            ("short year", block(next="26-12-25"), "next"),
            ("int date", block(next=20261225), "next"),
            ("datetime", block(next="2026-12-25T00:00"), "next"),
            ("wrong weekday", block(next="2026-12-24"), "next"),
            ("empty commit", block(commit=[]), "commit"),
            ("str commit", block(commit="A"), "commit"),
            ("int commit item", block(commit=[1]), "commit"),
            ("empty commit item", block(commit=[""]), "commit"),
            ("duplicate commit", block(commit=["A", "A"]), "commit"),
            ("control in commit", block(commit=["A\nB"]), "commit"),
            ("format char in commit", block(commit=["A" + chr(0x202E) + "B"]), "commit"),
            ("line separator in commit", block(commit=["A" + chr(0x2028) + "B"]), "commit"),
            ("long commit item", block(commit=["x" * 121]), "commit"),
            ("huge int capacity", block(capacity_hours_week=10**400), "capacity_hours_week"),
            ("empty goal", block(goal=""), "goal"),
            ("long goal", block(goal="x" * 501), "goal"),
            ("zero capacity", block(capacity_hours_week=0), "capacity_hours_week"),
            ("negative capacity", block(capacity_hours_week=-1), "capacity_hours_week"),
            ("bool capacity", block(capacity_hours_week=True), "capacity_hours_week"),
            ("str capacity", block(capacity_hours_week="17"), "capacity_hours_week"),
            ("nan capacity", block(capacity_hours_week=float("nan")), "capacity_hours_week"),
            ("inf capacity", block(capacity_hours_week=float("inf")), "capacity_hours_week"),
            ("missing key", missing, "goal"),
            ("unknown key", block(extra=1), "extra"),
            ("not an object", ["x"], ""),
        ]
        for label, release, key in cases:
            with self.subTest(label):
                found = releaseconfig.problems(project(release, name="demo"))
                self.assertTrue(found, label)
                self.assertTrue(all(line.startswith("project demo: release") for line in found), found)
                if key:
                    self.assertTrue(any(f"release.{key} " in line for line in found), found)
                else:
                    self.assertEqual(found, ["project demo: release must be an object"])

    def test_absent_block_has_no_problems(self) -> None:
        self.assertEqual(releaseconfig.problems(project(with_release=False)), [])
        self.assertIsNone(releaseconfig.parse(project(with_release=False)))

    def test_non_dict_project(self) -> None:
        for value in ([], "x", None):
            with self.subTest(repr(value)):
                found = releaseconfig.problems(value)
                self.assertEqual(len(found), 1)
                self.assertIn("not an object", found[0])
                self.assertTrue(found[0].isascii())
                with self.assertRaises(ValueError):
                    releaseconfig.parse(value)

    def test_escape_pieces_separately(self) -> None:
        found = releaseconfig.problems(project(block(cadence="daily"), name="n" * 300))
        self.assertEqual(len(found), 1)
        self.assertIn("release.cadence", found[0])
        self.assertEqual(len(releaseconfig.escape("a" * 600, 1000)), 600)
        self.assertEqual(len(releaseconfig.escape("a" * 600)), 200)

    def test_parse_raises_on_problems(self) -> None:
        with self.assertRaises(ValueError) as raised:
            releaseconfig.parse(project(block(cadence="daily")))
        self.assertIn("release.cadence", str(raised.exception))

    def test_problem_text_is_ascii(self) -> None:
        name = "n\u202e\n\u00e9"
        found = releaseconfig.problems(project(block(**{"k\u202e\n\u00e9": 1}), name=name))
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].isascii(), found[0])
        for fragment in ("\\u202e", "\\n", "\\xe9"):
            self.assertEqual(found[0].count(fragment), 2, found[0])

    def test_check_reports_bad_release_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = workspace(Path(tmp), block(cadence="daily"))
            name = ws.config["projects"][0].get("name")
            code, out = run_check(ws)
        self.assertEqual(code, 1)
        self.assertIn(f"project {name}: release.cadence", out)

    def test_check_import_failure_is_one_problem_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = workspace(Path(tmp), block(cadence="daily"))
            with mock.patch.dict(sys.modules, {"releaseconfig": None}):
                code, out = run_check(ws)
        self.assertEqual(code, 1)
        lines = [line for line in out.splitlines() if "release" in line and "cannot be validated" in line]
        self.assertEqual(len(lines), 1, out)
        self.assertIn("releaseconfig import failed", lines[0])
        self.assertNotIn("release.cadence", out)

    def test_module_is_imported_lazily(self) -> None:
        source = Path(masflow.__file__).read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"(?m)^(import|from) releaseconfig\b", source))


if __name__ == "__main__":
    unittest.main()
