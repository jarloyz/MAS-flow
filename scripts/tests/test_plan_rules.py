"""Pins for the planning rules in the architect and planner prompts (METHOD-2): each pin is one sentence."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
from tests.test_prompts import workspace  # noqa: E402

SENTENCE_SPLIT = re.compile(r"(?<=[.;])\s+")


def sentences(text: str) -> list[str]:
    return [s for line in text.splitlines() for s in SENTENCE_SPLIT.split(line) if s.strip()]


def find(text: str, needles: tuple[str, ...]) -> list[str]:
    """The sentences of `text` that hold every needle."""
    return [s for s in sentences(text) if all(n in s for n in needles)]


SECURITY_TAG = ("[security]", "Security slice", "code_audit")
PROBE_TEST = ("probe test", "library or runtime behaviour", "fails when it is absent", "writes and runs first")
CANDIDATES = ("candidates", "board note", "never as a new card")


class PlanRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ws = workspace([], ["claude-code"])
        agents = masflow.resolve_agents(ws)
        values = masflow.placeholder_values(ws, agents)
        adapter = masflow.CLAUDE_AGENT_ADAPTER.format(shell="")
        cls.agents = agents
        cls.prompts = {name: masflow.full_prompt(agents[name], values, adapter)
                       for name in ("architect", "planner", "terminal_executor")}

    def test_architect_tags_security_slices(self):
        self.assertEqual(len(find(self.prompts["architect"], SECURITY_TAG)), 1)

    def test_architect_names_probe_test(self):
        self.assertEqual(len(find(self.prompts["architect"], PROBE_TEST)), 1)
        self.assertIn("**Probe test:**", self.prompts["architect"])
        self.assertEqual(len(find(self.prompts["architect"], ("**Probe test:** <test name>",))), 1)

    def test_planner_adds_followup_to_candidate_card(self):
        self.assertEqual(len(find(self.prompts["planner"], CANDIDATES)), 1)

    def test_terminal_executor_unchanged(self):
        agent = self.agents["terminal_executor"]
        self.assertEqual(agent.meta.get("tools"), ["read", "shell"])
        self.assertNotIn("probe", agent.body.lower())

    def test_pins_fail_without_their_clause(self):
        # R3: each pin must go red when its sentence is deleted
        cases = (("architect", SECURITY_TAG), ("architect", PROBE_TEST), ("planner", CANDIDATES))
        for name, needles in cases:
            text = self.prompts[name]
            hits = find(text, needles)
            self.assertEqual(len(hits), 1, f"{name}: {needles}")
            self.assertEqual(find(text.replace(hits[0], ""), needles), [], f"{name}: {needles}")


if __name__ == "__main__":
    unittest.main()
