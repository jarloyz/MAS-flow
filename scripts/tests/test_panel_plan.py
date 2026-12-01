import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import panel  # noqa: E402
from tests import panel_fixtures as fx  # noqa: E402

NOW = datetime(2026, 12, 1, 10, 30)

PLAN_ES = (
    "# Plan\n\n## Cola (en orden)\n\n| # | Card | Por qué ahora | Prompt para el chat de tarea |\n|---|---|---|---|\n"
    "| 1 | HU-1 | en curso \\| con pipe | `/masflow HU-1` |\n"
    "| 2 | NEXT-2 | motivo | `/masflow NEXT-2 <x>` |\n\n"
    "## Tareas del Human (en paralelo)\n\n- [ ] Primera tarea\n- [x] Hecha\n- [ ] Segunda tarea\n\n"
    "## Registro\n\n- 2026-11-01 · A · uno\n- 2026-11-02 · B · dos\n- 2026-11-03 · C · tres\n- 2026-12-01 · D · cuatro\n"
)

PLAN_EN = (
    "## Journal\n\n- 2026-11-02 · B · two\n- 2026-12-01 · D · four\n\n"
    "## Chores\n\n- [ ] First chore\n- [x] Done chore\n\n"
    "## Queue\n\n| # | Name | Command |\n|---|---|---|\n| 1 | Q-1 | `/masflow Q-1` |\n"
)


def walk(value: object):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)
    else:
        yield value


def tree_bytes(root: Path) -> dict:
    return {
        str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()
    }


class PlanTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def plan(self, text: str | None, config: dict | None = None, **state: object) -> dict | None:
        state_dir = fx.make_state(self.tmp, plan=text, **state)
        return panel.build(state_dir, config if config is not None else fx.CONFIG, now=NOW)["plan"]


class PlanDetectionTest(PlanTestCase):
    def test_plan_next_row_open_tasks_and_last_three_log_lines(self) -> None:
        plan = self.plan(PLAN_ES, handoff=fx.HANDOFF.replace("story: HU-1", "story: OTHER"))
        self.assertTrue(plan["available"])
        self.assertEqual(plan["file"], "plan.md")
        self.assertEqual(plan["queue"]["next"]["card"], "HU-1")
        self.assertEqual(plan["queue"]["next"]["prompt"], "/masflow HU-1")
        self.assertFalse(plan["queue"]["next"]["in_progress"])
        self.assertEqual(plan["human_tasks"]["open"], ["Primera tarea", "Segunda tarea"])
        self.assertEqual(
            plan["log"]["last"], ["2026-11-02 · B · dos", "2026-11-03 · C · tres", "2026-12-01 · D · cuatro"]
        )

    def test_checked_human_tasks_are_not_listed(self) -> None:
        plan = self.plan("## Tasks\n\n- [x] one\n- [X] two\n")
        self.assertEqual(plan["human_tasks"], {"available": True, "open": []})

    def test_next_row_skips_done_and_struck_and_flags_in_progress(self) -> None:
        text = (
            "## Q\n\n| # | Card | Prompt |\n|---|---|---|\n| 1 | D-1 | `/a` |\n| 2 | ~~S-1~~ | `/b` |\n"
            "| 3 | HU-1 | `/masflow HU-1` |\n| 4 | LATER | `/c` |\n"
        )
        plan = self.plan(text)
        self.assertEqual(plan["queue"]["next"], {"card": "HU-1", "prompt": "/masflow HU-1", "in_progress": True})
        (self.tmp / "state" / "board.md").unlink()
        broken = panel.build(self.tmp / "state", fx.CONFIG, now=NOW)["plan"]
        self.assertEqual(broken["queue"]["next"]["card"], "D-1")

    def test_empty_queue_is_available_with_no_next(self) -> None:
        text = "## Q\n\n| # | Card | Prompt |\n|---|---|---|\n| 1 | D-1 | `/a` |\n| 2 | ~~X~~ | `/b` |\n"
        plan = self.plan(text)
        self.assertEqual(plan["queue"], {"available": True, "next": None})

    def test_plan_detected_with_other_headings(self) -> None:
        plan = self.plan(PLAN_EN)
        self.assertEqual(plan["queue"]["next"], {"card": "Q-1", "prompt": "/masflow Q-1", "in_progress": False})
        self.assertEqual(plan["human_tasks"]["open"], ["First chore"])
        self.assertEqual(plan["log"]["last"], ["2026-11-02 · B · two", "2026-12-01 · D · four"])

    def test_plan_heading_override_from_config(self) -> None:
        text = (
            "## Alpha\n\n- [ ] alpha task\n\n## Beta\n\n- [ ] beta task\n\n"
            "## Old log\n\n- 2026-01-01 · old\n\n## New log\n\n- 2026-02-02 · new\n"
        )
        config = {**fx.CONFIG, "panel": {"plan": {"human_tasks": "BETA", "log": "old"}}}
        plan = self.plan(text, config)
        self.assertEqual(plan["human_tasks"]["open"], ["beta task"])
        self.assertEqual(plan["log"]["last"], ["2026-01-01 · old"])
        missing = {**fx.CONFIG, "panel": {"plan": {"queue": "Nope"}}}
        self.assertFalse(self.plan(PLAN_ES, missing)["queue"]["available"])

    def test_checkbox_in_queue_section_does_not_steal_human_tasks(self) -> None:
        text = "## Tasks\n\n- [ ] real\n\n## Q\n\n| # | Card | P |\n|---|---|---|\n| 1 | X-1 | `/x` |\n\n- [ ] stray\n"
        self.assertEqual(self.plan(text)["human_tasks"]["open"], ["real"])

    def test_extra_cells_take_last_cell_as_prompt(self) -> None:
        text = "## Q\n\n| # | Card | Prompt |\n|---|---|---|\n| 1 | X-1 | why | `/a | b` |\n| 2 | short |\n"
        self.assertEqual(self.plan(text)["queue"]["next"]["prompt"], "b`")


class PlanMissingTest(PlanTestCase):
    def test_no_plan_file_gives_none(self) -> None:
        self.assertIsNone(self.plan(None))

    def test_missing_plan_section_is_unavailable_and_others_kept(self) -> None:
        queue = "## Q\n\n| # | Card | P |\n|---|---|---|\n| 1 | X-1 | `/x` |\n"
        tasks = "## T\n\n- [ ] t\n"
        log = "## L\n\n- 2026-01-01 · l\n"
        parts = {"queue": queue, "human_tasks": tasks, "log": log}
        for missing in parts:
            with self.subTest(missing=missing):
                text = "\n".join(body for key, body in parts.items() if key != missing)
                plan = self.plan(text)
                self.assertEqual(plan["available"], True)
                self.assertEqual(plan[missing], {"available": False, "reason": "not found"})
                for key in parts:
                    if key != missing:
                        self.assertTrue(plan[key]["available"], key)

    def test_unreadable_plan_is_unavailable_and_rest_is_kept(self) -> None:
        state_dir = fx.make_state(self.tmp)
        (state_dir / "plan.md").write_bytes(b"\xff\xfe\x00bad")
        result = panel.build(state_dir, fx.CONFIG, now=NOW)
        self.assertEqual(result["plan"], {"available": False, "reason": "unreadable"})
        self.assertTrue(result["board"]["available"])
        (state_dir / "plan.md").write_bytes(b"x" * (panel.MAX_FILE_BYTES + 1))
        result = panel.build(state_dir, fx.CONFIG, now=NOW)
        self.assertEqual(result["plan"], {"available": False, "reason": "too large"})
        self.assertTrue(result["pipeline"]["available"])


class PlanConfinementTest(PlanTestCase):
    def test_plan_file_outside_state_dir_is_refused(self) -> None:
        sentinel = "OUTSIDE-SENTINEL-7731"
        outside = self.tmp / "x.md"
        outside.write_text("## T\n\n- [ ] " + sentinel + "\n", encoding="utf-8")
        state_dir = fx.make_state(self.tmp)
        os.symlink(outside, state_dir / "link.md")
        for name in (str(outside), "../x.md", "a/../../x.md", "link.md"):
            with self.subTest(file=name):
                config = {**fx.CONFIG, "panel": {"plan": {"file": name}}}
                result = panel.build(state_dir, config, now=NOW)
                self.assertEqual(result["plan"], {"available": False, "reason": "refused"})
                self.assertNotIn(sentinel, json.dumps(result))

    def test_malformed_panel_config_is_unavailable_not_a_crash(self) -> None:
        state_dir = fx.make_state(self.tmp, plan=PLAN_ES)
        cases = [
            {"panel": ["x"]}, {"panel": {"plan": "plan.md"}}, {"panel": {"plan": {"file": ""}}},
            {"panel": {"plan": {"file": 7}}}, {"panel": {"plan": {"file": "  "}}},
        ]
        for extra in cases:
            with self.subTest(config=extra):
                result = panel.build(state_dir, {**fx.CONFIG, **extra}, now=NOW)
                self.assertEqual(result["plan"], {"available": False, "reason": "refused"})
                self.assertTrue(result["board"]["available"])
        number = {"panel": {"plan": {"queue": 5, "human_tasks": 5, "log": 5}}}
        result = panel.build(state_dir, {**fx.CONFIG, **number}, now=NOW)
        self.assertEqual(result["plan"]["queue"]["next"]["card"], "HU-1")

    def test_configured_file_inside_state_dir_is_used(self) -> None:
        state_dir = fx.make_state(self.tmp)
        (state_dir / "sub").mkdir()
        (state_dir / "sub" / "other.md").write_text("## T\n\n- [ ] inner\n", encoding="utf-8")
        config = {**fx.CONFIG, "panel": {"plan": {"file": "sub/other.md"}}}
        plan = panel.build(state_dir, config, now=NOW)["plan"]
        self.assertEqual(plan["file"], "sub/other.md")
        self.assertEqual(plan["human_tasks"]["open"], ["inner"])


class PlanSafetyTest(PlanTestCase):
    def test_plan_strings_are_clean(self) -> None:
        bad = fx.hostile().replace(chr(10), " ")
        text = (
            f"## Q\n\n| # | Card | Prompt |\n|---|---|---|\n| 1 | {bad} | `{bad}` |\n\n"
            f"## T\n\n- [ ] {bad}\n\n## L\n\n- 2026-12-01 · {bad}\n"
        )
        config = {**fx.CONFIG, "panel": {"plan": {"file": "plan.md"}}}
        plan = self.plan(text, config)
        strings = [item for item in walk(plan) if isinstance(item, str)]
        self.assertTrue(strings)
        for item in strings:
            self.assertEqual(panel.clean(item, panel.PROMPT_MAX), item)
            for char in item:
                self.assertNotIn(char, "<>" + chr(0x1B) + chr(0x07) + chr(0x202E) + chr(0x9B))
        self.assertIn("‹script›", plan["human_tasks"]["open"][0])

    def test_long_plan_lines_stay_bounded(self) -> None:
        long = "z" * 10_000
        text = f"## T\n\n- [ ] {long}\n\n## L\n\n- 2026-12-01 · {long}\n"
        plan = self.plan(text)
        self.assertLessEqual(len(plan["human_tasks"]["open"][0]), panel.PROMPT_MAX)
        self.assertLessEqual(len(plan["log"]["last"][0]), panel.PROMPT_MAX)

    def test_plan_build_writes_nothing(self) -> None:
        state_dir = fx.make_state(self.tmp, plan=PLAN_ES)
        before = tree_bytes(self.tmp)
        panel.build(state_dir, fx.CONFIG, now=NOW)
        self.assertEqual(tree_bytes(self.tmp), before)


if __name__ == "__main__":
    unittest.main()
