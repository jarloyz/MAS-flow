"""Tests for the state-dir .gitignore installed by `masflow.py init` (CARDS-3b, AC6)."""
from __future__ import annotations

import contextlib
import io
import shutil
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


if __name__ == "__main__":
    unittest.main()
