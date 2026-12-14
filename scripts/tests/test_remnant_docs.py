"""The board and product-map templates and the protocol page state the remnant flow (METHOD-1)."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402

SEVERITIES = ("blocker", "high", "med", "low", "info")


class RemnantDocsTest(unittest.TestCase):
    def _protocol(self) -> str:
        return (masflow.MASFLOW_DIR / "docs" / "protocol.md").read_text(encoding="utf-8")

    def _workflow(self) -> str:
        return (masflow.MASFLOW_DIR / "docs" / "workflow.md").read_text(encoding="utf-8")

    def _docs(self) -> dict[str, str]:
        return {"protocol.md": self._protocol(), "workflow.md": self._workflow()}

    @staticmethod
    def _sentences(text: str) -> list[str]:
        return [s for line in text.splitlines() for s in re.split(r"(?<=\.)\s+", line)]

    def test_docs_state_tiered_gates(self):
        tiers = (("Slice self-check", "related-tests"), ("Slice checks", "tests.full_per_slice"),
                 ("Slice audit", "guard `code_audit` only on high-risk slices"),
                 ("Story close", "security, guard and tester in parallel"), ("Verify", "daily"))
        for name, text in self._docs().items():
            for tier, token in tiers:
                self.assertTrue(any(tier in line and token in line for line in text.splitlines()), f"{name}: {tier}")

    def test_docs_state_security_slice(self):
        for name, text in self._docs().items():
            self.assertTrue(any("`[security]`" in s and "`Risk: high`" in s for s in self._sentences(text)), name)

    def test_docs_state_plan_review_stop_rule(self):
        for name, text in self._docs().items():
            self.assertTrue(any("no architect round" in s and "only while a `blocker` remains" in s
                                for s in re.split(r"(?<=\.)\s+", text.replace("\n", " "))), name)
            self.assertNotIn("goes back to the Architect once", text, name)

    def test_docs_state_remnant_routing(self):
        for name, text in self._docs().items():
            sentences = self._sentences(text)
            self.assertTrue(any("fixed in the story" in s and "`high`" in s and "`med`" in s for s in sentences), name)
            self.assertTrue(any("at least as `med`" in s and "security" in s for s in sentences), name)
            for severity in SEVERITIES:
                self.assertIn(f"`{severity}`", text, f"{name}: {severity}")

    def test_board_template_states_remnant_flow(self):
        template = (masflow.TEMPLATES_DIR / "board.md").read_text(encoding="utf-8")
        for needle in (*SEVERITIES, "deuda:", "plan.md", "board followup"):
            self.assertIn(needle, template)
        self.assertNotIn("planner/documenter add to Inbox", template)

    def test_product_map_template_has_debt_list(self):
        text = (masflow.TEMPLATES_DIR / "product_map.md").read_text(encoding="utf-8")
        start = text.index("<!-- Capability template:")
        block = text[start:text.index("-->", start)]
        self.assertIn("deuda:", block)
        self.assertIn("sev:", block)

    def test_protocol_states_remnants(self):
        protocol = self._protocol()
        for needle in (*SEVERITIES, "deuda:", "plan.md"):
            self.assertIn(needle, protocol)
        row = next(line for line in protocol.splitlines() if line.startswith("| `board.md`"))
        self.assertNotIn("planner/documenter add", row)

    def test_protocol_drops_old_gate_severities(self):
        for line in self._protocol().splitlines():
            if "researcher" in line:
                continue
            for old in ("`critical`", "`warning`", "critical finding"):
                self.assertNotIn(old, line)

    def test_inherited_routing_excludes_blocker(self):
        template = (masflow.TEMPLATES_DIR / "board.md").read_text(encoding="utf-8")
        for text in (self._protocol(), template):
            routing = [s for line in text.splitlines() for s in line.replace("Routing:", ";").split(";") if "are inherited" in s]
            self.assertTrue(routing)
            for sentence in routing:
                self.assertNotIn("`blocker`", sentence)
                self.assertIn("`high`", sentence)
                self.assertIn("`med`", sentence)


if __name__ == "__main__":
    unittest.main()
