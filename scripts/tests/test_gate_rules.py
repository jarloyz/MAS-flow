"""Pins the gate rules of METHOD-2 on the rendered prompts: shared gates table, Security slice,
Remnants scope rule and the gate quick_fix."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
from tests.test_prompts import workspace  # noqa: E402
from tests.test_remnants import remnants_section, sentences_with  # noqa: E402

TAG = "title starts with `[security]`"
QUICK_FIX = "A `sev: low` finding carries a `quick_fix`"


def rendered() -> dict[str, str]:
    packs = sorted(p.name for p in masflow.PACKS_DIR.iterdir() if p.is_dir())
    ws = workspace(packs, ["claude-code"])
    agents = masflow.resolve_agents(ws)
    values = masflow.placeholder_values(ws, agents)
    texts = {}
    for role in ("guard", "security"):
        texts[role] = masflow.full_prompt(agents[role], values, masflow.CLAUDE_AGENT_ADAPTER.format(shell=""))
    return texts


def lines_with(text: str, *needles: str) -> list[str]:
    return [line for line in text.splitlines() if all(n in line for n in needles)]


# (agent, unit, needles): each pin must match exactly one unit of that rendered prompt
PINS = {
    "tier2_row": ("guard", lines_with, ("| 2. Slice checks", "`tests.full_per_slice`", "full suite")),
    "full_suites": ("guard", sentences_with, ("Full suites run only in tier 4", "tier 2", "opts in")),
    "security_slice": ("guard", lines_with, ("**Security slice:**", TAG, "shell or process execution",
                                              "agent prompts or guardrail files", "threat-model control")),
    "guard_tag": ("guard", sentences_with, ("`PLAN:security-tag`", "`blocker`", TAG)),
    "security_tag": ("security", sentences_with, ("carries a control", TAG)),
    "in_scope": ("guard", sentences_with, ("inside the story's scope", "never a card or `deuda:`",
                                           "architect revision", "fix slice")),
    "out_of_scope": ("guard", sentences_with, ("Outside the story's scope",
                                               "else on the next card of the `plan.md` queue", "board followup")),
    "guard_low": ("guard", sentences_with, ("`sev: low`", "`quick_fix`", "smallest code change")),
    "security_low": ("security", sentences_with, ("`sev: low`", "`quick_fix`", "smallest code change")),
    "guard_json": ("guard", lines_with, ('"quick_fix"',)),
    "security_json": ("security", lines_with, ('"quick_fix"',)),
    "stays_open": ("guard", sentences_with, ("applied", "stays open", "re-audit", "`story_audit`")),
    "guard_confirm": ("guard", sentences_with, ("Confirm each applied", "`quick_fix`", "your own findings")),
    "security_confirm": ("security", sentences_with, ("Confirm each applied", "`quick_fix`", "your own findings")),
}


class GateRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = rendered()

    def one(self, name: str) -> str:
        agent, finder, needles = PINS[name]
        found = finder(self.texts[agent], *needles)
        self.assertEqual(len(found), 1, f"{name}: {found}")
        return found[0]

    def test_gates_table_runs_full_suite_in_tier2_on_opt_in(self):
        self.one("tier2_row")
        self.one("full_suites")

    def test_security_slice_is_defined_once(self):
        self.one("security_slice")

    def test_reviews_require_the_security_tag(self):
        self.one("guard_tag")
        self.one("security_tag")

    def test_in_scope_med_high_fixed_in_story(self):
        self.one("in_scope")

    def test_out_of_scope_med_high_keeps_card_routing(self):
        self.one("out_of_scope")

    def test_gates_propose_quick_fix_for_low(self):
        for name in ("guard_low", "security_low", "guard_json", "security_json"):
            self.one(name)

    def test_applied_quick_fix_stays_open_until_gate_confirms(self):
        self.one("stays_open")

    def test_gates_confirm_applied_quick_fixes(self):
        self.one("guard_confirm")
        self.one("security_confirm")

    def test_new_remnants_lines_keep_the_rule_clean(self):
        section = remnants_section(masflow.CORE_DIR.joinpath("_shared.md").read_text(encoding="utf-8"))
        for name in ("in_scope", "stays_open"):
            line = self.one(name)
            self.assertIn(line, section)
            self.assertNotIn(";", line)
            self.assertIsNone(re.search(r"\b(missing|closes)\b", line))

    def test_pins_fail_without_their_clause(self):
        for name, (agent, finder, needles) in PINS.items():
            hit = self.one(name)
            without = self.texts[agent].replace(hit, "")
            self.assertEqual(finder(without, *needles), [], name)


if __name__ == "__main__":
    unittest.main()
