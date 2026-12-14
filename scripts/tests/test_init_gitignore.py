"""Tests for the state-dir .gitignore installed by `masflow.py init` (CARDS-3b, AC6)."""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402

SCRIPT = Path(masflow.__file__).resolve()


def run_init(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--workspace", str(root), "init", "--yes"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True,
    )


def helper(state_dir: Path) -> tuple[str, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = masflow.install_state_gitignore(state_dir)
    return result, out.getvalue()


class StateGitignoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    @unittest.skipUnless(shutil.which("git"), "git not available")
    def test_init_installs_ignore_rule_and_git_ignores_index(self):
        run_init(self.root)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        state = self.root / ".masflow"
        (state / "index.sqlite").write_text("x")
        (state / "index.sqlite-journal").write_text("x")
        tmpdir = state / "index.sqlite.tmp-ab12"
        tmpdir.mkdir()
        (tmpdir / "index.sqlite").write_text("x")
        for rel in (".masflow/index.sqlite", ".masflow/index.sqlite-journal",
                    ".masflow/index.sqlite.tmp-ab12/", ".masflow/index.sqlite.tmp-ab12/index.sqlite"):
            code = subprocess.run(["git", "check-ignore", "-q", rel], cwd=self.root).returncode
            self.assertEqual(code, 0, rel)
        listed = subprocess.run(["git", "add", "--dry-run", "-A"], cwd=self.root,
                                capture_output=True, text=True, check=True).stdout
        self.assertNotIn("index.sqlite", listed)
        self.assertIn(".masflow/board.md", listed)

    def test_existing_gitignore_untouched(self):
        state = self.root / ".masflow"
        state.mkdir()
        target = state / ".gitignore"
        target.write_bytes(b"other\n")
        result, out = helper(state)
        self.assertEqual(result, "missing_rule")
        self.assertIn("add it by hand", out)
        self.assertEqual(target.read_bytes(), b"other\n")
        target.write_bytes(b"other\nindex.sqlite*\n")
        result, _ = helper(state)
        self.assertEqual(result, "present")
        self.assertEqual(target.read_bytes(), b"other\nindex.sqlite*\n")

    def test_symlinked_gitignore_not_followed(self):
        state = self.root / ".masflow"
        state.mkdir()
        outside = self.root / "outside.txt"
        outside.write_text("keep\n")
        (state / ".gitignore").symlink_to(outside)
        result, _ = helper(state)
        self.assertEqual(result, "missing_rule")
        self.assertEqual(outside.read_text(), "keep\n")

    def test_rerun_init_adds_rule_to_existing_workspace(self):
        run_init(self.root)
        state = self.root / ".masflow"
        others = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file() and p.name != ".gitignore"}
        (state / ".gitignore").unlink()
        run_init(self.root)
        self.assertIn("index.sqlite*", (state / ".gitignore").read_text())
        for name, data in others.items():
            self.assertEqual((state / name).read_bytes(), data, name)

    def sync(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--workspace", str(self.root), "sync"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=60,
        )

    def test_sync_installs_gitignore_in_existing_workspace(self):
        run_init(self.root)
        state = self.root / ".masflow"
        self.assertTrue((state / ".gitignore").exists())
        others = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file() and p.name != ".gitignore"}
        (state / ".gitignore").unlink()
        self.sync()
        template = (SCRIPT.parent.parent / "templates" / "state.gitignore").read_bytes()
        self.assertEqual((state / ".gitignore").read_bytes(), template)
        for name, data in others.items():
            self.assertEqual((state / name).read_bytes(), data, name)

    def test_sync_keeps_existing_gitignore_bytes(self):
        run_init(self.root)
        target = self.root / ".masflow" / ".gitignore"
        target.write_bytes(b"other\n")
        result = self.sync()
        self.assertEqual(target.read_bytes(), b"other\n")
        self.assertIn("add it by hand", result.stdout)
        target.write_bytes(b"other\nindex.sqlite*\n")
        result = self.sync()
        self.assertEqual(target.read_bytes(), b"other\nindex.sqlite*\n")
        self.assertNotIn(".gitignore", result.stdout)

    def test_sync_reports_non_regular_gitignore(self):
        run_init(self.root)
        target = self.root / ".masflow" / ".gitignore"
        outside = self.root / "outside.txt"
        outside.write_bytes(b"keep\n")

        target.unlink()
        target.symlink_to(outside)
        self.assertIn("not a regular file", self.sync().stdout)
        self.assertTrue(target.is_symlink())
        self.assertEqual(outside.read_bytes(), b"keep\n")

        target.unlink()
        missing = self.root / "absent.txt"
        target.symlink_to(missing)
        self.assertIn("not a regular file", self.sync().stdout)
        self.assertTrue(target.is_symlink())
        self.assertFalse(missing.exists())

        target.unlink()
        target.mkdir()
        self.assertIn("not a regular file", self.sync().stdout)
        self.assertTrue(target.is_dir())
        self.assertEqual(list(target.iterdir()), [])
        target.rmdir()

        if hasattr(os, "mkfifo"):
            os.mkfifo(target)
            self.assertIn("not a regular file", self.sync().stdout)
            self.assertTrue(stat.S_ISFIFO(os.lstat(target).st_mode))

    def test_sync_without_state_dir_creates_nothing(self):
        run_init(self.root)
        state = self.root / ".masflow"
        shutil.rmtree(state)
        result = self.sync()
        self.assertFalse(state.exists())
        self.assertIn("not installed", result.stdout)


if __name__ == "__main__":
    unittest.main()
