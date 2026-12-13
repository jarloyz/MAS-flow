from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cardstore  # noqa: E402
import hygiene  # noqa: E402
import intake  # noqa: E402
import state  # noqa: E402


def snapshot(root: Path) -> dict:
    result: dict[str, bytes | None] = {}
    for current, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(current) / name
            rel = str(path.relative_to(root))
            result[rel] = path.read_bytes() if path.is_file() and not path.is_symlink() else None
    return result


def card_text(card_id: str, status: str = "ready", title: str = "T", body: str = "", **fields: str) -> str:
    lines = ["---", f"id: {card_id}", f"title: {title}", f"status: {status}"]
    lines += [f"{key}: {value}" for key, value in fields.items()]
    return "\n".join(lines) + "\n---\n" + body


class IntakeCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "state"
        self.cards = self.state / "cards"
        self.cards.mkdir(parents=True)
        (self.cards / "view.json").write_text("{}", encoding="utf-8")
        (self.state / "events.jsonl").write_text("", encoding="utf-8")

    def add(self, card_id: str, **kwargs) -> None:
        (self.cards / f"{card_id}.md").write_text(card_text(card_id, **kwargs), encoding="utf-8")

    def run_intake(self, projects: list | None = None) -> dict:
        return intake.run(self.state, projects or [])


class StoreGuardTest(IntakeCase):
    def test_unmigrated_store_needs_human_and_creates_nothing(self):
        for setup in ("no_cards", "no_view"):
            with self.subTest(setup):
                tmp = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, tmp)
                if setup == "no_view":
                    (tmp / "cards").mkdir()
                before = snapshot(tmp)
                result = intake.run(tmp, [])
                self.assertEqual(result["status"], "needs_human")
                self.assertIn("board migrate --apply", result["summary"])
                self.assertEqual(snapshot(tmp), before)

    def test_symlinked_view_or_card_needs_human(self):
        self.add("C-1")
        target = Path(self._tmp.name) / "elsewhere.md"
        target.write_text(card_text("C-2"), encoding="utf-8")
        os.symlink(target, self.cards / "C-2.md")
        before = snapshot(self.state)
        self.assertEqual(self.run_intake()["status"], "needs_human")
        self.assertEqual(snapshot(self.state), before)
        self.assertFalse((self.cards / ".lock").exists())

        (self.cards / "C-2.md").unlink()
        (self.cards / "view.json").unlink()
        os.symlink(target, self.cards / "view.json")
        before = snapshot(self.state)
        self.assertEqual(self.run_intake()["status"], "needs_human")
        self.assertEqual(snapshot(self.state), before)
        self.assertFalse((self.cards / ".lock").exists())


class SevValueTest(IntakeCase):
    def test_quoted_empty_sev_is_bad_sev(self):
        self.add("C-1", sev='""')
        data = self.run_intake()["data"]
        self.assertEqual(data["bad_sev"], [{"id": "C-1", "value": ""}])

    def test_bare_sev_is_absent(self):
        self.add("C-1", sev="")
        self.add("C-2", sev="null")
        data = self.run_intake()["data"]
        self.assertEqual(data["bad_sev"], [])
        for card in data["cards"]:
            with self.subTest(card=card["id"]):
                self.assertNotIn("sev", card["fields"])


class ReportTest(IntakeCase):
    def test_report_lists_cards_edges_cycles(self):
        self.add("A", after="B", files="a.py", classified="2026-01-01")
        self.add("B", after="A", files="b.py", classified="2026-01-01", status="inbox")
        self.add("C", blocks="A, nothing-here", files="c.py", classified="2026-01-01")
        result = self.run_intake()
        self.assertEqual(result["status"], "success")
        data = result["data"]
        self.assertEqual([c["id"] for c in data["cards"]], ["A", "B", "C"])
        self.assertEqual(data["cycles"], [["A", "B"]])
        self.assertIn({"from": "C", "to": "A", "kind": "blocks"}, data["edges"])
        self.assertEqual(data["external"], [{"card": "C", "kind": "blocks", "target": "nothing-here"}])

    def test_report_overlaps(self):
        self.add("A", files="scripts/foo_test.py")
        self.add("B", files="scripts/foo.py")
        data = self.run_intake()["data"]
        self.assertEqual(data["overlaps"], [{"cards": ["A", "B"],
                                             "paths": [["scripts/foo_test.py", "scripts/foo.py"]]}])

    def test_flags_unclassified_no_files_bad_sev_done_archive(self):
        self.add("C-1", sev="urgent", body="Falta mover a done\n")
        self.add("C-2", files="x.py", classified="2026-01-01", sev="high")
        archive = self.state / "board_archive"
        archive.mkdir()
        (archive / "C-1.md").write_text("old", encoding="utf-8")
        data = self.run_intake()["data"]
        self.assertEqual(data["unclassified"], ["C-1"])
        self.assertEqual(data["no_files"], ["C-1"])
        self.assertEqual(data["bad_sev"], [{"id": "C-1", "value": "urgent"}])
        self.assertEqual([m["id"] for m in data["done_markers"]], ["C-1"])
        by_id = {c["id"]: c for c in data["cards"]}
        self.assertEqual(by_id["C-1"]["archive"], "board_archive/C-1.md")
        self.assertIsNone(by_id["C-2"]["archive"])

    def test_intake_is_read_only(self):
        self.add("C-1", files="x.py", footprint="abcdef1")
        before = snapshot(self.state)
        with mock.patch.object(state, "locked", side_effect=AssertionError("lock")), \
                mock.patch.object(cardstore.CardStore, "locked", side_effect=AssertionError("lock")):
            result = self.run_intake()
        self.assertEqual(result["status"], "success")
        self.assertEqual(snapshot(self.state), before)
        self.assertEqual((self.state / "events.jsonl").read_bytes(), b"")


@unittest.skipUnless(shutil.which("git"), "git is required")
class FootprintTest(IntakeCase):
    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C",
                               str(self.repo), *args], check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self) -> None:
        super().setUp()
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "a.txt").write_text("1", encoding="utf-8")
        (self.repo / "b.txt").write_text("1", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "first")
        self.sha = self.git("rev-parse", "HEAD")[:12]
        self.projects = [("p", self.repo)]

    def commit_change(self, name: str) -> None:
        (self.repo / name).write_text("2", encoding="utf-8")
        self.git("commit", "-q", "-am", "change")

    def test_footprint_stale_after_change(self):
        self.add("C-1", files="a.txt", footprint=self.sha)
        self.add("C-2", files="b.txt, c.txt", footprint=self.sha)
        self.commit_change("a.txt")
        data = self.run_intake(self.projects)["data"]
        self.assertEqual(data["footprint_problems"], [])
        self.assertEqual(data["stale"], [{"id": "C-1", "footprint": self.sha, "project": "p",
                                          "changed": ["a.txt"]}])

    def test_invalid_or_unknown_sha_never_reaches_git(self):
        self.add("C-1", files="a.txt", footprint="g123456")
        self.add("C-2", files="a.txt", footprint="-abcdef0")
        self.add("C-3", files="a.txt", footprint="deadbeef")
        calls: list[tuple] = []
        real = hygiene.git_lines

        def recorder(repo, *args, **kwargs):
            calls.append(args)
            return real(repo, *args, **kwargs)

        with mock.patch.object(hygiene, "git_lines", side_effect=recorder):
            problems = self.run_intake(self.projects)["data"]["footprint_problems"]
        by_id = {p["id"]: p["cause"] for p in problems}
        self.assertEqual(set(by_id), {"C-1", "C-2", "C-3"})
        self.assertEqual(by_id["C-3"], "unknown commit")
        flat = [arg for call in calls for arg in call]
        self.assertFalse([a for a in flat if "g123456" in a or "-abcdef0" in a])
        self.assertEqual(len(calls), 1)

    def test_bad_files_never_reach_git(self):
        for index, value in enumerate(("-x", ":(glob)*", "../x", "/etc/passwd")):
            self.add(f"C-{index}", files=f'"{value}"', footprint=self.sha)
        calls: list[tuple] = []
        with mock.patch.object(hygiene, "git_lines", side_effect=lambda *a, **k: calls.append(a) or []):
            problems = self.run_intake(self.projects)["data"]["footprint_problems"]
        self.assertEqual(len(problems), 4)
        self.assertEqual(calls, [])

    def test_unexpected_rev_parse_output_never_reaches_diff(self):
        self.add("C-1", files="a.txt", footprint=self.sha)
        for output in (["--output=x"], ["XYZ"], ["abc"], [self.sha], ["a" * 40, "b" * 40]):
            calls: list[tuple] = []

            def fake(repo, *args, **kwargs):
                calls.append(args)
                return output

            with self.subTest(output=output), mock.patch.object(hygiene, "git_lines", side_effect=fake):
                data = self.run_intake(self.projects)["data"]
            self.assertEqual(len(data["footprint_problems"]), 1)
            self.assertEqual(data["stale"], [])
            self.assertEqual([c[0] for c in calls], ["rev-parse"])

    def test_diff_failure_reported_without_traceback(self):
        self.add("C-1", files="a.txt", footprint=self.sha)

        def fake(repo, *args, **kwargs):
            if args[0] == "diff":
                raise hygiene.HygieneError("git diff failed")
            return ["a" * 40]

        with mock.patch.object(hygiene, "git_lines", side_effect=fake):
            result = self.run_intake(self.projects)
        self.assertEqual(result["status"], "success")
        problems = result["data"]["footprint_problems"]
        self.assertEqual(len(problems), 1)
        self.assertIn("git diff failed", problems[0]["cause"])


if __name__ == "__main__":
    unittest.main()
