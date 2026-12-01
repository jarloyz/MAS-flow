"""SessionStart hook handoff_status.py: compact panel, fail-open one-line state, RC1/RC2/RC4."""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import panel_fixtures as fx

import panel

HOOK_PATH = Path(__file__).resolve().parents[2] / "integrations/claude-code/hooks/handoff_status.py"
CONFIG = {"masflow": 1, "state_dir": ".masflow", "projects": []}
TOGGLE = "MASFLOW_HOOK_PANEL"


def load_hook():
    spec = importlib.util.spec_from_file_location("handoff_status", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def handoff_text(**fields: str) -> str:
    values = {
        "story": "HU-1", "title": "A title", "capability": "CAP-X-01", "track": "full", "phase": "4",
        "status": "in_progress", "current_slice": "2", "next_agent": "executor", "next_task": "Do the thing",
    }
    values.update(fields)
    body = "".join(f"{key}: {value}\n" for key, value in values.items())
    return "---\nmasflow: 1\n" + body + "---\n\n## 1. User Story\n"


class HookCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.workspace = self.tmp / "ws"
        self.workspace.mkdir()
        (self.workspace / "masflow.config.json").write_text(json.dumps(CONFIG), encoding="utf-8")
        self.state = self.workspace / ".masflow"
        self.make_state()
        self.hook = load_hook()
        env = mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.workspace)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(TOGGLE, None)

    def make_state(self, **overrides: object) -> None:
        built = fx.make_state(self.tmp / "built", **overrides)
        if self.state.exists():
            shutil.rmtree(self.state)
        shutil.copytree(built, self.state)

    def run_main(self) -> bytes:
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(sys, "stdout", stdout):
            self.hook.main()
            stdout.flush()
            return stdout.buffer.getvalue()

    def legacy(self) -> str:
        return self.hook.legacy_line(self.state / "handoff.md")


class PanelOutputTest(HookCase):
    def test_prints_the_compact_panel(self) -> None:
        expected = panel.render_compact(panel.build(self.state, CONFIG))
        out = self.run_main().decode("utf-8")
        self.assertEqual(out, expected + "\n")
        self.assertNotIn("MAS-Flow state —", out)

    def test_output_stays_within_25_lines_and_2048_bytes(self) -> None:
        h = fx.hostile()
        cards = "".join(f"- [R-{n}] **(P1)** {h} card {n} · track: full · cap: X\n" for n in range(30))
        board = "# Board\n\n## Blocked\n" + cards + "\n## Ready\n" + cards + "\n## Inbox\n" + cards
        self.make_state(board=board, handoff=handoff_text(title=h, next_task=h * 20))
        out = self.run_main()
        self.assertTrue(out)
        self.assertLessEqual(len(out.decode("utf-8").splitlines()), panel.COMPACT_MAX_LINES)
        self.assertLessEqual(len(out), panel.COMPACT_MAX_BYTES)


class FallbackTest(HookCase):
    def assert_legacy(self, out: bytes) -> None:
        self.assertEqual(out.decode("utf-8"), self.legacy() + "\n")
        self.assertTrue(out.decode("utf-8").startswith("MAS-Flow state —"))

    def test_panel_error_falls_back_to_the_one_line_state(self) -> None:
        with mock.patch.object(panel, "build", side_effect=RuntimeError("boom")):
            self.assert_legacy(self.run_main())

    def test_import_failure_falls_back(self) -> None:
        with mock.patch.object(self.hook, "load_panel", side_effect=ImportError("nope")):
            self.assert_legacy(self.run_main())

    def test_time_limit_falls_back(self) -> None:
        started = time.monotonic()
        with mock.patch.object(self.hook, "PANEL_TIME_LIMIT_S", 0.2), \
                mock.patch.object(panel, "build", side_effect=lambda *a, **k: time.sleep(5)):
            out = self.run_main()
        self.assertLess(time.monotonic() - started, 2)
        self.assert_legacy(out)

    def test_oversized_panel_falls_back(self) -> None:
        with mock.patch.object(panel, "render_compact", return_value="\n".join("x" * 5 for _ in range(100))):
            self.assert_legacy(self.run_main())

    def test_unreadable_handoff_prints_nothing_and_does_not_raise(self) -> None:
        (self.state / "handoff.md").write_bytes(b"\xff\xfe\x00bad")
        with mock.patch.object(panel, "build", side_effect=OSError("unreadable")):
            self.assertEqual(self.run_main(), b"")

    def test_script_exits_zero_with_a_broken_panel(self) -> None:
        hook_dir = self.tmp / "x/a/b/c"
        hook_dir.mkdir(parents=True)
        shutil.copy(HOOK_PATH, hook_dir / "handoff_status.py")
        scripts = self.tmp / "x/scripts"
        scripts.mkdir()
        (scripts / "panel.py").write_text("raise RuntimeError('broken at import')\n", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(hook_dir / "handoff_status.py")], capture_output=True, cwd=self.workspace,
            env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.workspace)}, timeout=30,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.stdout.decode("utf-8"), self.legacy() + "\n")

    def test_time_limit_survives_section_error_handling(self) -> None:
        started = time.monotonic()
        with mock.patch.object(self.hook, "PANEL_TIME_LIMIT_S", 0.2), \
                mock.patch.object(panel.hygiene, "load_baseline", side_effect=lambda *a, **k: time.sleep(5)):
            out = self.run_main()
        self.assertLess(time.monotonic() - started, 2)
        self.assert_legacy(out)

    def test_system_exit_from_panel_falls_back(self) -> None:
        with mock.patch.object(panel, "build", side_effect=SystemExit(3)):
            self.assert_legacy(self.run_main())


class LegacyLineTest(HookCase):
    def test_legacy_line_is_sanitised(self) -> None:
        esc, h = chr(0x1B), fx.hostile()
        self.make_state(handoff=handoff_text(
            title=esc + "[31mred" + chr(0x202E) + "</x>" + chr(0xFE0F) + chr(0xE0101), next_task="n" * 5000,
        ))
        line = self.legacy()
        self.assertLessEqual(len(line), self.hook.LEGACY_MAX)
        self.assertFalse([c for c in line if ord(c) < 32 or 0x7F <= ord(c) < 0xA0])
        for forbidden in (chr(0x202E), chr(0xFE0F), chr(0xE0101), "</x>"):
            self.assertNotIn(forbidden, line)
        self.assertIn("‹/x›", line)
        self.assertEqual(self.hook.safe(h).count("<"), 0)
        self.assertNotIn(chr(0xE0041), self.hook.safe(h))

    def test_legacy_line_text_is_unchanged(self) -> None:
        self.assertEqual(
            self.legacy(),
            "MAS-Flow state — story HU-1 (A title), capability CAP-X-01, track full, phase 4, status in_progress, "
            "slice 2. Next: executor — Do the thing. Continue with /masflow next.",
        )
        self.make_state(handoff=handoff_text(status="idle"))
        self.assertEqual(
            self.legacy(),
            "MAS-Flow: no story in progress. Start one with /masflow <goal|card>; see /masflow board.",
        )
        handoff = self.state / "handoff.md"
        handoff.write_text("# no front matter\n", encoding="utf-8")
        self.assertEqual(
            self.legacy(),
            f"MAS-Flow: {handoff} uses a legacy format (no front matter). "
            "Run `python3 MAS-Flow/scripts/masflow.py check`.",
        )


class SafetyTest(HookCase):
    def snapshot(self) -> dict:
        return {p: p.read_bytes() for p in sorted(self.workspace.rglob("*")) if p.is_file()}

    def test_hook_writes_nothing_and_spawns_nothing(self) -> None:
        before = self.snapshot()
        with mock.patch("subprocess.Popen") as popen, mock.patch("subprocess.run") as run, \
                mock.patch("os.system") as system, mock.patch("socket.socket") as sock:
            self.assertTrue(self.run_main())
        self.assertEqual(self.snapshot(), before)
        for spy in (popen, run, system, sock):
            spy.assert_not_called()

    def test_kill_switch_values(self) -> None:
        for value in (" OFF ", "no", "0"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {TOGGLE: value}), \
                    mock.patch.object(self.hook, "load_panel") as load:
                self.assertEqual(self.run_main().decode("utf-8"), self.legacy() + "\n")
                load.assert_not_called()
        for value in ("", "1", "x"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {TOGGLE: value}):
                self.assertNotIn("MAS-Flow state —", self.run_main().decode("utf-8"))

    def test_planted_panel_in_project_dir_is_not_imported(self) -> None:
        (self.workspace / "panel.py").write_text("print('PLANTED')\n", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH)], capture_output=True, cwd=self.workspace,
            env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.workspace)}, timeout=30,
        )
        self.assertEqual(result.returncode, 0)
        self.assertNotIn(b"PLANTED", result.stdout)
        self.assertTrue(result.stdout)

    def test_silent_without_config_or_handoff(self) -> None:
        (self.state / "handoff.md").unlink()
        self.assertEqual(self.run_main(), b"")
        (self.workspace / "masflow.config.json").unlink()
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.tmp / "ws")}):
            # no config up the tree from the workspace (the tmp tree has none)
            self.assertEqual(self.run_main(), b"")


if __name__ == "__main__":
    unittest.main()
