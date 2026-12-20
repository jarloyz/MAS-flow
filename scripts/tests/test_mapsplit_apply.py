"""Applying a map split: archive first, create-only area files, index last, identity rollback (METHOD-MAP-SPLIT, slice 2)."""
from __future__ import annotations

import errno
import hashlib
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import areafiles  # noqa: E402
import mapsplit  # noqa: E402
import mapsplitapply  # noqa: E402
import state  # noqa: E402

DOC = "# Title\n\nintro\n\n## A\nbody a\n\n## B\nbody b\n\n## C\nbody c\n"
HANDOFF = "---\nmasflow: 1\nstory: null\nstatus: idle\n---\n"
TODAY = "2026-01-02"
ARCHIVE = f"areas_archive/product_map.original-{TODAY}.md"
COVERS = "covers: [p:src/**/*]"
AREAS = f"area: one -- first\n{COVERS}\nsections: 1\narea: two\n{COVERS}\nsections: 2-3\n"
CONFIG: dict = {}


def snapshot(root: Path) -> list[tuple[str, str, bytes]]:
    rows = []
    for path in sorted(root.rglob("*")):
        info = os.lstat(path)
        kind = "dir" if stat.S_ISDIR(info.st_mode) else "link" if stat.S_ISLNK(info.st_mode) else "file"
        rows.append((str(path.relative_to(root)), kind, path.read_bytes() if kind == "file" else b""))
    return rows


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dir = self.root / "state"
        self.project = self.root / "p"
        (self.project / "src").mkdir(parents=True)
        (self.project / "src" / "a.py").write_text("x", encoding="utf-8")
        self.dir.mkdir()
        (self.dir / ".lock").write_bytes(b"")
        (self.dir / "handoff.md").write_text(HANDOFF, encoding="utf-8")
        (self.dir / "product_map.md").write_text(DOC, encoding="utf-8")
        self.projects = {"p": self.project}
        self.plan = self.write_plan(DOC, AREAS)

    def write_plan(self, text: str, areas: str, document: str = "product_map.md") -> Path:
        out = mapsplit.outline(text.encode("utf-8"), document)
        path = self.root / f"plan-{document}.txt"
        path.write_text(f"{mapsplit.PLAN_HEADER}\ndocument: {document}\nsha256: {out.sha256}\nlevel: {out.level}\n{areas}", encoding="utf-8")
        return path

    def run_apply(self, name: str = "product_map.md", plan: Path | None = None) -> dict:
        return mapsplitapply.apply(self.dir, name, plan or self.plan, self.projects, CONFIG, today=TODAY)

    def tree(self) -> list:
        return snapshot(self.dir)


class ApplyTest(Base):
    def test_apply_writes_archive_areas_then_index(self) -> None:
        result = self.run_apply()
        self.assertEqual(result["status"], "success", result)
        self.assertEqual((self.dir / ARCHIVE).read_text(encoding="utf-8"), DOC)
        one = (self.dir / "areas/product_map/one.md").read_text(encoding="utf-8")
        two = (self.dir / "areas/product_map/two.md").read_text(encoding="utf-8")
        self.assertEqual(one, f"---\n{COVERS}\n---\n## A\nbody a\n\n")
        self.assertEqual(two, f"---\n{COVERS}\n---\n## B\nbody b\n\n## C\nbody c\n")
        index = (self.dir / "product_map.md").read_text(encoding="utf-8")
        lines = index.split("\n")
        self.assertEqual(lines[0], areafiles.MARKER)
        self.assertEqual(lines[1], areafiles.FIRST_TEXT_LINE)
        self.assertEqual([line for line in lines if line.startswith("- area:")],
                         ["- area: areas/product_map/one.md \u2014 first", "- area: areas/product_map/two.md"])
        self.assertEqual(areafiles.inspect(self.dir, self.projects)["problems"], [])
        self.assertEqual(result["data"]["archive"], ARCHIVE)

    def test_apply_order_archive_first_index_last(self) -> None:
        events: list[str] = []
        real_create, real_write = mapsplitapply._create_file, state.write_atomic

        def create(dir_fd, name, data, record):
            events.append(f"create {name}")
            return real_create(dir_fd, name, data, record)

        def write(path, text, check=None):
            events.append(f"index {path.name}")
            return real_write(path, text, check=check)

        with mock.patch.object(mapsplitapply, "_create_file", create), mock.patch.object(state, "write_atomic", write):
            self.assertEqual(self.run_apply()["status"], "success")
        self.assertEqual(events, [f"create product_map.original-{TODAY}.md", "create one.md", "create two.md", "index product_map.md"])

    def test_refuses_and_changes_nothing(self) -> None:
        def existing_archive():
            (self.dir / "areas_archive").mkdir()
            (self.dir / ARCHIVE).write_text("old", encoding="utf-8")

        def existing_area():
            (self.dir / "areas/product_map").mkdir(parents=True)
            (self.dir / "areas/product_map/one.md").write_text("old", encoding="utf-8")

        def sha_mismatch():
            (self.dir / "product_map.md").write_text(DOC + "\n## D\nmore\n", encoding="utf-8")

        def already_index():
            (self.dir / "product_map.md").write_text(f"{areafiles.MARKER}\n{areafiles.FIRST_TEXT_LINE}\n", encoding="utf-8")

        for label, prepare in (("archive", existing_archive), ("area", existing_area), ("sha", sha_mismatch), ("index", already_index)):
            with self.subTest(label):
                prepare()
                before = self.tree()
                self.assertEqual(self.run_apply()["status"], "rejected")
                self.assertEqual(self.tree(), before)
                # restore a clean tree for the next case
                for path in sorted(self.dir.rglob("*"), reverse=True):
                    if path.name != ".lock" and path.name != "handoff.md":
                        path.rmdir() if path.is_dir() else path.unlink()
                (self.dir / "product_map.md").write_text(DOC, encoding="utf-8")
        with self.subTest("held lock"):
            before = self.tree()
            with state.locked(self.dir):
                result = self.run_apply()
            self.assertEqual(result["status"], "rejected")
            self.assertIn("lock is held", result["summary"])
            self.assertEqual(self.tree(), before)
        with self.subTest("no lock file created"):
            (self.dir / ".lock").unlink()
            (self.dir / "handoff.md").write_text("---\nstory: X\nstatus: idle\n---\n", encoding="utf-8")
            self.assertEqual(self.run_apply()["status"], "rejected")
            self.assertFalse((self.dir / ".lock").exists())

    def test_refuses_while_a_story_is_in_progress(self) -> None:
        for label, content in (("story set", "---\nstory: HU-1\nstatus: idle\n---\n"),
                               ("status", "---\nstory: null\nstatus: in_progress\n---\n"),
                               ("no handoff", None)):
            with self.subTest(label):
                handoff = self.dir / "handoff.md"
                if content is None:
                    handoff.unlink()
                else:
                    handoff.write_text(content, encoding="utf-8")
                before = self.tree()
                result = self.run_apply()
                self.assertEqual(result["status"], "rejected")
                self.assertEqual(self.tree(), before)
                self.assertFalse(any(row[0].startswith("area") for row in self.tree()))

    def test_refuses_linked_areas_directories(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        for label, link in (("areas", self.dir / "areas"), ("archive", self.dir / "areas_archive")):
            with self.subTest(label):
                link.symlink_to(outside)
                before = self.tree()
                self.assertEqual(self.run_apply()["status"], "rejected")
                self.assertEqual(self.tree(), before)
                self.assertEqual(list(outside.iterdir()), [])
                link.unlink()
        with self.subTest("stem directory"):
            (self.dir / "areas").mkdir()
            (self.dir / "areas/product_map").symlink_to(outside)
            self.assertEqual(self.run_apply()["status"], "rejected")
            self.assertEqual(list(outside.iterdir()), [])

    def test_core_architecture_apply_refused(self) -> None:
        (self.dir / "core_architecture.md").write_text(DOC, encoding="utf-8")
        plan = self.write_plan(DOC, AREAS, "core_architecture.md")
        before = self.tree()
        result = self.run_apply("core_architecture.md", plan)
        self.assertEqual(result["status"], "rejected")
        self.assertIn(mapsplitapply.MANUAL_STEPS, result["summary"])
        self.assertEqual(self.tree(), before)

    def test_create_only_refuses_dangling_symlink(self) -> None:
        target = self.root / "nowhere"
        link = self.root / "link"
        link.symlink_to(target)
        with self.assertRaises(FileExistsError):
            os.open(link, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        self.assertFalse(target.exists())
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, descriptor)
        with self.assertRaises(FileExistsError):
            mapsplitapply._create_file(descriptor, "link", b"x", lambda identity: None)
        self.assertFalse(target.exists())


class RollbackTest(Base):
    def fail_nth_create(self, number: int):
        real = mapsplitapply._create_file
        calls = {"n": 0}

        def create(dir_fd, name, data, record):
            calls["n"] += 1
            if calls["n"] == number:
                raise OSError(errno.ENOSPC, "no space")
            return real(dir_fd, name, data, record)

        return mock.patch.object(mapsplitapply, "_create_file", create)

    def test_rollback_restores_tree(self) -> None:
        real_write, real_inspect = state.write_atomic, areafiles.inspect
        calls = {"w": 0}

        def write_fails(path, text, check=None):
            calls["w"] += 1
            if calls["w"] == 1:
                raise OSError(errno.EIO, "boom")
            return real_write(path, text, check=check)

        def inspect_fails(state_dir, projects):
            found = real_inspect(state_dir, projects)
            if (Path(state_dir) / "product_map.md").read_text(encoding="utf-8").startswith(areafiles.MARKER):
                return {**found, "problems": ["injected"]}
            return found

        cases = (("after archive", self.fail_nth_create(2)), ("after first area", self.fail_nth_create(3)),
                 ("index replace", mock.patch.object(state, "write_atomic", write_fails)),
                 ("inspect problem", mock.patch.object(areafiles, "inspect", inspect_fails)))
        for label, patch in cases:
            with self.subTest(label):
                calls["w"] = 0
                before = self.tree()
                with patch:
                    result = self.run_apply()
                self.assertEqual(result["status"], "rejected", result)
                self.assertEqual(self.tree(), before)

    def test_rollback_keeps_archive_when_restore_fails(self) -> None:
        real_write = state.write_atomic
        calls = {"w": 0}

        def write(path, text, check=None):
            calls["w"] += 1
            if calls["w"] == 2:
                raise OSError(errno.EIO, "restore failed")
            return real_write(path, text, check=check)

        real_inspect = areafiles.inspect

        def inspect_fails(state_dir, projects):
            if (Path(state_dir) / "product_map.md").read_text(encoding="utf-8").startswith(areafiles.MARKER):
                return {"problems": ["injected"], "warnings": []}
            return real_inspect(state_dir, projects)

        with mock.patch.object(state, "write_atomic", write), mock.patch.object(areafiles, "inspect", inspect_fails):
            result = self.run_apply()
        self.assertEqual(result["status"], "needs_human", result)
        self.assertTrue((self.dir / ARCHIVE).is_file())
        self.assertEqual((self.dir / ARCHIVE).read_text(encoding="utf-8"), DOC)
        self.assertTrue(any("restore failed" in problem for problem in result["data"]["problems"]))

    def test_rollback_skips_a_swapped_file(self) -> None:
        real_inspect = areafiles.inspect
        swapped = self.dir / "areas/product_map/one.md"

        def inspect_swaps(state_dir, projects):
            if (Path(state_dir) / "product_map.md").read_text(encoding="utf-8").startswith(areafiles.MARKER):
                swapped.unlink()
                swapped.write_text("someone else", encoding="utf-8")
                return {"problems": ["injected"], "warnings": []}
            return real_inspect(state_dir, projects)

        with mock.patch.object(areafiles, "inspect", inspect_swaps):
            result = self.run_apply()
        self.assertEqual(result["status"], "needs_human", result)
        self.assertEqual(swapped.read_text(encoding="utf-8"), "someone else")
        self.assertTrue(any("one.md" in problem for problem in result["data"]["problems"]))
        self.assertEqual((self.dir / "product_map.md").read_text(encoding="utf-8"), DOC)

    def test_rejects_and_restores_when_document_changes_before_index_write(self) -> None:
        real_write = state.write_atomic
        document = self.dir / "product_map.md"

        def write(path, text, check=None):
            other = self.dir / "other-writer.tmp"
            other.write_text(DOC, encoding="utf-8")
            os.replace(other, document)
            return real_write(path, text, check=check)

        before = self.tree()
        with mock.patch.object(state, "write_atomic", write):
            result = self.run_apply()
        self.assertEqual(result["status"], "rejected", result)
        self.assertIn("changed while the split was running", result["summary"])
        self.assertEqual(self.tree(), before)

    def test_rollback_needs_human_when_document_is_neither_original_nor_index(self) -> None:
        real_inspect = areafiles.inspect
        document = self.dir / "product_map.md"

        def inspect_rewrites(state_dir, projects):
            if document.read_text(encoding="utf-8").startswith(areafiles.MARKER):
                document.write_text("someone else's text\n", encoding="utf-8")
                return {"problems": ["injected"], "warnings": []}
            return real_inspect(state_dir, projects)

        with mock.patch.object(areafiles, "inspect", inspect_rewrites):
            result = self.run_apply()
        self.assertEqual(result["status"], "needs_human", result)
        self.assertTrue(any("neither the original nor the index" in problem for problem in result["data"]["problems"]))
        self.assertEqual(document.read_text(encoding="utf-8"), "someone else's text\n")
        self.assertEqual((self.dir / ARCHIVE).read_text(encoding="utf-8"), DOC)
        self.assertTrue((self.dir / "areas/product_map/one.md").is_file())
        self.assertTrue((self.dir / "areas/product_map/two.md").is_file())

    def test_interrupt_rolls_back_and_reraises(self) -> None:
        real = mapsplitapply._create_file
        calls = {"n": 0}

        def create(dir_fd, name, data, record):
            calls["n"] += 1
            if calls["n"] == 3:
                raise KeyboardInterrupt
            return real(dir_fd, name, data, record)

        before = self.tree()
        with mock.patch.object(mapsplitapply, "_create_file", create):
            with self.assertRaises(KeyboardInterrupt):
                self.run_apply()
        self.assertEqual(self.tree(), before)


if __name__ == "__main__":
    unittest.main()
