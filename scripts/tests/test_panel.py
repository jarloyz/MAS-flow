import ast
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hygiene  # noqa: E402
import panel  # noqa: E402
from tests import panel_fixtures as fx  # noqa: E402

NOW = datetime(2026, 12, 1, 10, 30)


class PanelTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def build(self, state_dir: Path) -> dict:
        return panel.build(state_dir, fx.CONFIG, now=NOW)


class PanelBuildTest(PanelTestCase):
    def test_pipeline_fields_from_front_matter(self) -> None:
        handoff = fx.HANDOFF.replace("next_task: Do the thing", "next_task: [a, b]").replace(
            "story: HU-1", "story: null"
        )
        result = self.build(fx.make_state(self.tmp, handoff=handoff))
        pipe = result["pipeline"]
        self.assertTrue(pipe["available"])
        self.assertIsNone(pipe["story"])
        self.assertEqual(pipe["title"], "A title")
        self.assertEqual(pipe["phase"], "4")
        self.assertEqual(pipe["current_slice"], "2")
        self.assertEqual(pipe["next_agent"], "executor")
        self.assertEqual(pipe["next_task"], "a, b")
        self.assertEqual(result["generated_at"], "2026-12-01T10:30:00")
        self.assertIsNone(result["plan"])

    def test_counts_and_first_seven_ready_in_board_order_with_priority(self) -> None:
        board = fx.BOARD.replace("## Done\n", "## Done\n- ~~[Z-1]~~ struck done\n")
        board = board.replace("- [R-9]", "~~[R-9]~~").replace("## Inbox", "## Inbox\n- [I-2] more\n")
        board_section = self.build(fx.make_state(self.tmp, board=board))["board"]
        self.assertEqual(
            board_section["counts"], {"In Progress": 1, "Blocked": 1, "Ready": 8, "Inbox": 2, "Done": 2}
        )
        self.assertEqual(board_section["ready_total"], 8)
        self.assertEqual([c["id"] for c in board_section["ready"]], [f"R-{n}" for n in range(1, 8)])
        self.assertEqual(board_section["ready"][0], {"id": "R-1", "priority": "P1", "title": "Ready card 1"})
        self.assertEqual(board_section["done_ids"], ["Z-1", "D-1", "D-2"])

    def test_every_blocked_card_has_owner_next_review(self) -> None:
        extra = "- [B-2] Second · track: full · owner: you · next: wait · review: 2026-11-01\n"
        board = fx.BOARD.replace("\n## Ready", extra + "\n## Ready", 1)
        blocked = self.build(fx.make_state(self.tmp, board=board))["board"]["blocked"]
        self.assertEqual([b["id"] for b in blocked], ["B-1", "B-2"])
        self.assertEqual(blocked[0]["owner"], "me")
        self.assertEqual(blocked[0]["next"], "unblock it")
        self.assertEqual(blocked[0]["review"], "2026-12-10")
        self.assertEqual(blocked[1]["title"], "Second")

    def test_hygiene_reports_stored_baseline_total_and_board_status(self) -> None:
        state_dir = fx.make_state(self.tmp)
        green = self.build(state_dir)["hygiene"]
        self.assertEqual(green["status"], "green")
        self.assertEqual(green["scope"], "board_rules")
        self.assertEqual(green["new"], 0)
        self.assertEqual(green["baseline_total"], 0)
        self.assertTrue(green["stored"])
        self.assertTrue(green["baseline_accepted_at"])
        board = fx.BOARD.replace("## Inbox\n", "## Inbox\n- [I-9] No track here\n")
        (state_dir / "board.md").write_text(board, encoding="utf-8")
        red = self.build(state_dir)["hygiene"]
        self.assertEqual(red["status"], "red")
        self.assertEqual(red["new"], 1)

    def test_hygiene_drift_is_unknown(self) -> None:
        state_dir = fx.make_state(self.tmp)
        data = hygiene.load_baseline(state_dir)
        data = {**data, "projects": ["gone"], "findings": {r: sorted(i) for r, i in data["findings"].items()}}
        hygiene.write_baseline(state_dir, data, "test", "test")
        result = self.build(state_dir)["hygiene"]
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "drift")

    def test_verify_age_from_last_run_line(self) -> None:
        verify = self.build(fx.make_state(self.tmp))["verify"]
        self.assertTrue(verify["available"])
        self.assertEqual(verify["last_run"], "2026-12-01 08:00")
        self.assertEqual(verify["result"], "green")
        self.assertEqual(verify["age_hours"], 2.5)
        self.assertEqual(verify["age"], "2h")
        old = "- 2026-11-28 07:00 error — x\n"
        again = self.build(fx.make_state(self.tmp / "b", verify_log=old))["verify"]
        self.assertEqual(again["age"], "3d 3h")
        self.assertEqual(again["result"], "error")
        recent = "- 2026-12-01 10:18 green — x\n"
        self.assertEqual(self.build(fx.make_state(self.tmp / "c", verify_log=recent))["verify"]["age"], "12m")

    def test_review_before_today_is_overdue_today_and_later_are_not(self) -> None:
        rows = {"B-1": "2026-11-30", "B-2": "2026-12-01", "B-3": "2026-12-02"}
        body = "".join(
            f"- [{k}] t · track: full · owner: o · next: n · review: {v}\n" for k, v in rows.items()
        )
        board = f"## Blocked\n{body}\n## Ready\n- [R-1] r · track: full\n"
        blocked = self.build(fx.make_state(self.tmp, board=board))["board"]["blocked"]
        self.assertEqual([b["overdue"] for b in blocked], [True, False, False])

    def test_invalid_review_is_not_overdue(self) -> None:
        board = "## Blocked\n- [B-1] t · track: full · owner: o · next: n · review: soon\n"
        blocked = self.build(fx.make_state(self.tmp, board=board))["board"]["blocked"]
        self.assertFalse(blocked[0]["overdue"])
        self.assertEqual(blocked[0]["review"], "soon")


class PanelDegradationTest(PanelTestCase):
    def test_hygiene_unknown_without_or_with_altered_baseline(self) -> None:
        missing = self.build(fx.make_state(self.tmp / "a", baseline=False))["hygiene"]
        self.assertEqual((missing["status"], missing["reason"]), ("unknown", "no baseline"))
        state_dir = fx.make_state(self.tmp / "b")
        path = state_dir / hygiene.BASELINE_NAME
        path.write_text(path.read_text(encoding="utf-8").replace('"test"', '"edited"'), encoding="utf-8")
        altered = self.build(state_dir)["hygiene"]
        self.assertEqual((altered["status"], altered["reason"]), ("unknown", "no baseline"))
        self.assertFalse(altered["available"])

    def test_verify_unavailable_without_log_or_run_line(self) -> None:
        state_dir = fx.make_state(self.tmp / "a")
        (state_dir / "verify_log.md").unlink()
        self.assertEqual(self.build(state_dir)["verify"], {"available": False, "reason": "missing"})
        no_run = fx.make_state(self.tmp / "b", verify_log="# Verify\n- core (19): X\n")
        self.assertEqual(self.build(no_run)["verify"], {"available": False, "reason": "not found"})

    def test_malformed_front_matter_keeps_other_sections(self) -> None:
        result = self.build(fx.make_state(self.tmp, handoff="no front matter at all\n"))
        self.assertEqual(result["pipeline"], {"available": False, "reason": "malformed"})
        self.assertTrue(result["board"]["available"])
        self.assertTrue(result["verify"]["available"])
        self.assertEqual(result["hygiene"]["status"], "green")

    def test_unreadable_board_keeps_other_sections(self) -> None:
        state_dir = fx.make_state(self.tmp)
        (state_dir / "board.md").unlink()
        (state_dir / "board.md").mkdir()
        result = self.build(state_dir)
        self.assertEqual(result["board"], {"available": False, "reason": "unreadable"})
        self.assertEqual(result["hygiene"]["reason"], "unreadable")
        self.assertTrue(result["pipeline"]["available"])
        self.assertTrue(result["verify"]["available"])

    def test_oversized_file_is_unavailable(self) -> None:
        state_dir = fx.make_state(self.tmp)
        with mock.patch.object(panel, "MAX_FILE_BYTES", 50):
            result = self.build(state_dir)
        self.assertEqual(result["pipeline"], {"available": False, "reason": "too large"})
        self.assertEqual(result["board"]["reason"], "too large")
        self.assertEqual(result["verify"]["reason"], "too large")
        self.assertEqual(result["hygiene"]["reason"], "too large")

    def test_missing_state_dir_never_raises(self) -> None:
        result = self.build(self.tmp / "nowhere")
        self.assertFalse(result["pipeline"]["available"])
        self.assertFalse(result["board"]["available"])
        self.assertEqual(result["hygiene"]["status"], "unknown")


class PanelCleanTest(PanelTestCase):
    def test_clean_removes_control_and_ansi_and_cuts(self) -> None:
        esc, bel = chr(0x1B), chr(0x07)
        self.assertEqual(
            panel.clean("a" + esc + "[31m" + "b" + bel + chr(0x202E) + "c" + "\n" + "d"), "abc d"
        )
        self.assertEqual(panel.clean("hello"), "hello")
        self.assertNotIn(esc, panel.clean(esc + esc + "[31m[31m"))
        self.assertEqual(panel.clean("x" + esc + "]0;evil" + bel + "y"), "xy")
        self.assertEqual(panel.clean("x" + esc + "]0;evil" + esc + "\\" + "y"), "xy")
        self.assertEqual(panel.clean("a" + chr(0x9B) + "b" + chr(0xE0041) + chr(0xFE0F) + chr(0xE0100)), "ab")
        cut = panel.clean("z" * 500)
        self.assertEqual(len(cut), panel.FIELD_MAX)
        self.assertTrue(cut.endswith(panel.MARK))
        self.assertEqual(panel.clean("z" * 120), "z" * 120)
        self.assertEqual(panel.clean("12345", limit=5), "12345")
        self.assertEqual(panel.clean("123456", limit=5), "1234" + panel.MARK)

    def test_clean_neutralises_angle_brackets(self) -> None:
        out = panel.clean("<script>alert(1)</script>")
        self.assertNotIn("<", out)
        self.assertNotIn(">", out)
        self.assertEqual(out, "‹script›alert(1)‹/script›")

    def test_every_string_from_hostile_files_is_clean(self) -> None:
        bad = fx.hostile()
        handoff = fx.HANDOFF.replace("title: A title", f'title: "{bad}"').replace(
            "next_task: Do the thing", f"next_task: [{bad}, {bad}]"
        )
        board = (
            f"## Blocked\n- [B-{bad}] Blocked {bad} · track: full · owner: {bad} · next: {bad} · review: {bad}\n\n"
            f"## Ready\n- [R-{bad}] **(P1)** Title {bad} · track: full\n\n## Done\n- [D-{bad}] x\n"
        )
        state_dir = fx.make_state(
            self.tmp, handoff=handoff, board=board, verify_log=f"- 2026-12-01 08:00 green — {bad}\n"
        )
        data = hygiene.load_baseline(state_dir)
        data["accepted_at"] = bad
        data["findings"] = {rule: sorted(ids) for rule, ids in data["findings"].items()}
        hygiene.write_baseline(state_dir, data, "test", "test")
        result = self.build(state_dir)
        leaves: list[str] = []

        def walk(node: object) -> None:
            if isinstance(node, dict):
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
            elif isinstance(node, str):
                leaves.append(node)

        walk(result)
        self.assertGreater(len(leaves), 10)
        for leaf in leaves:
            self.assertEqual(leaf, panel.clean(leaf), repr(leaf))
            self.assertNotIn(chr(0x1B), leaf)
        self.assertEqual(result["hygiene"]["baseline_accepted_at"], panel.clean(bad))
        self.assertTrue(result["board"]["blocked"][0]["id"].startswith("B-a"))


class PanelReadOnlyTest(PanelTestCase):
    def snapshot(self, root: Path) -> dict[str, bytes]:
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

    def test_build_writes_nothing_and_spawns_nothing(self) -> None:
        state_dir = fx.make_state(self.tmp)
        before = self.snapshot(self.tmp)
        names_before = sorted(str(p) for p in self.tmp.rglob("*"))
        with mock.patch("subprocess.Popen") as popen, mock.patch("subprocess.run") as run, \
                mock.patch("os.system") as system, mock.patch("socket.socket") as sock:
            result = self.build(state_dir)
        for spy in (popen, run, system, sock):
            self.assertEqual(spy.call_count, 0)
        self.assertEqual(result["hygiene"]["status"], "green")
        self.assertEqual(self.snapshot(self.tmp), before)
        self.assertEqual(sorted(str(p) for p in self.tmp.rglob("*")), names_before)

    def test_panel_imports_are_allowlisted(self) -> None:
        tree = ast.parse((Path(panel.__file__)).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertLessEqual(imported, {"__future__", "re", "unicodedata", "datetime", "pathlib", "hygiene", "runs", "state"})
        source = Path(panel.__file__).read_text(encoding="utf-8")
        self.assertNotIn("os.system", source)
        self.assertNotIn("BaseException", source)


if __name__ == "__main__":
    unittest.main()
