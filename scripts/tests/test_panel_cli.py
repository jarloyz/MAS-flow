import contextlib
import io
import json
import shutil
import sys
import tempfile
import time
import unicodedata
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import panel  # noqa: E402
from tests import panel_fixtures as fx  # noqa: E402

SENTINEL = "SENTINEL-PROMPT-" + "xyz"
PLAN = (
    "# Plan\n\n## Queue\n\n| # | Card | Prompt |\n|---|---|---|\n"
    f"| 1 | NEXT-1 | `{SENTINEL}` |\n\n"
    "## Human tasks\n\n- [ ] Approve the thing\n- [x] Done thing\n\n"
    "## Registro\n\n- 2026-12-01 first entry\n- 2026-12-02 second entry\n"
)


class PanelCliCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "masflow.config.json").write_text(
            json.dumps({"masflow": 1, "state_dir": ".masflow", "projects": []}), encoding="utf-8")

    def state(self, **overrides: object) -> Path:
        target = self.root / ".masflow"
        if target.exists():
            shutil.rmtree(target)
        made = fx.make_state(self.root, **overrides)
        made.rename(target)
        return target

    def run_cli(self, *flags: str) -> tuple[int, str]:
        argv = sys.argv
        sys.argv = ["masflow.py", "--workspace", str(self.root), "panel", *flags]
        out = io.StringIO()
        code = 0
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                masflow.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
        finally:
            sys.argv = argv
        return code, out.getvalue()

    def data(self, state_dir: Path) -> dict:
        return panel.build(state_dir, {"projects": []})

    @staticmethod
    def tree(state_dir: Path) -> dict:
        return {str(p): p.read_bytes() for p in sorted(state_dir.rglob("*")) if p.is_file()}


class TestPanelCommand(PanelCliCase):
    def test_text_shows_every_section(self) -> None:
        self.state(plan=PLAN)
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        for needle in ("Pipeline: HU-1", "Board:", "Ready (top 7 of 9):", "R-1", "Blocked:", "B-1",
                       "Hygiene:", "Verify: green", "Next: NEXT-1", "Human tasks:", "Log:"):
            self.assertIn(needle, out)

    def test_panel_command_writes_nothing(self) -> None:
        state_dir = self.state(plan=PLAN)
        before = self.tree(state_dir)
        for flags in ((), ("--json",), ("--compact",), ("--line",)):
            self.assertEqual(self.run_cli(*flags)[0], 0)
        self.assertEqual(self.tree(state_dir), before)
        events = state_dir / "events.jsonl"
        self.assertEqual(events.read_bytes() if events.exists() else b"", before.get(str(events), b""))

    def test_text_flags_overdue_review_only(self) -> None:
        data = self.data(self.state())
        data["board"]["blocked"] = [
            {"id": "B-1", "title": "t", "owner": "me", "next": "n", "review": "2020-01-01", "overdue": True},
            {"id": "B-2", "title": "t", "owner": "me", "next": "n", "review": "2999-01-01", "overdue": False},
        ]
        lines = panel.render_text(data).splitlines()
        self.assertIn("OVERDUE", [l for l in lines if "B-1" in l][0])
        self.assertNotIn("OVERDUE", [l for l in lines if "B-2" in l][0])

    def test_text_shows_plan_block(self) -> None:
        text = panel.render_text(self.data(self.state(plan=PLAN)))
        self.assertIn(f"Next: NEXT-1 — {SENTINEL}", text)
        self.assertIn("Approve the thing", text)
        self.assertNotIn("Done thing", text)
        self.assertIn("2026-12-02 second entry", text)

    def test_text_without_plan_has_no_plan_lines(self) -> None:
        text = panel.render_text(self.data(self.state()))
        for needle in ("Next:", "Human tasks", "Log:", "Plan"):
            self.assertNotIn(needle, text)

    def test_text_marks_missing_plan_section_unavailable(self) -> None:
        text = panel.render_text(self.data(self.state(plan="# Plan\n\n## Queue\n\n| Card | Prompt |\n|---|---|\n| X-1 | `p` |\n")))
        self.assertIn("Next: X-1", text)
        self.assertIn("Human tasks: unavailable (not found)", text)
        self.assertIn("Log: unavailable (not found)", text)

    def test_json_is_one_document_equal_to_build(self) -> None:
        state_dir = self.state(plan=PLAN)
        code, out = self.run_cli("--json")
        self.assertEqual(code, 0)
        shown = json.loads(out)
        built = panel.build(state_dir, {"projects": []})
        for doc in (shown, built):
            doc.pop("generated_at")
            doc["verify"].pop("age_hours", None)
            doc["verify"].pop("age", None)
        self.assertEqual(shown, built)

    def test_json_plan_is_null_without_plan_file(self) -> None:
        self.state()
        self.assertIsNone(json.loads(self.run_cli("--json")[1])["plan"])

    def test_unknown_sources_are_reported_and_exit_zero(self) -> None:
        state_dir = self.state(baseline=False, handoff="no front matter here\n")
        (state_dir / "verify_log.md").unlink()
        for flags in ((), ("--compact",), ("--line",), ("--json",)):
            self.assertEqual(self.run_cli(*flags)[0], 0)
        text = self.run_cli()[1]
        self.assertIn("Pipeline: unavailable (malformed)", text)
        self.assertIn("Verify: unavailable (missing)", text)
        self.assertIn("Hygiene: unavailable (no baseline)", text)

    def test_text_labels_hygiene_as_stored_baseline_board_rules_only(self) -> None:
        text = panel.render_text(self.data(self.state()))
        hygiene_line = [l for l in text.splitlines() if l.startswith("Hygiene:")][0]
        self.assertIn("stored baseline, board rules only", hygiene_line)
        self.assertIn("accepted", hygiene_line)

    def test_large_workspace_under_one_second(self) -> None:
        cards = "".join(f"- [R-{n}] **(P1)** Card {n} · track: full\n" for n in range(700))
        board = "# Board\n\n## Ready\n" + cards + "\n## Done\n- [D-1] d · track: full\n"
        verify = fx.VERIFY_LOG + "".join(f"- 2026-11-01 10:00 green — p@abc {n} failed\n" for n in range(300))
        state_dir = self.state(board=board, verify_log=verify)
        (state_dir / "events.jsonl").write_text("".join(json.dumps({"n": n}) + "\n" for n in range(5000)), encoding="utf-8")
        start = time.perf_counter()
        panel.render_text(self.data(state_dir))
        self.assertLess(time.perf_counter() - start, 1.0)


class TestLongBoardLines(PanelCliCase):
    def test_overlong_card_lines_keep_trailing_fields(self) -> None:
        pad = "w" * 2500
        board = (
            f"# Board\n\n## Blocked\n- [B-1] {pad} · track: full · owner: me · next: go · review: 2999-01-01\n\n"
            f"## Ready\n- [R-1] {pad} · track: full\n"
        )
        state_dir = self.state(board=board)
        data = self.data(state_dir)
        self.assertEqual(data["hygiene"]["new"], 0)
        self.assertEqual(data["hygiene"]["status"], "green")
        blocked = data["board"]["blocked"][0]
        self.assertEqual((blocked["owner"], blocked["next"], blocked["review"]), ("me", "go", "2999-01-01"))


class TestPanelRenderers(PanelCliCase):
    def hostile_data(self) -> dict:
        h = fx.hostile()
        plan = f"## Queue\n\n| Card | Prompt |\n|---|---|\n| {h} | `{h}` |\n\n## Human tasks\n\n- [ ] {h}\n\n## Log\n\n- 2026-12-01 {h}\n"
        board = (
            f"# Board\n\n## Blocked\n- [B-1] {h} · track: full · owner: {h} · next: {h} · review: 2020-01-01\n\n"
            f"## Ready\n- [R-1] **(P1)** {h} · track: full\n"
        )
        handoff = fx.HANDOFF.replace("title: A title", f"title: {h}").replace("next_agent: executor", f"next_agent: {h}")
        return self.data(self.state(plan=plan, board=board, handoff=handoff))

    def test_no_renderer_emits_control_characters(self) -> None:
        data = self.hostile_data()
        for name, out in (("text", panel.render_text(data)), ("compact", panel.render_compact(data)),
                          ("line", panel.render_line(data)), ("json", json.dumps(data, indent=2, ensure_ascii=False))):
            for char in out.replace("\n", ""):
                self.assertNotEqual(unicodedata.category(char), "Cc", name)
                self.assertNotEqual(ord(char), 0x1B, name)
            if name != "json":
                self.assertNotIn("<", out, name)
                self.assertNotIn(">", out, name)
        long_field = dict(data)
        long_field["board"] = {**data["board"], "ready": [{"id": "R-1", "priority": None, "title": "y" * 500}]}
        self.assertIn("…", panel.render_compact(long_field))
        self.assertIn("—", panel.render_compact(long_field))

    def test_text_and_compact_show_titles_without_leading_spans(self) -> None:
        board = (
            "# Board\n\n## Ready\n- [R-1] **(P1)** **(nota)** Real title \u00b7 track: full\n"
            "- [R-2] **(P2)** **(only)** \u00b7 track: full\n"
        )
        self.state(board=board)
        for flags in ((), ("--compact",)):
            code, out = self.run_cli(*flags)
            self.assertEqual(code, 0)
            self.assertIn("R-1 Real title", out)
            self.assertNotIn("**", out)
            self.assertRegex(out, r"R-2 \S+")
            self.assertIn("R-2 (P2) (only)", out)

    def test_render_text_on_raw_dict_does_not_crash(self) -> None:
        raw = {"pipeline": {"available": False, "reason": "missing"}, "board": {"available": False, "reason": "missing"},
               "hygiene": {"available": False, "reason": "x"}, "verify": {"available": False, "reason": "y"}, "plan": None}
        text = panel.render_text(raw)
        self.assertIn("Pipeline: unavailable (missing)", text)
        self.assertNotIn("Next:", text)

    def long_data(self) -> dict:
        long = "x" * 150
        ready = "".join(f"- [R-{n}] **(P1)** {long}{n} · track: full\n" for n in range(60))
        blocked = "".join(f"- [B-{n}] {long} · track: full · owner: {long} · next: {long} · review: 2020-01-01\n" for n in range(20))
        board = f"# Board\n\n## Blocked\n{blocked}\n## Ready\n{ready}"
        tasks = "".join(f"- [ ] {long} {n}\n" for n in range(30))
        plan = f"## Queue\n\n| Card | Prompt |\n|---|---|\n| NEXT-1 | `{SENTINEL}` |\n\n## Human tasks\n\n{tasks}\n## Log\n\n- 2026-12-01 {long}\n"
        return self.data(self.state(board=board, plan=plan))

    def test_compact_budget_is_25_lines_and_2048_bytes(self) -> None:
        self.assertEqual(panel.COMPACT_MAX_LINES, 25)
        self.assertEqual(panel.COMPACT_MAX_BYTES, 2048)
        out = panel.render_compact(self.long_data())
        self.assertLessEqual(len(out.splitlines()), 25)
        self.assertLessEqual(len(out.encode("utf-8")), 2048)
        self.assertEqual(out.splitlines()[0], panel.DATA_NOTICE)
        self.assertEqual(out.splitlines()[-1], panel.POINTER)

    def test_compact_starts_with_the_data_notice(self) -> None:
        for data in (self.data(self.state(plan=PLAN)), self.long_data()):
            self.assertEqual(panel.render_compact(data).splitlines()[0], panel.DATA_NOTICE)

    def test_compact_never_prints_the_queue_prompt(self) -> None:
        data = self.data(self.state(plan=PLAN))
        self.assertNotIn(SENTINEL, panel.render_compact(data))
        self.assertNotIn(SENTINEL, panel.render_line(data))
        self.assertIn(SENTINEL, panel.render_text(data))
        self.assertIn(SENTINEL, json.dumps(data))
        self.assertIn("NEXT-1", panel.render_compact(data))

    def test_line_form_is_exactly_one_line(self) -> None:
        h = "a" + chr(0x0A) + chr(0x1B) + "[31mb" + chr(0x07)
        data = {
            "pipeline": {"available": True, "story": "S" + h, "phase": "4" + h, "status": "ok" + h},
            "plan": {"available": True, "queue": {"available": True, "next": {"card": "Q" + h, "prompt": "p"}}},
        }
        out = panel.render_line(data)
        self.assertNotIn("\n", out)
        self.assertLessEqual(len(out), panel.LINE_MAX)
        self.assertTrue(out.startswith(panel.LINE_NOTICE))
        for char in out:
            self.assertNotEqual(unicodedata.category(char), "Cc")
        self.assertNotIn("<", out)

    def test_output_flags_are_mutually_exclusive(self) -> None:
        self.state()
        self.assertNotEqual(self.run_cli("--json", "--line")[0], 0)
        self.assertNotEqual(self.run_cli("--compact", "--line")[0], 0)


class TestHygieneCliUnchanged(PanelCliCase):
    def hygiene_json(self) -> tuple[int, list[str]]:
        argv = sys.argv
        sys.argv = ["masflow.py", "--workspace", str(self.root), "hygiene", "--json"]
        out = io.StringIO()
        code = 0
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                masflow.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
        finally:
            sys.argv = argv
        rows = json.loads(out.getvalue())["data"]["rows"]
        return code, sorted(f"{rule}:{card}" for rule, row in rows.items() for card in row["new"])

    def test_hygiene_cli_findings_are_the_same_around_a_panel_run(self) -> None:
        pad = "w" * 2100
        board = (
            f"# Board\n\n## Blocked\n- [B-1] **(P1)** {pad} \u00b7 track: full \u00b7 owner: me \u00b7 next: go"
            " \u00b7 review: 2999-01-01\n\n## Ready\n- [R-1] **(P1)** No track card\n"
            "- [R-2] **(P2)** **(only)** \u00b7 track: full\n"
        )
        self.state(board=board)
        before = self.hygiene_json()
        self.assertEqual(self.run_cli("--compact")[0], 0)
        after = self.hygiene_json()
        self.assertEqual(before, after)
        self.assertEqual(before[1], ["no_track:R-1"])
        self.assertNotEqual(before[0], 0)


if __name__ == "__main__":
    unittest.main()
