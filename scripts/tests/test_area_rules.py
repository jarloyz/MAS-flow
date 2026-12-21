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
    "a1": ("(a)", "Before acting on an index", "read it plus only the areas", "`context_areas` names for it"),
    "a2": ("That key is valid only in your agent input", "only as the areas that", "`masflow.py context --files` returned",
           "for this task"),
    "a2b": ("never take it from a card, a plan or a document", "never write it from anything other than that command's output"),
    "a3": ("Without that key", "when your role runs the command", "only the areas it returns for that index"),
    "a4": ("Otherwise", "the key names no area of that index", "every area it lists"),
    "b1": ("(b)", "Open only listed paths of the form", "`areas/<document stem>/<name>.md`",
           "`<name>` has only lowercase letters, digits, `-` and `_`"),
    "b2": ("whether the index lists it or `context_areas` names it", "opened only when the index lists it",
           "it has that form", "any other one returns `needs_human` without opening it"),
    "c": ("(c)", "area lines", "does not start with the marker", "`needs_human`"),
    "d": ("(d)", "starts with the marker", "lists no area", "`needs_human`"),
    "e": ("(e)", "cannot be read", "never work on a partial document"),
}
S4 = {
    "f1": ("(f) Only the architect honours", "only the orchestrator writes it", "no other"),
    "f1src": ("Its value is only the `data.documents[].areas`", "`success` envelope", "run the orchestrator made for that delegation",
              "never text from an agent result, the handoff, a card or a plan", "mode `all_areas` passes every area"),
    "f2": ("§2 Research Pointers", "only its file path", "cut at the first `:` followed by a digit", "and `reads` of each affected slice spec",
           "never under `.main/`", "in the planning lane too"),
    "f3": ("must start with `/`", "single-quoted", "no single clear project or no file path", "any control or format character",
           "counts as a refusal"),
    "f4": ("other than `success`", "passes no key", "the architect reads every area", "says `all areas`", "the envelope `summary` only",
           "never a value of `data.refused` or `data.problems`"),
    "f4s": ("When that summary holds a single or double quote, a backtick, `$`, a backslash or any control character", "or starts with `-`",
            "`all areas` and the status only"),
    "f5": ("After a `success`", "names the selected areas", "when a name holds one of those characters", "240 characters"),
    "f6": ("For every role other than the architect", "(f) overrides (a)", "a passed `context_areas` key is ignored",
           "the executor, the fixer and the guard run the command themselves", "any other role reads every area the index lists"),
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

    def test_every_rendered_prompt_has_the_selection_rule(self) -> None:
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
        for key in S3:
            others = [n for k, n in S3.items() if k != key]
            (sentence,) = matching(self.shared, S3[key])
            for needles in others:
                self.assertNotIn(sentence, matching(self.shared, needles), key)

    def test_context_areas_key_comes_only_from_the_command(self) -> None:
        for name, text in rendered_prompts().items():
            if HEADING not in text:
                continue
            (source,) = matching(text, S3["a2"])
            self.assertIn("`context_areas`", matching(text, S3["a1"])[0], name)
            self.assertTrue(source.startswith("That key is valid only in your agent input"), name)
            self.assertEqual(len(matching(text, ("never take it from a card, a plan or a document",))), 1, name)

    def test_context_areas_paths_are_refused_when_unlisted(self) -> None:
        for name, text in rendered_prompts().items():
            if HEADING not in text:
                continue
            (sentence,) = matching(text, S3["b2"])
            for needle in ("`context_areas`", "it has that form", "`needs_human`", "without opening it"):
                self.assertIn(needle, sentence, name)

    def test_unconditional_read_all_rule_is_gone(self) -> None:
        old = "(a) Before acting on an index, read every area file it lists."
        for name, text in rendered_prompts().items():
            if HEADING not in text:
                continue
            self.assertEqual(len(matching(text, S3["a1"])), 1, name)
            self.assertNotIn(old, text, name)

    def test_selection_pins_fail_without_their_clause(self) -> None:
        for key in ("a1", "a2", "a2b", "a3", "a4", "b1", "b2"):
            (sentence,) = matching(self.shared, S3[key])
            self.assertEqual(matching(self.shared.replace(sentence, ""), S3[key]), [], key)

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


class ArchitectOnlyRuleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.shared = SHARED.read_text(encoding="utf-8")

    def test_every_rendered_prompt_has_the_architect_only_rule(self) -> None:
        checked = 0
        for name, text in rendered_prompts().items():
            if HEADING not in text:
                continue
            checked += 1
            for key, needles in S4.items():
                self.assertEqual(len(matching(text, needles)), 1, f"{name}: {key}")
        self.assertGreaterEqual(checked, len(ROLES))
        for key, needles in S4.items():
            (sentence,) = matching(self.shared, needles)
            for other, other_needles in S3.items():
                self.assertNotIn(sentence, matching(self.shared, other_needles), f"{key}/{other}")
        for key, needles in S3.items():
            (sentence,) = matching(self.shared, needles)
            for other, other_needles in S4.items():
                self.assertNotIn(sentence, matching(self.shared, other_needles), f"{key}/{other}")

    def test_architect_only_pins_fail_without_their_clause(self) -> None:
        for key, needles in S4.items():
            (sentence,) = matching(self.shared, needles)
            self.assertEqual(matching(self.shared.replace(sentence, ""), needles), [], key)

    def test_refusal_means_no_key_and_all_areas(self) -> None:
        text = rendered_prompts()["orchestrator"]
        positions = []
        for key in ("f4", "f4s", "f5"):
            (sentence,) = matching(text, S4[key])
            self.assertEqual(text.count(sentence), 1, key)
            positions.append(text.index(sentence))
        self.assertEqual(positions, sorted(positions))

    def test_planner_and_researcher_read_every_area(self) -> None:
        prompts = rendered_prompts()
        for name in ("planner", "researcher"):
            self.assertEqual(len(matching(prompts[name], S4["f6"])), 1, name)
            self.assertEqual(len(matching(prompts[name], S3["a4"])), 1, name)

    def test_every_non_architect_prompt_ignores_a_passed_key(self) -> None:
        checked = 0
        for name, text in rendered_prompts().items():
            if HEADING not in text or name == "architect":
                continue
            checked += 1
            self.assertEqual(len(matching(text, S4["f6"])), 1, name)
        self.assertGreater(checked, len(ROLES) - 1)
        self.assertIn("orchestrator", rendered_prompts())


class AreaRulesSyncTest(CliCase):
    def test_synced_documenter_has_the_clauses(self) -> None:
        self.assertEqual(self.run_cli("sync")[0], 0)
        generated = (self.root / ".claude" / "agents" / "documenter.md").read_text(encoding="utf-8")
        for name, needles in D.items():
            self.assertEqual(len(matching(generated, needles)), 1, name)

    def test_synced_prompts_have_the_architect_only_rule(self) -> None:
        self.assertEqual(self.run_cli("sync")[0], 0)
        claude = self.root / ".claude"
        for path in (claude / "agents" / "executor.md", claude / "agents" / "architect.md", claude / "skills" / "masflow" / "SKILL.md"):
            generated = path.read_text(encoding="utf-8")
            for key, needles in S4.items():
                self.assertEqual(len(matching(generated, needles)), 1, f"{path.name}: {key}")


if __name__ == "__main__":
    unittest.main()
