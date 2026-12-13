"""Pins for the executor/fixer quick-fix rules and the executor probe-first rule (METHOD-2, slice 6)."""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import masflow  # noqa: E402

PROBE = ("probe test", "before any other edit", "`needs_human`", "never work around")
QUICK_FIX = ("`sev: low`", "`quick_fix`", "only the slice's files", "at most 10 lines", "no new review round")
REMNANT = ("Otherwise", "remnant", "Remnants rule", "security finding keeps its floor")
CODE_EDIT = ("code edit", "never run a command")
CONFIRMATION = ("applied quick fix stays open", "gate that reported it confirms it.")


def workspace() -> masflow.Workspace:
    config = json.loads((masflow.TEMPLATES_DIR / masflow.CONFIG_NAME).read_text(encoding="utf-8"))
    config.update({"packs": [], "runtimes": ["claude-code"]})
    return masflow.Workspace(Path("/workspace"), config)


def sentences(text: str) -> list[str]:
    return [part for line in text.splitlines() for part in re.split(r"(?<=[.;])\s+", line) if part]


def hits(text: str, needles: tuple[str, ...]) -> list[str]:
    return [s for s in sentences(text) if all(needle in s for needle in needles)]


class ExecutorRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ws = workspace()
        agents = masflow.resolve_agents(ws)
        values = masflow.placeholder_values(ws, agents)
        adapter = masflow.CLAUDE_AGENT_ADAPTER.format(shell="")
        cls.prompts = {name: masflow.full_prompt(agents[name], values, adapter) for name in ("executor", "fixer")}

    def assertOneSentence(self, text: str, needles: tuple[str, ...]) -> str:
        found = hits(text, needles)
        self.assertEqual(len(found), 1, f"{needles}: {found}")
        return found[0]

    def test_executor_runs_probe_first_and_stops_on_red(self):
        self.assertOneSentence(self.prompts["executor"], PROBE)

    def test_executor_applies_small_quick_fix_in_slice(self):
        self.assertOneSentence(self.prompts["executor"], QUICK_FIX)

    def test_fixer_applies_small_quick_fix_in_slice(self):
        self.assertOneSentence(self.prompts["fixer"], QUICK_FIX)

    def test_unfit_quick_fix_stays_a_remnant(self):
        for text in self.prompts.values():
            self.assertNotIn("`deuda:`", self.assertOneSentence(text, REMNANT))

    def test_quick_fix_is_a_code_edit_never_a_command(self):
        for text in self.prompts.values():
            self.assertOneSentence(text, CODE_EDIT)

    def test_applied_quick_fix_needs_gate_confirmation(self):
        for text in self.prompts.values():
            self.assertOneSentence(text, CONFIRMATION)

    def test_quick_fix_results_are_reported(self):
        for text in self.prompts.values():
            self.assertIn('"quick_fixes"', text)

    def test_pins_fail_without_their_clause(self):
        cases = [("executor", PROBE)] + [(name, needles) for name in self.prompts
                                         for needles in (QUICK_FIX, REMNANT, CODE_EDIT, CONFIRMATION)]
        for name, needles in cases:
            text = self.prompts[name]
            sentence = self.assertOneSentence(text, needles)
            self.assertEqual(hits(text.replace(sentence, ""), needles), [], f"{name}: {needles}")


if __name__ == "__main__":
    unittest.main()
