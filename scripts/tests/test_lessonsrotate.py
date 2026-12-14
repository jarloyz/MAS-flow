import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lessonsrotate  # noqa: E402
import state  # noqa: E402

POINTER = lessonsrotate.POINTER

LESSONS = f"""# Lessons

Intro text.

## Active Rules

- rule one
- rule two

## Escapes

_Format: date · story · what escaped._

- escape A
  continuation of A
- escape B

## Retired

- retired one

## Log

_Format: date · story._

- log 1
- log 2
- log 3
"""


def tree(directory: Path) -> dict:
    return {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file() and not p.is_symlink()}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.lessons = self.dir / "lessons.md"
        self.archive = self.dir / lessonsrotate.ARCHIVE_NAME
        self.lessons.write_text(LESSONS, encoding="utf-8")


class ProbeTest(Base):
    def test_probe_fifo_lessons_does_not_block(self) -> None:
        self.lessons.unlink()
        os.mkfifo(self.lessons)
        result: list = []
        thread = threading.Thread(target=lambda: result.append(lessonsrotate.rotate(self.dir, apply=True)), daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result[0]["status"], "rejected")


class RotateTest(Base):
    def test_dry_run_reports_and_writes_nothing(self) -> None:
        before = tree(self.dir)
        result = lessonsrotate.rotate(self.dir)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data"]["moved"], {"Escapes": 2, "Log": 3})
        self.assertEqual(result["data"]["archive"], str(self.archive))
        self.assertFalse(result["data"]["applied"])
        self.assertEqual(tree(self.dir), before)

    def test_apply_archives_before_rewriting(self) -> None:
        order: list[str] = []
        original = state.write_atomic

        def recorder(path, text, check=None):
            order.append(path.name)
            return original(path, text, check=check)

        with mock.patch.object(state, "write_atomic", recorder):
            result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["data"]["applied"])
        self.assertEqual(order, [lessonsrotate.ARCHIVE_NAME, "lessons.md"])
        archive = self.archive.read_text(encoding="utf-8")
        for line in ("- escape A", "  continuation of A", "- escape B", "- log 1", "- log 2", "- log 3"):
            self.assertIn(line, archive)

    def test_apply_keeps_kept_sections_byte_identical(self) -> None:
        for entry in ("- escape A", "- log 3"):
            self.assertIn(entry, LESSONS)
        lessonsrotate.rotate(self.dir, apply=True)
        new = self.lessons.read_text(encoding="utf-8")
        for kept in ("# Lessons\n\nIntro text.\n\n", "## Active Rules\n\n- rule one\n- rule two\n\n",
                     "## Retired\n\n- retired one\n\n"):
            self.assertIn(kept, new)
        self.assertIn(f"## Escapes\n_Format: date · story · what escaped._\n{POINTER}\n\n", new)
        self.assertIn("## Log", new)
        self.assertIn("_Format: date · story._\n" + POINTER, new)
        self.assertEqual(new.count(POINTER), 2)
        for entry in ("escape A", "escape B", "log 1", "log 3", "continuation"):
            self.assertNotIn(entry, new)

    def test_rerun_is_a_noop_and_appends_only_new_entries(self) -> None:
        lessonsrotate.rotate(self.dir, apply=True)
        snapshot = tree(self.dir)
        result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["data"]["applied"])
        self.assertEqual(tree(self.dir), snapshot)

        with self.lessons.open("a", encoding="utf-8") as handle:
            handle.write("- log 4\n")
        before = self.archive.read_text(encoding="utf-8")
        lessonsrotate.rotate(self.dir, apply=True)
        grown = self.archive.read_text(encoding="utf-8")
        self.assertTrue(grown.startswith(before))
        self.assertIn("(rotated", grown[len(before):])
        self.assertIn("- log 4", grown[len(before):])
        self.assertEqual(grown.count("- log 4"), 1)

        # crash between the two writes: archive written, lessons.md untouched
        self.lessons.write_text(LESSONS, encoding="utf-8")
        self.archive.unlink()
        original = state.write_atomic

        def crash(path, text, check=None):
            if path.name == "lessons.md":
                raise SystemExit("simulated crash")
            return original(path, text, check=check)

        with mock.patch.object(state, "write_atomic", crash), self.assertRaises(SystemExit):
            lessonsrotate.rotate(self.dir, apply=True)
        archived = self.archive.read_text(encoding="utf-8")
        self.lessons.write_text(LESSONS, encoding="utf-8")
        result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["data"]["appended"], {})
        self.assertEqual(self.archive.read_text(encoding="utf-8"), archived)
        self.assertNotIn("escape A", self.lessons.read_text(encoding="utf-8"))

    def test_dedup_by_block_and_count(self) -> None:
        text = ("## Escapes\n\n- one\n  same tail\n- two\n  same tail\n\n"
                "## Log\n\n- dup\n- dup\n")
        self.lessons.write_text(text, encoding="utf-8")
        result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["data"]["moved"], {"Escapes": 2, "Log": 2})
        archive = self.archive.read_text(encoding="utf-8")
        self.assertEqual(archive.count("  same tail"), 2)
        self.assertEqual(archive.count("- dup"), 2)
        self.assertEqual(lessonsrotate.rotate(self.dir, apply=True)["data"]["moved"], {})

    def test_fenced_heading_inside_active_rules_stays(self) -> None:
        text = ("## Active Rules\n\n```\n## Log\n- not an entry\n```\n- rule\n\n"
                "## Log\n\n- real entry\n")
        self.lessons.write_text(text, encoding="utf-8")
        result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["data"]["moved"], {"Log": 1})
        new = self.lessons.read_text(encoding="utf-8")
        self.assertTrue(new.startswith("## Active Rules\n\n```\n## Log\n- not an entry\n```\n- rule\n\n## Log\n"))
        archive = self.archive.read_text(encoding="utf-8")
        self.assertIn("- real entry", archive)
        self.assertNotIn("not an entry", archive)

    def test_repeat_of_entry_from_earlier_run_is_archived_again(self) -> None:
        lessonsrotate.rotate(self.dir, apply=True)
        with self.lessons.open("a", encoding="utf-8") as handle:
            handle.write("- log 4\n")
        lessonsrotate.rotate(self.dir, apply=True)
        with self.lessons.open("a", encoding="utf-8") as handle:
            handle.write("- log 1\n")
        result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["data"]["appended"], {"Log": ["- log 1"]})
        self.assertEqual(self.archive.read_text(encoding="utf-8").count("- log 1"), 2)

    def test_pointer_without_format_line(self) -> None:
        self.lessons.write_text("## Escapes\n\n- only\n\n## Retired\n\n- keep\n", encoding="utf-8")
        lessonsrotate.rotate(self.dir, apply=True)
        new = self.lessons.read_text(encoding="utf-8")
        self.assertEqual(new, f"## Escapes\n{POINTER}\n\n## Retired\n\n- keep\n")
        self.assertIn("- only", self.archive.read_text(encoding="utf-8"))


class RefusalTest(Base):
    def assert_refused(self, expected: dict) -> None:
        result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "rejected", result)
        self.assertTrue(result["data"]["reason"])
        for path, content in expected.items():
            self.assertEqual(path.read_bytes(), content)

    def test_unclosed_fence_is_refused(self) -> None:
        text = LESSONS.replace("- escape B\n", "- escape B\n\n```\nopen fence\n")
        self.lessons.write_text(text, encoding="utf-8")
        before = tree(self.dir)
        result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "rejected", result)
        self.assertIn("lessons.md", result["data"]["reason"])
        self.assertIn("unclosed code fence", result["data"]["reason"])
        self.assertEqual(tree(self.dir), before)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["lessons.md"])

        self.lessons.write_text(LESSONS, encoding="utf-8")
        self.archive.write_text("# Lessons Archive\n\n## Log (rotated 2026-01-01)\n\n```\nopen\n", encoding="utf-8")
        before = tree(self.dir)
        result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "rejected", result)
        self.assertIn("lessons_archive.md", result["data"]["reason"])
        self.assertIn("unclosed code fence", result["data"]["reason"])
        self.assertEqual(tree(self.dir), before)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["lessons.md", "lessons_archive.md"])

    def test_refuses_unsafe_paths(self) -> None:
        original = self.lessons.read_bytes()
        target = self.dir / "target.md"
        target.write_text("target", encoding="utf-8")

        self.archive.symlink_to(target)
        self.assert_refused({self.lessons: original, target: b"target"})
        self.archive.unlink()

        self.archive.mkdir()
        self.assert_refused({self.lessons: original})
        self.archive.rmdir()

        self.archive.write_text("# a\n", encoding="utf-8")
        self.archive.chmod(0o444)
        if os.geteuid() != 0:
            self.assert_refused({self.lessons: original, self.archive: b"# a\n"})
        self.archive.chmod(0o644)

        big = b"# " + b"a" * (len(original) + 10) + b"\n"
        self.archive.write_bytes(big)
        with mock.patch.object(lessonsrotate, "MAX_BYTES", len(original) + 1):
            result = lessonsrotate.rotate(self.dir, apply=True)
            self.assertEqual(result["status"], "rejected")
            self.assertIn("lessons_archive.md", result["data"]["reason"])
        self.assertEqual(self.lessons.read_bytes(), original)
        self.assertEqual(self.archive.read_bytes(), big)
        self.archive.write_bytes(b"# a\n")

        os.link(self.archive, self.dir / "archive_twin.md")
        self.assert_refused({self.lessons: original, self.archive: b"# a\n"})
        (self.dir / "archive_twin.md").unlink()

        self.archive.write_bytes(b"\xff\xfe")
        self.assert_refused({self.lessons: original, self.archive: b"\xff\xfe"})
        self.archive.unlink()

        self.lessons.write_bytes(b"\xff\xfe")
        self.assert_refused({self.lessons: b"\xff\xfe"})
        self.lessons.unlink()
        self.assert_refused({})

        self.lessons.symlink_to(target)
        self.assert_refused({target: b"target"})
        self.lessons.unlink()

        os.mkfifo(self.lessons)
        self.assert_refused({})
        self.lessons.unlink()

        self.lessons.write_bytes(original)
        os.link(self.lessons, self.dir / "other.md")
        self.assert_refused({self.lessons: original})

    def test_refuses_missing_state_dir_and_bad_lock(self) -> None:
        self.assertEqual(lessonsrotate.rotate(self.dir / "absent")["status"], "rejected")
        (self.dir / ".lock").mkdir()
        self.assertEqual(lessonsrotate.rotate(self.dir, apply=True)["status"], "rejected")

    def test_refusal_creates_nothing(self) -> None:
        self.archive.mkdir()
        lessonsrotate.rotate(self.dir, apply=True)
        self.archive.rmdir()
        self.lessons.write_text("## Escapes\n\n## Log\n", encoding="utf-8")
        result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["data"]["applied"])
        names = sorted(p.name for p in self.dir.iterdir())
        self.assertEqual(names, ["lessons.md"])


class FailureTest(Base):
    def _failing(self, restore_fails: bool):
        original = state.write_atomic
        calls: list[str] = []

        def writer(path, text, check=None):
            calls.append(path.name)
            if path.name == "lessons.md" or (restore_fails and calls.count(path.name) > 1):
                raise OSError("disk full")
            return original(path, text, check=check)

        return writer

    def test_rollback_when_the_lessons_write_fails(self) -> None:
        before = self.lessons.read_bytes()
        with mock.patch.object(state, "write_atomic", self._failing(False)):
            result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.lessons.read_bytes(), before)
        self.assertFalse(self.archive.exists())

        self.archive.write_text("# old\n", encoding="utf-8")
        with mock.patch.object(state, "write_atomic", self._failing(False)):
            result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.archive.read_bytes(), b"# old\n")

        with mock.patch.object(state, "write_atomic", self._failing(True)):
            result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "rejected")
        self.assertIn(str(self.archive), result["data"]["reason"])
        self.assertIn(str(self.lessons), result["data"]["reason"])
        self.assertIn("unchanged", result["data"]["reason"])
        self.assertEqual(self.lessons.read_bytes(), before)

    def test_changed_file_is_refused(self) -> None:
        original = state.write_atomic

        def edit_lessons(path, text, check=None):
            if path.name == "lessons.md":
                path.write_text(LESSONS + "- sneaked\n", encoding="utf-8")
            return original(path, text, check=check)

        with mock.patch.object(state, "write_atomic", edit_lessons):
            result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.lessons.read_text(encoding="utf-8"), LESSONS + "- sneaked\n")
        self.assertFalse(self.archive.exists())

        self.lessons.write_text(LESSONS, encoding="utf-8")
        self.archive.write_text("# old\n", encoding="utf-8")

        def swap_archive(path, text, check=None):
            if path.name == lessonsrotate.ARCHIVE_NAME:
                path.unlink()
                path.write_text("# old\n", encoding="utf-8")
            return original(path, text, check=check)

        with mock.patch.object(state, "write_atomic", swap_archive):
            result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.archive.read_text(encoding="utf-8"), "# old\n")
        self.assertEqual(self.lessons.read_text(encoding="utf-8"), LESSONS)

    def test_identity_failure_after_archive_write_rolls_back(self) -> None:
        self.archive.write_text("# old\n", encoding="utf-8")
        before = self.lessons.read_bytes()
        original_write = state.write_atomic
        original_lstat = os.lstat
        written: list[bool] = []

        def write(path, text, check=None):
            result = original_write(path, text, check=check)
            if path.name == lessonsrotate.ARCHIVE_NAME and not written:
                written.append(True)
            return result

        def lstat(path, *args, **kwargs):
            if written and Path(path).name == lessonsrotate.ARCHIVE_NAME:
                written.clear()
                raise OSError("stat failed")
            return original_lstat(path, *args, **kwargs)

        with mock.patch.object(state, "write_atomic", write), mock.patch.object(os, "lstat", lstat):
            result = lessonsrotate.rotate(self.dir, apply=True)
        self.assertEqual(result["status"], "rejected", result)
        self.assertEqual(self.archive.read_bytes(), b"# old\n")
        self.assertEqual(self.lessons.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
