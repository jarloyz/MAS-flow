"""The board and product-map templates and the protocol page state the remnant flow (METHOD-1)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402

SEVERITIES = ("blocker", "high", "med", "low", "info")


class RemnantDocsTest(unittest.TestCase):
    def _protocol(self) -> str:
        return (masflow.MASFLOW_DIR / "docs" / "protocol.md").read_text(encoding="utf-8")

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
