"""Pins the split-document rules: documenter clauses (D1-D8) and the shared reading rule (S1-S4)."""
from __future__ import annotations

import json
import unittest

import masflow
from tests.test_documenter_rules import DOCUMENTER, SHARED, matching
from tests.test_pipeline import CliCase

HEADING = "MAS-FLOW SHARED PROTOCOL"
MARKER = "<!-- masflow:index v1 -->"

D = {
    "D1": ("Write each rule or entry", "area whose `covers` matches"),
    "D2": ("Text about no files", "stays in the index"),
    "D3": ("several areas match", "once", "covering most of its files", "first listed", "one-line pointer"),
    "D4a": ("no area matches", "never force", "unrelated area"),
    "D4b": ("In the maps", "Format section", "area-files.md", "create an area", "in the same run"),
    "D4c": ("In `core_architecture.md` propose", "area instead"),
    "D5": ("Before moving or shortening", "append its full text", "areas_archive/<document stem>.md", "never shorten that archive"),
    "D5b": ("story notes still follow step 7 of PHASE 6",),
    "D6": ("areas of `core_architecture.md` need Human approval", "data.core_architecture_proposal", "`needs_human`"),
    "D7": ("Never split a document", "remove the marker", "join areas", "Human's step"),
    "D8": ("re-read the index", "marker is the first line", "listed area exists", "header is valid", "`masflow.py check` must run"),
}
S3 = {
    "intro": ("first line is exactly", MARKER, "not loading the whole state directory"),
    "a": ("(a)", "read every area file it lists"),
    "b": ("(b)", "`areas/<document stem>/<name>.md`", "without opening any other listed path",
          "`<name>` has only lowercase letters, digits, `-` and `_`"),
    "c": ("(c)", "area lines", "does not start with the marker", "`needs_human`"),
    "d": ("(d)", "starts with the marker", "lists no area", "`needs_human`"),
    "e": ("(e)", "cannot be read", "never work on a partial document"),
}
LINE_54 = ("Read only what your task needs: the front matter, the sections your role names and — for slice work — "
           "your slice spec. Never load the whole state directory.")
ROLES = ("architect", "planner", "researcher", "executor", "fixer", "guard", "security", "tester", "documenter")


def rendered_prompts() -> dict[str, str]:
    config = json.loads((masflow.TEMPLATES_DIR / masflow.CONFIG_NAME).read_text(encoding="utf-8"))
    packs = sorted(p.name for p in masflow.PACKS_DIR.iterdir() if p.is_dir())
    config.update({"packs": packs, "runtimes": ["claude-code"]})
    ws = masflow.Workspace(masflow.Path("/workspace"), config)
    agents = masflow.resolve_agents(ws)
    values = masflow.placeholder_values(ws, agents)
    adapter = masflow.CLAUDE_AGENT_ADAPTER.format(shell="")
    return {
        name: masflow.full_prompt(agent, values, masflow.CLAUDE_ORCHESTRATOR_ADAPTER if agent.is_orchestrator else adapter)
        for name, agent in agents.items()
    }


class AreaRulesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.documenter = DOCUMENTER.read_text(encoding="utf-8")
        self.shared = SHARED.read_text(encoding="utf-8")

    def test_documenter_clauses_are_pinned(self) -> None:
        for name, needles in D.items():
            self.assertEqual(len(matching(self.documenter, needles)), 1, name)
            self.assertEqual(matching(self.shared, needles), [], name)
        self.assertEqual(len(matching(self.documenter, ("`<project>:<path>/**/*`",))), 1)

    def test_archive_comes_before_the_edit(self) -> None:
        (sentence,) = matching(self.documenter, D["D5"])
        self.assertTrue(sentence.lstrip("- ").startswith("Before moving or shortening"))
        self.assertLess(sentence.index("Before moving"), sentence.index("append its full text"))

    def test_every_rendered_prompt_reads_all_areas(self) -> None:
        prompts = rendered_prompts()
        for role in ROLES:
            self.assertIn(role, prompts)
        self.assertIn(HEADING, prompts["orchestrator"])
        checked = 0
        for name, text in prompts.items():
            if HEADING not in text:
                continue
            checked += 1
            for key, needles in S3.items():
                self.assertEqual(len(matching(text, needles)), 1, f"{name}: {key}")
        self.assertGreaterEqual(checked, len(ROLES))
        for key in "abcde":
            others = [n for k, n in S3.items() if k != key]
            (sentence,) = matching(self.shared, S3[key])
            for needles in others:
                self.assertNotIn(sentence, matching(self.shared, needles), key)

    def test_read_all_rule_keeps_the_state_directory_rule(self) -> None:
        self.assertEqual(self.shared.count(LINE_54), 1)
        self.assertLess(self.shared.index(LINE_54), self.shared.index(MARKER))

    def test_shared_table_names_areas_and_archive(self) -> None:
        rows = {line.split("|")[1].strip(): line for line in self.shared.splitlines() if line.startswith("| `areas")}
        area = rows["`areas/<document>/<area>.md`"]
        self.assertIn("`covers`", area)
        self.assertIn("documenter; areas of `core_architecture.md` only with Human approval", area)
        archive = rows["`areas_archive/`"]
        for text in ("append-only", "history only, never read as current rules or entries", "documenter; the Human when splitting"):
            self.assertIn(text, archive)
        budget = next(line for line in self.shared.splitlines() if "`state_budgets.strict`" in line)
        for text in ("`state_budgets.index`", "`state_budgets.area`", "warning"):
            self.assertIn(text, budget)
        self.assertEqual(self.shared.count("`state_budgets.strict`"), 1)


class AreaRulesSyncTest(CliCase):
    def test_synced_documenter_has_the_clauses(self) -> None:
        self.assertEqual(self.run_cli("sync")[0], 0)
        generated = (self.root / ".claude" / "agents" / "documenter.md").read_text(encoding="utf-8")
        for name, needles in D.items():
            self.assertEqual(len(matching(generated, needles)), 1, name)


if __name__ == "__main__":
    unittest.main()
