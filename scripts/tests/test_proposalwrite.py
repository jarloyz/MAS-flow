"""CARDS-3c-2 slice 4: `masflow.py proposal` writes classify-proposal.json from stdin, never through a link."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import intakeapply  # noqa: E402
import masflow  # noqa: E402
import proposalwrite  # noqa: E402
import state  # noqa: E402
from tests.test_cli_guards import tree  # noqa: E402

SCRIPT = masflow.MASFLOW_DIR / "scripts" / "masflow.py"
TEMPLATE = masflow.TEMPLATES_DIR / masflow.CONFIG_NAME
GOOD = '{"version": 1, "note": "café"}'.encode("utf-8")


class _Stream(io.BytesIO):
    tty = False

    def isatty(self) -> bool:
        return self.tty


class ProposalWriteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state_dir = self.root / ".masflow"
        self.state_dir.mkdir()
        self.target = self.state_dir / proposalwrite.PROPOSAL_NAME
        self.outside = self.root / "outside.txt"
        self.outside.write_bytes(b"keep\n")

    def run_with(self, data: bytes) -> dict:
        return proposalwrite.run(self.state_dir, _Stream(data))

    def assert_refused(self, result: dict, status: str = "rejected") -> None:
        self.assertEqual(result["status"], status, result)
        self.assertEqual(self.outside.read_bytes(), b"keep\n")

    def test_probe_replace_and_nofollow(self):
        link = self.root / "link"
        link.symlink_to(self.outside)
        with self.assertRaises(OSError):
            os.open(link, os.O_WRONLY | os.O_NOFOLLOW)
        hard = self.root / "hard"
        os.link(self.outside, hard)
        self.assertEqual(os.lstat(hard).st_nlink, 2)

    def test_writes_proposal_bytes_exactly(self):
        result = self.run_with(GOOD)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.target.read_bytes(), GOOD)
        self.assertEqual(result["data"]["sha256"], hashlib.sha256(GOOD).hexdigest())
        self.assertEqual(result["data"]["bytes"], len(GOOD))
        second = b'{"version": 1}'
        self.assertEqual(self.run_with(second)["status"], "success")
        self.assertEqual(self.target.read_bytes(), second)
        self.assertEqual(sorted(tree(self.state_dir)), [".lock", proposalwrite.PROPOSAL_NAME])

    def test_symlink_refused_target_unchanged(self):
        self.target.symlink_to(self.outside)
        before = tree(self.state_dir)
        self.assert_refused(self.run_with(GOOD))
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(tree(self.state_dir), before)
        self.target.unlink()
        missing = self.root / "missing.txt"
        self.target.symlink_to(missing)
        self.assert_refused(self.run_with(GOOD))
        self.assertFalse(missing.exists())
        self.assertTrue(self.target.is_symlink())

    def test_hard_link_refused_both_unchanged(self):
        self.target.write_bytes(b"keep\n")
        os.link(self.target, self.root / "other")
        before = tree(self.state_dir)
        self.assert_refused(self.run_with(GOOD))
        self.assertEqual(tree(self.state_dir), before)
        self.assertEqual((self.root / "other").read_bytes(), b"keep\n")

    def test_directory_and_fifo_refused(self):
        self.target.mkdir()
        self.assert_refused(self.run_with(GOOD))
        self.assertTrue(self.target.is_dir())
        self.target.rmdir()
        if not hasattr(os, "mkfifo"):
            self.skipTest("no mkfifo")
        os.mkfifo(self.target)
        self.assert_refused(self.run_with(GOOD))
        self.assertFalse(any(name.endswith(".tmp") for name in tree(self.state_dir)))

    def test_over_cap_refused_nothing_written(self):
        padding = b" " * (intakeapply.MAX_BYTES - 1)
        result = self.run_with(b"{}" + padding)
        self.assertEqual(len(b"{}" + padding), intakeapply.MAX_BYTES + 1)
        self.assert_refused(result)
        self.assertEqual(tree(self.state_dir), {})

    def test_not_strict_utf8_refused(self):
        for data in (b'{"a": "\xff"}', b'{"a": 1, "a": 2}', b"[]", b'{"a": NaN}'):
            with self.subTest(data=data):
                self.assert_refused(self.run_with(data))
                self.assertEqual(tree(self.state_dir), {})

    def test_long_error_capped_in_summary(self):
        key = "k" * 10240
        result = self.run_with(('{"%s": 1, "%s": 2}' % (key, key)).encode())
        self.assertEqual(result["status"], "rejected")
        self.assertLessEqual(len(result["summary"]), len("proposal refused: ") + proposalwrite.ERROR_LIMIT)
        self.assertLessEqual(len(result["handoff_log"]), 240)
        self.assertGreater(len(result["data"]["problems"][0]), 10240)
        self.assertEqual(tree(self.state_dir), {})

    def test_error_text_is_ascii_escaped(self):
        result = self.run_with('{"café": 1, "café": 2}'.encode("utf-8"))
        self.assertTrue(result["summary"].isascii(), result["summary"])

    def test_cut_never_splits_an_escape(self):
        key = "a" + "é" * 10240  # the old cut-after-escape ended on a dangling "\xe" for this key
        result = self.run_with(('{"%s": 1, "%s": 2}' % (key, key)).encode("utf-8"))
        self.assertEqual(result["status"], "rejected")
        shown = result["summary"][len("proposal refused: "):]
        self.assertTrue(shown.isascii(), shown)
        self.assertIn("\\xe9", shown)
        self.assertNotIn("\\", shown.replace("\\xe9", ""), shown[-12:])

    def test_tty_stdin_refused(self):
        stream = _Stream(GOOD)
        stream.tty = True
        result = proposalwrite.run(self.state_dir, stream)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(stream.tell(), 0)
        self.assertEqual(tree(self.state_dir), {})

    def test_missing_state_dir_refused_not_created(self):
        missing = self.root / "absent"
        result = proposalwrite.run(missing, _Stream(GOOD))
        self.assertEqual(result["status"], "needs_human")
        self.assertFalse(missing.exists())

    def test_state_dir_symlink_refused(self):
        link = self.root / "linked"
        link.symlink_to(self.state_dir)
        self.assertEqual(proposalwrite.run(link, _Stream(GOOD))["status"], "needs_human")
        self.assertEqual(tree(self.state_dir), {})

    def test_swap_to_symlink_before_replace_refused(self):
        real_locked = state.locked

        @contextlib.contextmanager
        def swapping(directory):
            with real_locked(directory) as identity:
                self.target.symlink_to(self.outside)
                yield identity

        with mock.patch.object(state, "locked", swapping):
            result = self.run_with(GOOD)
        self.assert_refused(result, "needs_human")
        self.assertTrue(self.target.is_symlink())
        self.assertFalse(any(name.endswith(".tmp") for name in tree(self.state_dir)))


class ProposalCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        shutil.copy(TEMPLATE, self.root / masflow.CONFIG_NAME)
        init = subprocess.run([sys.executable, str(SCRIPT), "--workspace", str(self.root), "init", "--yes"],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

    def test_cli_proposal_reads_stdin(self):
        done = subprocess.run([sys.executable, str(SCRIPT), "--workspace", str(self.root), "proposal"],
                              input=GOOD, capture_output=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        envelope = json.loads(done.stdout)
        self.assertEqual(envelope["status"], "success")
        written = self.root / ".masflow" / proposalwrite.PROPOSAL_NAME
        self.assertEqual(written.read_bytes(), GOOD)
        self.assertTrue(done.stdout.isascii())

    def test_cli_import_failure_is_error_envelope(self):
        ws = masflow.Workspace(self.root, json.loads(TEMPLATE.read_text(encoding="utf-8")))
        out = io.StringIO()
        with mock.patch.dict(sys.modules, {"proposalwrite": None}), mock.patch("sys.stdout", out), \
                self.assertRaises(SystemExit):
            masflow.cmd_proposal(ws, SimpleNamespace())
        self.assertEqual(json.loads(out.getvalue())["status"], "error")


if __name__ == "__main__":
    unittest.main()
