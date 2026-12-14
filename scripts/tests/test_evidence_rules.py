"""Pins for the evidence rules (METHOD-4): standard by default, threat model on standard security changes, principle 8.

Literal strings only: no network, no URL fetching. Each pin has a deletion proof (R3).
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
from tests.test_prompts import workspace  # noqa: E402

SENTENCE_SPLIT = re.compile(r"(?<=[.;])\s+")
ROOT = Path(masflow.__file__).resolve().parents[1]

FAGAN = "https://www.ida.liu.se/~TDDC90/labs/lab-papers/fagan76.pdf"
BOSSAVIT = "https://leanpub.com/leprechauns/read"

DEFAULT_RULE = ("`standard` is the default track", "choose `full` only when `track_reason` names the concrete `standard` criterion that fails")
FAILING = ("A migration, new middleware or a security-sensitive design change", "new authentication or authorization model, tenant scoping", "fails it")
ANY_CRITERION = ("If ANY criterion of a lower track fails, use the higher one.",)
FROZEN = "`standard` stories run `threat_model` too when the plan touches a security surface"
ORCH_CLAUSE = (FROZEN, "the `[security]` slice list")
ORCH_ROW = ("| `standard` |", "`threat_model` if `[security]`")
PROTO_DEFAULT = ("`standard` is the default track", "names the concrete `standard` criterion that fails")
PROTO_FAILING = ("A migration, new middleware or a security-sensitive design change", "tenant scoping", "fails it")
PROTO_SECURITY = ("A `standard` story whose plan touches the `[security]` surface", "also runs `threat_model`")
PROTO_CONTROLS = ("the orchestrator writes the threat-model required controls into the slice spec and §3", "re-runs `threat_model` on that change", "same `med`/`high` → Human rule")
WORKFLOW_DEFAULT = ("the default", "`full` only when `track_reason` names the `standard` criterion that fails", "new middleware", "security-sensitive design change")
WORKFLOW_SECURITY = ("A `standard` story has no design phase", "also runs `threat_model`", "required controls", "re-runs it")
GATE_STATEMENT = "**Plan review** (guard) and **threat model** (security), in parallel"
GATE_EXTENT = "`full` track and `standard` when the `[security]` surface is touched"
PRINCIPLE_8 = ("### 8. Evidence Decides",)
P8_CLAUSES = (
    ("Evidence decides, not intuition",),
    ("if after 5 stories the metric has not improved, the change is reverted",),
    ("the measured problem it solves, the product workspace where it appeared and the metric that judges it",),
    ("except security remnants of `sev: med` or higher",),
    ("never overrides the shared protocol", "Remnants rule"),
    ("Reverting a security or guardrail control is always a Human decision",),
    ("cites its evidence or is declared a hypothesis",),
    ("No card about MAS-Flow is added unless it comes from a measured problem",),
)
P1_TO_7_BODY = (
    ("it never decides in the Human's place",),
    ("keeping context **small and on disk**",),
    ("It changes only with the Human's approval",),
    ("Stack knowledge lives in packs and project agents",),
    ("Whatever can be computed is a command",),
    ("An agent cannot audit its own work",),
    ("Gates, budgets and models are changed because the numbers say so",),
)
PRINCIPLE_9 = "### 9. Prove the Whole"
PRINCIPLE_10 = "### 10. Execution over Opinion"
P9_CLAUSES = (
    ("is a hypothesis until it is compared with a single agent at an equal budget", "docs/evidence.md section 1"),
    ("A vs C experiment",),
    ("see [docs/evidence.md](docs/evidence.md) section 4",),
)
P10_CLAUSES = (
    ("Review design before code", "with a reviewer on a different model"),
    ("Verify code by execution",),
    ("Same-model reading after code pays least", "[docs/evidence.md](docs/evidence.md)"),
    ("Product time counts over pipeline time",),
    ("This principle removes no gate", "a security or guardrail control is reverted only by the Human"),
)
EVIDENCE_TABLE_ROWS = (
    ("| Pipeline of about 10 LLM roles for code | No evidence",),
    ("| Guard `code_audit` on high-risk slices | Kept on high-risk slices",),
    ("| Security `threat_model` | Supported",),
    ("| Guard `plan_review` | Supported in product", "46% (79)"),
    ("| Security `story_audit` | Lowest yield", "a hypothesis to test as a holdout in the pilot", "2% (85)", "0% (31)"),
    ("## 3b Product-workspace evidence",),
    ("MASFlow frente a la evidencia.md", "Evidencia de los workspaces de producto"),
    ("Product `code_audit` catches were logic defects", "not tests that cannot fail"),
)
TABLE_3B_ROWS = (
    ("| guard `plan_review` | 46% (79) | 13% (31) | 8% (26) |",),
    ("| security `story_audit` | 2% (85) | 0% (31) | 8% (24) |",),
    ("| guard `code_audit` | 4% (202) | 6% (87) | 6% (62) |",),
)
EXCEPTION_SENTENCE = ("so the 8% of masflow-dev was the exception",)
AC5_VERDICTS = (
    ("| Security `story_audit` | Lowest yield, a hypothesis to test as a holdout in the pilot",),
    ("| Guard `code_audit` on high-risk slices | Kept on high-risk slices",),
)
GATE_CHANGE_PHRASES = ("gate removed", "gate disabled", "no longer runs", "gate is removed", "gate is disabled", "removes the gate", "disables the gate")
EVIDENCE_SOURCES = (
    ("Fagan 1976", "https://www.ida.liu.se/~TDDC90/labs/lab-papers/fagan76.pdf"),
    ("Agentless:", "https://arxiv.org/abs/2407.01489"),
    ("Anthropic, multi-agent research system:", "https://www.anthropic.com/engineering/multi-agent-research-system"),
    ("Own measurements (local, not external evidence):",),
)
ERRATUM_HEADER = "## 3. code_audit erratum"
ERRATUM_CLAUSES = (
    ("`0/46` rejected", "2 returns to the executor"),
    ("`3 of 50` runs changed the slice result",),
    ("reconciled from `events.jsonl`",),
    ("There are 62 rows in total", "0 of them with status `rejected`"),
    ("Through METHOD-4b there are 49 rows and 6 explicit returns to the executor", "all with status `warnings`"),
    ("the run window differs", "counted by status only"),
    ("mutation-shaped is withdrawn",),
)
UNVERIFIED_MARKERS = (
    ("2018 (figures via secondary summary, unverified)",),
    ("TDD for code generation", "figures from memory, unverified"),
    ("Huang et al., self-correction", "unverified"),
)
README_PINS = (
    ("`standard` is the default track",),
    ("`full` is chosen only when a named `standard` criterion fails",),
    ("A project can opt in to running its full suite on every slice", "`tests.full_per_slice`", "default false"),
    ("The `VERSION` file holds the release number", "`CHANGELOG.md`"),
)
CLAUDE_VERSION_PINS = (
    ("For a clone", "`git -C MAS-Flow describe --tags`"),
    ("For a copy", "`cat MAS-Flow/VERSION`"),
)
CHANGELOG_ENTRIES = (
    ("- METHOD-4:",), ("- METHOD-4b:", "one shared list of security surfaces"), ("- METHOD-5:",), ("- METHOD-6:",), ("- METHOD-7:", "product-workspace evidence"),
    ("- Full suite per slice, opt-in", "`tests.full_per_slice`"),
)
SECURITY_SLICE = ("**Security slice:**",)
TRIGGER_NEEDLES = ("`standard` story whose plan touches a security surface", "Security slice")
CANONICAL_PHRASES = (
    "tenant data", "external input", "LLM prompts", "payments", "webhooks", "file upload", "outbound HTTP",
    "secrets", "dependencies", "deploy or CI", "authentication", "authorization",
)
CANONICAL_TERMS = ("tenant data", "external input", "LLM prompts", "payments", "webhooks", "file upload", "outbound HTTP",
                   "secrets", "dependencies", "deploy", "CI", "authentication", "authorization")


def sentences(text: str) -> list[str]:
    return [s for line in text.splitlines() for s in SENTENCE_SPLIT.split(line) if s.strip()]


def find(text: str, needles: tuple[str, ...]) -> list[str]:
    """The sentences of `text` that hold every needle."""
    return [s for s in sentences(text) if all(n in s for n in needles)]


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class EvidenceRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ws = workspace([], ["claude-code"])
        agents = masflow.resolve_agents(ws)
        values = masflow.placeholder_values(ws, agents)
        adapter = masflow.CLAUDE_AGENT_ADAPTER.format(shell="")
        cls.prompts = {name: masflow.full_prompt(agents[name], values, adapter) for name in ("planner", "orchestrator", "security")}
        cls.docs = {rel: read(rel) for rel in (
            "docs/protocol.md", "docs/workflow.md", "docs/claude_code.md", "MANIFESTO.md",
            "README.md", "docs/evidence.md", "VERSION", "CHANGELOG.md")}

    def assertPinned(self, text: str, needles: tuple[str, ...], label: str) -> None:
        hits = find(text, needles)
        self.assertEqual(len(hits), 1, f"{label}: {needles}")
        self.assertEqual(find(text.replace(hits[0], ""), needles), [], f"{label}: deletion proof")

    def test_ac1_planner_defaults_to_standard_and_names_failing_criterion(self):
        text = self.prompts["planner"]
        self.assertPinned(text, DEFAULT_RULE, "default rule")
        self.assertPinned(text, FAILING, "failing criteria")
        self.assertPinned(text, ANY_CRITERION, "any criterion")

    def test_ac2_orchestrator_standard_threat_model_names_security_list(self):
        text = self.prompts["orchestrator"]
        self.assertEqual(text.count(FROZEN), 1)
        phase_rows = [line for line in text.splitlines() if line.startswith("| 3 |")]
        self.assertEqual(len(phase_rows), 1)
        self.assertEqual(len(find(phase_rows[0], ORCH_CLAUSE)), 1)
        self.assertNotIn("the `[security]` slice list", phase_rows[0].replace(ORCH_CLAUSE[1], ""))

    def test_ac3_orchestrator_standard_row_shows_conditional_threat_model(self):
        rows = [line for line in self.prompts["orchestrator"].splitlines() if line.startswith("| `standard` |")]
        self.assertEqual(len(rows), 1)
        for needle in ORCH_ROW:
            self.assertIn(needle, rows[0])
        self.assertNotIn(ORCH_ROW[1], rows[0].replace(ORCH_ROW[1], ""))

    def test_ac4_protocol_states_default_and_security_rules(self):
        text = self.docs["docs/protocol.md"]
        self.assertPinned(text, PROTO_DEFAULT, "protocol default")
        self.assertPinned(text, PROTO_FAILING, "protocol failing criteria")
        self.assertPinned(text, PROTO_SECURITY, "protocol security")
        self.assertPinned(text, PROTO_CONTROLS, "protocol required controls")

    def test_ac4_workflow_states_default_and_security_rules(self):
        text = self.docs["docs/workflow.md"]
        self.assertPinned(text, WORKFLOW_DEFAULT, "workflow default")
        self.assertPinned(text, WORKFLOW_SECURITY, "workflow security")

    def test_ac5_principle_8_clauses(self):
        text = self.docs["MANIFESTO.md"]
        self.assertEqual(text.count(PRINCIPLE_8[0]), 1)
        self.assertEqual(text.count(PRINCIPLE_9), 1)
        self.assertEqual(text.count(PRINCIPLE_10), 1)
        self.assertLess(text.index(PRINCIPLE_8[0]), text.index(PRINCIPLE_9))
        self.assertLess(text.index(PRINCIPLE_9), text.index(PRINCIPLE_10))
        body = text.split(PRINCIPLE_8[0], 1)[1].split(PRINCIPLE_9, 1)[0]
        self.assertNotIn("Prove the Whole", body)
        self.assertGreater(text.index(PRINCIPLE_8[0]), text.index("### 7."))
        for needles in P8_CLAUSES:
            self.assertPinned(body, needles, "principle 8")

    def test_method6_principles_9_and_10_cite_evidence_or_declare_hypothesis(self):
        text = self.docs["MANIFESTO.md"]
        body9 = text.split(PRINCIPLE_9, 1)[1].split(PRINCIPLE_10, 1)[0]
        body10 = text.split(PRINCIPLE_10, 1)[1]
        self.assertTrue(body9.strip())
        self.assertTrue(body10.strip())
        for needles in P9_CLAUSES:
            self.assertPinned(body9, needles, "principle 9")
        for needles in P10_CLAUSES:
            self.assertPinned(body10, needles, "principle 10")
        self.assertNotIn("Product time counts", body9)

    def test_method6_manifesto_headings_once_in_order_and_principles_1_to_7_bodies_pinned(self):
        text = self.docs["MANIFESTO.md"]
        positions = []
        for n in range(1, 11):
            found = list(re.finditer(rf"^### {n}\. ", text, re.M))
            self.assertEqual(len(found), 1, f"principle {n}")
            positions.append(found[0].start())
        self.assertEqual(positions, sorted(positions))
        for n, needles in enumerate(P1_TO_7_BODY, start=1):
            body = text[positions[n - 1]:positions[n]]
            self.assertPinned(body, needles, f"principle {n} body")

    def test_method6_evidence_doc_table_sources_erratum_and_unverified_markers(self):
        text = self.docs["docs/evidence.md"]
        self.assertTrue(text.strip())
        for needles in EVIDENCE_TABLE_ROWS + EVIDENCE_SOURCES + ERRATUM_CLAUSES + UNVERIFIED_MARKERS:
            self.assertPinned(text, needles, "evidence")
        self.assertEqual(text.count(ERRATUM_HEADER), 1)
        erratum = text.split(ERRATUM_HEADER, 1)[1].split("\n## ", 1)[0]
        self.assertIn("`0/46`", erratum)
        self.assertIn("`3 of 50`", erratum)
        self.assertNotIn("asserts neither figure", text)
        self.assertNotIn("The discrepancy is unverified", text)
        self.assertNotIn("useful findings are mutation-shaped (\"this test cannot fail\")", text)
        self.assertEqual(text.count("mutation-shaped"), 1)
        self.assertEqual(find(erratum.replace("62 rows in total", ""), ERRATUM_CLAUSES[3]), [])

    def test_method7_3b_table_rows_and_exception_sentence_are_pinned(self):
        text = self.docs["docs/evidence.md"]
        for needles in TABLE_3B_ROWS + (EXCEPTION_SENTENCE,):
            self.assertPinned(text, needles, "3b table")
        self.assertNotIn("5% of masflow-dev", text)

    def test_method7_ac5_no_gate_change_is_announced(self):
        evidence = self.docs["docs/evidence.md"]
        for needles in AC5_VERDICTS:
            self.assertPinned(evidence, needles, "ac5 verdict")
        for rel in ("docs/evidence.md", "MANIFESTO.md"):
            lowered = self.docs[rel].lower()
            for phrase in GATE_CHANGE_PHRASES:
                self.assertNotIn(phrase, lowered, f"{rel}: {phrase}")

    def test_method6_readme_states_default_track_and_full_suite_opt_in(self):
        for needles in README_PINS:
            self.assertPinned(self.docs["README.md"], needles, "README")

    def test_method6_claude_code_doc_states_version_check(self):
        for needles in CLAUDE_VERSION_PINS:
            self.assertPinned(self.docs["docs/claude_code.md"], needles, "claude_code")

    def test_method6_version_file_and_changelog_entry(self):
        self.assertEqual(self.docs["VERSION"], "0.9.0\n")
        text = self.docs["CHANGELOG.md"]
        self.assertEqual(len(re.findall(r"^## 0\.9\.0$", text, re.M)), 1)
        entry = text.split("## 0.9.0", 1)[1]
        for needles in CHANGELOG_ENTRIES:
            self.assertPinned(entry, needles, "changelog")

    def test_ac6_citations_present_and_cheapest_claim_removed(self):
        for rel in ("MANIFESTO.md", "docs/protocol.md"):
            self.assertIn(FAGAN, self.docs[rel], rel)
            self.assertIn(BOSSAVIT, self.docs[rel], rel)
        for rel in ("MANIFESTO.md", "docs/protocol.md", "docs/claude_code.md"):
            self.assertNotIn("cheapest", self.docs[rel], rel)

    def test_ac6_protocol_gate_statement_stays_and_extends_to_standard(self):
        text = self.docs["docs/protocol.md"]
        self.assertEqual(len(find(text, (GATE_STATEMENT, GATE_EXTENT))), 1)
        self.assertEqual(find(text.replace(GATE_EXTENT, "`full` track"), (GATE_STATEMENT, GATE_EXTENT)), [])

    def test_ac7_pins_fail_without_their_clause(self):
        text = self.prompts["orchestrator"]
        self.assertEqual(find(text.replace(ORCH_CLAUSE[1], ""), ORCH_CLAUSE), [])
        self.assertEqual(find(self.prompts["planner"].replace(DEFAULT_RULE[0], ""), DEFAULT_RULE), [])

    def test_security_surface_list_has_one_canonical_home(self):
        text = self.prompts["security"]
        clause = find(text, SECURITY_SLICE)
        self.assertEqual(len(clause), 1, "one Security slice sentence")
        for term in ("payments", "webhooks", "file upload", "deploy"):
            self.assertPinned(text, SECURITY_SLICE + (term,), f"canonical term {term}")
        for phrase in CANONICAL_PHRASES:
            self.assertIn(phrase, clause[0], f"full phrase {phrase}")

    def test_security_trigger_points_at_the_slice_rule(self):
        text = self.prompts["security"]
        self.assertPinned(text, TRIGGER_NEEDLES, "threat_model trigger")
        self.assertEqual(len(find(text, SECURITY_SLICE)), 1, "pointer resolves")

    @staticmethod
    def trigger_violations(text: str) -> list[str]:
        """Checks (a) exactly one trigger sentence and (b) no '(' and no canonical term in it."""
        hits = find(text, TRIGGER_NEEDLES)
        if len(hits) != 1:
            return [f"expected one trigger sentence, found {len(hits)}"]
        problems = []
        if "(" in hits[0]:
            problems.append("parenthesis")
        problems += [f"term {t}" for t in CANONICAL_TERMS if t in hits[0]]
        return problems

    def test_security_trigger_does_not_enumerate_surfaces(self):
        text = self.prompts["security"]
        self.assertEqual(self.trigger_violations(text), [])
        hit = find(text, TRIGGER_NEEDLES)[0]
        regressed = text.replace(hit, hit.rstrip(".") + " (authentication, payments, webhooks).")
        self.assertNotEqual(self.trigger_violations(regressed), [], "parenthesised enumeration")
        plain = text.replace(hit, hit.rstrip(".") + ", such as payments and webhooks.")
        self.assertIn("term payments", self.trigger_violations(plain), "unparenthesised enumeration")


SPEC_CONTRACT = ("slice spec", "contract", "refusals", "invariants", "each AC")
SPEC_NO_CODE = ("no implementation code", "step-by-step prose")
PLAN_BUDGET_KB = 40
PLAN_BUDGET = ("§3", "all slice specs", f"{PLAN_BUDGET_KB} KB")
PLAN_BUDGET_CAP_KB = 48


class SpecShapeAndPlanBudgetTest(unittest.TestCase):
    """METHOD-5: the architect spec shape and the total plan budget are pinned in the rendered prompt."""

    @classmethod
    def setUpClass(cls):
        ws = workspace([], ["claude-code"])
        agents = masflow.resolve_agents(ws)
        values = masflow.placeholder_values(ws, agents)
        adapter = masflow.CLAUDE_AGENT_ADAPTER.format(shell="")
        cls.architect = masflow.full_prompt(agents["architect"], values, adapter)

    def assertPinned(self, text: str, needles: tuple[str, ...], label: str) -> None:
        hits = find(text, needles)
        self.assertEqual(len(hits), 1, f"{label}: {needles}")
        self.assertEqual(find(text.replace(hits[0], ""), needles), [], f"{label}: deletion proof")

    def test_ac1_spec_is_a_contract_with_ac_to_test_list(self):
        self.assertPinned(self.architect, SPEC_CONTRACT, "contract sentence")

    def test_ac1_spec_holds_no_code_and_no_step_by_step_prose(self):
        self.assertPinned(self.architect, SPEC_NO_CODE, "no-code sentence")

    def test_ac2_total_plan_budget_is_stated_in_literal_kb(self):
        self.assertLessEqual(PLAN_BUDGET_KB, PLAN_BUDGET_CAP_KB)
        self.assertPinned(self.architect, PLAN_BUDGET, "total plan budget")

    def test_ac4_deleting_each_sentence_fails_its_pin(self):
        for needles in (SPEC_CONTRACT, SPEC_NO_CODE, PLAN_BUDGET):
            hit = find(self.architect, needles)[0]
            self.assertEqual(find(self.architect.replace(hit, ""), needles), [], needles)


if __name__ == "__main__":
    unittest.main()
