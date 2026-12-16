"""Pins the shared Remnants rule in agents/core/_shared.md (METHOD-1)."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hygiene  # noqa: E402
import masflow  # noqa: E402
from tests.test_prompts import workspace  # noqa: E402

HEADING = "### Remnants (binding)"
SPLIT = re.compile(r"(?<=[.;])\s+")


def shared_text() -> str:
    return (masflow.CORE_DIR / "_shared.md").read_text(encoding="utf-8")


def remnants_section(text: str) -> str:
    start = text.index(HEADING)
    end = text.find("\n### ", start + len(HEADING))
    return text[start:] if end == -1 else text[start:end]


def sentences_with(text: str, *needles: str) -> list[str]:
    sentences = [s for line in text.splitlines() for s in SPLIT.split(line) if s.strip()]
    return [s for s in sentences if all(n in s for n in needles)]


class SharedRuleTest(unittest.TestCase):
    def setUp(self):
        self.section = remnants_section(shared_text())

    def test_shared_has_exactly_one_remnants_rule(self):
        self.assertEqual(shared_text().count(HEADING), 1)
        for needle in ("`sev:`", "`blocker`", "`high`", "`med`", "`low`", "`info`", "`deuda:`", "`plan.md`",
                       "board followup", "`data.proposed_ideas`"):
            self.assertIn(needle, self.section)

    def test_follow_up_story_gets_no_followups_card(self):
        self.assertTrue(sentences_with(self.section, "follow-up", "cleanup", "-FOLLOWUPS", "never"))

    def test_missing_sev_fails_closed_at_gate(self):
        self.assertTrue(sentences_with(self.section, "`sev:`", "`blocker`", "missing"))
        med = sentences_with(self.section, "`med`", "missing")
        self.assertTrue(med)
        for sentence in med:
            self.assertIn("Phase 6", sentence)

    def test_human_accepted_risk_needs_a_log_line(self):
        self.assertTrue(sentences_with(self.section, "accepted", "only when", "Execution Log", "`human`", "otherwise", "`sev:`"))

    def test_security_remnants_floor_and_escalation(self):
        self.assertTrue(sentences_with(self.section, "security remnant", "at least", "`med`", "`deuda:`", "never"))
        self.assertTrue(sentences_with(self.section, "`needs_human`", "never a remnant"))
        self.assertTrue(sentences_with(self.section, "security", "floor", "exact risk", "`human`", "otherwise"))

    def test_inherited_note_is_a_summary(self):
        self.assertTrue(sentences_with(self.section, "one-line", "verbatim", "code"))

    def test_closure_words_track_hygiene(self):
        group = re.search(r"\((.*)\)", hygiene._CLOSURE.pattern).group(1)
        alternatives = group.split("|")
        self.assertGreaterEqual(len(alternatives), 6)
        closing = [s for s in sentences_with(self.section) if hygiene._CLOSURE.search(s)]
        self.assertEqual(len(closing), 1)
        for alternative in alternatives:
            self.assertTrue(re.search(alternative, closing[0], re.I), alternative)

    def test_every_rendered_agent_has_the_rule_once(self):
        packs = sorted(p.name for p in masflow.PACKS_DIR.iterdir() if p.is_dir())
        ws = workspace(packs, ["claude-code"])
        agents = masflow.resolve_agents(ws)
        values = masflow.placeholder_values(ws, agents)
        self.assertTrue(any(a.is_orchestrator for a in agents.values()))
        for agent in agents.values():
            adapter = (masflow.CLAUDE_ORCHESTRATOR_ADAPTER if agent.is_orchestrator
                       else masflow.CLAUDE_AGENT_ADAPTER.format(shell=""))
            text = masflow.full_prompt(agent, values, adapter)
            self.assertEqual(text.count(HEADING), 1, agent.name)

    def test_board_row_routes_remnants_by_the_rule(self):
        row = next(line for line in shared_text().splitlines() if line.startswith("| `board.md`"))
        self.assertNotIn("planner/documenter add to Inbox", row)
        self.assertIn("Remnants", row)


def core_text(name: str) -> str:
    return (masflow.CORE_DIR / name).read_text(encoding="utf-8")


class RoleRoutingTest(unittest.TestCase):
    def setUp(self):
        self.planner = core_text("planner.md")
        self.documenter = core_text("documenter.md")
        self.phase6 = self.documenter[self.documenter.index("## PHASE 6"):self.documenter.index("## MODE `map`")]
        self.result = self.documenter[self.documenter.index("## RESULT `data`"):]

    def test_planner_proposes_ideas_without_cards(self):
        self.assertIn('"proposed_ideas"', self.planner)
        self.assertTrue(sentences_with(self.planner, "`data.proposed_ideas`", "out-of-scope"))
        self.assertTrue(sentences_with(self.planner, "write no card", "Human decides", "Remnants rule"))
        self.assertNotIn("[IDEA-<n>]", self.planner)

    def test_documenter_routes_remnants_by_the_rule(self):
        self.assertTrue(sentences_with(self.phase6, "Route every remnant", "Remnants rule"))
        self.assertNotIn("as **Inbox** cards linked to their capability", self.documenter)

    def test_follow_up_story_sets_no_followup(self):
        self.assertTrue(sentences_with(self.phase6, "follow-up", "`data.followup`", "no"))

    def test_documenter_writes_debt_to_the_capability(self):
        step2 = next(line for line in self.phase6.splitlines() if "`{{PRODUCT_MAP}}`" in line)
        self.assertIn("`deuda:`", step2)

    def test_documenter_reports_followup_instead_of_writing_cards(self):
        for needle in ('"followup"', '"cap"', '"remnants"'):
            self.assertIn(needle, self.result)
        self.assertTrue(sentences_with(self.phase6, "`data.followup`", "orchestrator"))

    def test_documenter_never_changes_sev(self):
        self.assertTrue(sentences_with(self.phase6, "Never change", "`sev:`"))

    def test_security_remnants_not_below_med(self):
        self.assertTrue(sentences_with(self.phase6, "security", "`med`", "never"))

    def test_followup_text_is_plain(self):
        self.assertTrue(sentences_with(self.phase6, "one plain line", "quotes", "backticks"))

    def test_orchestrator_passes_followup_sev(self):
        orchestrator = core_text("orchestrator.md")
        self.assertTrue(sentences_with(orchestrator, "board followup", "--sev"))

    def test_documenter_followup_carries_sev(self):
        self.assertIn('"sev": "high|med"', self.result)
        self.assertTrue(sentences_with(self.phase6, "`data.followup`", "sev"))


ROUTING_NEEDLES = (
    "else on the next card of the `plan.md` queue",
    "`info` goes to `history.md` or `lessons.md` only",
)
POINTER_ROLES = ("planner", "documenter", "guard", "security", "orchestrator")
SEV_VALUES = re.compile(r"sev:`?\s*((?:`?\w+`?\|)+`?\w+`?)")


def sev_values(text: str) -> set[str]:
    values = set()
    for match in SEV_VALUES.finditer(text):
        values.update(v.strip("`") for v in match.group(1).split("|"))
    return values


def repo_text(relative: str) -> str:
    return (masflow.MASFLOW_DIR / relative).read_text(encoding="utf-8")


class PointerTest(unittest.TestCase):
    def test_role_prompts_point_without_restating(self):
        packs = sorted(p.name for p in masflow.PACKS_DIR.iterdir() if p.is_dir())
        ws = workspace(packs, ["claude-code"])
        agents = masflow.resolve_agents(ws)
        values = masflow.placeholder_values(ws, agents)
        for role in POINTER_ROLES:
            source = core_text(f"{role}.md")
            self.assertIn("Remnants rule", source, role)
            for needle in ROUTING_NEEDLES:
                self.assertNotIn(needle, source, role)
            agent = agents[role]
            adapter = (masflow.CLAUDE_ORCHESTRATOR_ADAPTER if agent.is_orchestrator
                       else masflow.CLAUDE_AGENT_ADAPTER.format(shell=""))
            rendered = masflow.full_prompt(agent, values, adapter)
            for needle in ROUTING_NEEDLES:
                expected = 0 if role == "orchestrator" and needle == ROUTING_NEEDLES[1] else 1
                self.assertEqual(rendered.count(needle), expected, f"{role}: {needle}")

    def test_docs_use_the_same_sev_values(self):
        expected = {"blocker", "high", "med", "low", "info"}
        line = next(l for l in remnants_section(shared_text()).splitlines() if l.startswith("`sev:` is set"))
        shared = set(re.findall(r"`(\w+)`", re.sub(r"\([^)]*\)", "", line)))
        self.assertEqual(shared, expected)
        self.assertEqual(sev_values(repo_text("templates/board.md")), shared)
        self.assertEqual(sev_values(repo_text("docs/protocol.md")), shared)

    def test_role_docs_drop_free_followup_cards(self):
        for name in ("docs/roles.md", "docs/workflow.md"):
            text = repo_text(name)
            self.assertIn("Remnants", text, name)
            self.assertNotIn("follow-ups to the **Inbox**", text, name)
            self.assertNotIn("follow-up cards", text, name)

    def test_role_docs_drop_old_gate_severities(self):
        for name in ("docs/roles.md", "docs/workflow.md"):
            for line in repo_text(name).splitlines():
                if "researcher" in line.lower():
                    continue
                for old in ("`critical`", "`warning`", "critical finding", "Critical finding"):
                    self.assertNotIn(old, line, f"{name}: {line}")
        self.assertIn("`sev: blocker` finding", repo_text("docs/workflow.md"))


if __name__ == "__main__":
    unittest.main()
