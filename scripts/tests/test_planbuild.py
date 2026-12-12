"""The built live handoff (`planbuild.build_handoff`, `planbuild.live_problems`) and the additive `planlane` helpers
(MASFLOW-PLAN-PROMOTE slice 3; AC13, AC23, RC4, RC5, RC15, RC22, RC23).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import planbuild  # noqa: E402
import planlane  # noqa: E402
import planseal  # noqa: E402
import state  # noqa: E402
from tests.test_planseal import PLAN  # noqa: E402
from tests.test_plansealed import SealedPlanCase  # noqa: E402

TITLE = 'Fix: the "core" café'
TODAY = "2026-02-02"
KEYS = masflow.HANDOFF_KEYS
TEMPLATE = (masflow.TEMPLATES_DIR / "handoff.md").read_text(encoding="utf-8")
PINNED_IDENTITY = '{"capability":null,"closes":["A-1","B_2"],"story":"X-1","title":"Fix: the \\"core\\" caf\\u00e9","track":"full"}'


class BuildCase(SealedPlanCase):
    def handoff_text(self, *args, **kwargs) -> str:
        text = super().handoff_text(*args, **kwargs)
        return (text.replace("title: T\n", f"title: '{TITLE}'\n")
                .replace("next_agent: null", "next_agent: PREPARED-AGENT")
                .replace("next_task: null", "next_task: PREPARED-TASK")
                .replace("## 4. Execution Log\n\n", "## 4. Execution Log\n- 2026-01-01 planner success — PREPARED-LOG\n\n"))

    def sealed_plan(self, closes: str = "closes: [CARD-1, CARD-2]\n") -> None:
        self.make_plan(slices=[("2", ["src/a.py"], ["docs/read.md"]), ("3", ["src/new.py"], [])], extra_front=closes)
        self.seal()

    def built(self) -> tuple[str, dict[str, str], object]:
        with planseal.take_snapshot(self.state, PLAN) as snap:
            sealed = self.load()
            self.assertEqual([], sealed.invalid)
            text = planbuild.build_handoff(snap, sealed, TEMPLATE, KEYS, TODAY)
            return text, dict(snap.specs), sealed

    def problems_of(self, text: str, specs: dict[str, str], sealed) -> list[str]:
        return planbuild.live_problems(text, specs, KEYS, sealed)


class BuildHandoffTest(BuildCase):
    def test_built_handoff_has_every_key_and_the_sealed_identity(self) -> None:
        self.sealed_plan()
        text, _, _ = self.built()
        meta, _ = state.split_front_matter(text)
        self.assertEqual(KEYS + ["closes"], list(meta))
        self.assertEqual([], planlane.duplicated_keys(text))
        self.assertEqual(["CARD-1", "CARD-2"], meta["closes"])
        self.assertEqual(TITLE, meta["title"])
        self.assertIn("closes: [CARD-1, CARD-2]\n", text)
        self.assertEqual((4, "in_progress", "2"), (int(meta["phase"]), meta["status"], meta["current_slice"]))
        self.assertEqual(("masflow", "masflow", TODAY), (meta["next_agent"], meta["updated_by"], meta["updated_at"]))
        self.assertEqual("1", str(meta["masflow"]))
        with planseal.take_snapshot(self.state, PLAN) as snap:
            sealed = self.load()
            without = snap.handoff.replace("closes: [CARD-1, CARD-2]\n", "")
            snap.handoff = without
            self.assertIn("closes: null\n", planbuild.build_handoff(snap, sealed, TEMPLATE, KEYS, TODAY))

    def test_built_sections_hash_to_the_sealed_digests(self) -> None:
        self.sealed_plan()
        text, specs, sealed = self.built()
        self.assertEqual([], self.problems_of(text, specs, sealed))
        self.assertEqual(sorted(f"slice-{n}.md" for n in "23"), sorted(specs))

    def test_volatile_keys_reset_and_section_4_is_fresh(self) -> None:
        self.sealed_plan()
        text, _, sealed = self.built()
        for volatile in ("PREPARED-AGENT", "PREPARED-TASK", "PREPARED-LOG", "phase: 1.5", "status: planned",
                         "updated_by: planner"):
            self.assertNotIn(volatile, text)
        log = state.sections(state.split_front_matter(text)[1])["4"]
        entries = [line for line in log.splitlines() if line.startswith("- ")]
        self.assertEqual(1, len(entries))
        self.assertIn(f"{TODAY} masflow:plan_promote success", entries[0])
        self.assertIn(f"{PLAN} promoted from the sealed plan {sealed.digest[:12]}", entries[0])


class LiveProblemsTest(BuildCase):
    def test_duplicate_key_or_heading_is_a_live_problem(self) -> None:
        self.sealed_plan()
        text, specs, sealed = self.built()
        section_2 = state.sections(state.split_front_matter(text)[1])["2"]
        title_line = f"title: '{TITLE}'"
        mutations = {
            "duplicated key": (text.replace("\n---\n", "\ntitle: x\n---\n", 1), "'title' is duplicated"),
            "extra key": (text.replace("\n---\n", "\nevil: 1\n---\n", 1), "'evil' is not allowed"),
            "duplicated heading": (text + "## 3. Technical Plan\n", "'## 3.' is duplicated"),
            "sixth section": (text + "\n## 6. Extra\n", "sections must be"),
            "missing section": (text.replace(section_2, ""), "sections must be"),
            "one byte in section 3": (text.replace("| Title |", "| Titlf |"), "section 3 differs"),
            "another title": (text.replace(title_line, "title: Another"), "identity differs"),
            "wrong status": (text.replace("status: in_progress", "status: planned"), "status must be 'in_progress'"),
        }
        for name, (mutated, needle) in mutations.items():
            with self.subTest(name):
                self.assertTrue(any(needle in problem for problem in self.problems_of(mutated, specs, sealed)), name)
        extra = {**specs, "slice-9.md": "# nine\n"}
        outside = {**specs, "evil.md": "x"}
        first = sorted(specs)[0]
        specs_cases = {
            "a spec with other bytes": ({**specs, first: specs[first] + "x"}, "differs from the sealed digest"),
            "a missing spec": ({k: v for k, v in specs.items() if k != first}, "is missing"),
            "an extra spec": (extra, "is not a sealed spec"),
            "a spec name outside the id pattern": (outside, "outside the slice id pattern"),
        }
        for name, (changed, needle) in specs_cases.items():
            with self.subTest(name):
                self.assertTrue(any(needle in problem for problem in self.problems_of(text, changed, sealed)), name)

    def test_current_slice_must_be_a_sealed_slice_id(self) -> None:
        self.sealed_plan()
        text, specs, sealed = self.built()
        for value in ("9", "../x", "a b", "null", "2.5"):
            with self.subTest(value):
                mutated = text.replace("current_slice: 2\n", f"current_slice: {value}\n")
                self.assertTrue(any("current_slice is not a sealed slice id" in problem
                                    for problem in self.problems_of(mutated, specs, sealed)))
        self.assertEqual([], self.problems_of(text.replace("current_slice: 2\n", "current_slice: 3\n"), specs, sealed))


class PlanlaneHelpersTest(BuildCase):
    def test_planlane_helpers_keep_the_sealed_behaviour(self) -> None:
        planned = self.handoff.read_text(encoding="utf-8")
        self.assertEqual([], planlane.handoff_problems(planned, KEYS))
        doubled = planned.replace("\n---\n", "\nstory: OTHER\n---\n", 1)
        self.assertEqual(["front matter key 'story' is duplicated"], planlane.handoff_problems(doubled, KEYS))
        self.assertEqual(["story"], planlane.duplicated_keys(doubled))
        self.assertEqual([], planlane.duplicated_keys("no front matter"))
        live = planned.replace("status: planned", "status: in_progress")
        self.assertEqual(["status must be 'planned', got 'in_progress'"], planlane.handoff_problems(live, KEYS))
        self.assertEqual([], planlane.handoff_problems(live, KEYS, status="in_progress"))
        self.assertEqual(["status must be 'in_progress', got 'planned'"],
                         planlane.handoff_problems(planned, KEYS, status="in_progress"))
        self.sealed_plan()
        meta, _ = state.split_front_matter(self.handoff.read_text(encoding="utf-8"))
        self.assertEqual(planlane.plan_digests(self.state, PLAN)["handoff#meta"], planlane.identity_digest(meta))

    def test_identity_digest_is_pinned_to_a_literal(self) -> None:
        meta = {"story": "X-1", "title": TITLE, "capability": None, "track": "full", "closes": ["A-1", "B_2"],
                "phase": 4, "status": "planned", "next_agent": "x", "updated_at": "2026-01-01", "other": [1]}
        self.assertEqual(PINNED_IDENTITY, planlane.identity_digest(meta))


if __name__ == "__main__":
    unittest.main()
