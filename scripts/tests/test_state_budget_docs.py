"""Docs pin the state-file budgets and the lessons archive (METHOD-9)."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import statebudget  # noqa: E402

DEFAULTS = {
    "core_architecture.md": "12288",
    "product_map.md": "32768",
    "functional_map.md": "24576",
    "repository_map.md": "16384",
    "lessons.md": "16384",
    "history.md": "32768",
}


class StateBudgetDocsTest(unittest.TestCase):
    def test_shared_protocol_names_budgets_and_archive(self) -> None:
        shared = (masflow.CORE_DIR / "_shared.md").read_text(encoding="utf-8")
        rows = [line for line in shared.splitlines() if line.startswith("|") and "lessons_archive.md" in line]
        self.assertTrue(any("masflow.py" in row for row in rows))
        self.assertIn("state_budgets", shared)
        self.assertIn("state_budgets.strict", shared)
        bullet = next(line for line in shared.splitlines() if "state_budgets.strict" in line)
        self.assertIn("warning", bullet)

    def test_protocol_doc_names_budgets_and_archive(self) -> None:
        doc = (masflow.MASFLOW_DIR / "docs" / "protocol.md").read_text(encoding="utf-8")
        rows = [line for line in doc.splitlines() if line.startswith("|")]
        self.assertTrue(any("lessons_archive.md" in r and "masflow.py lessons-rotate" in r for r in rows))
        self.assertIn("state_budgets.strict", doc)
        for name, figure in DEFAULTS.items():
            self.assertTrue(any(f"`{name}` {figure}" in line for line in doc.splitlines()), name)
        self.assertEqual(DEFAULTS, {k: str(v) for k, v in statebudget.DEFAULT_STATE_BUDGETS.items()})
        self.assertIn("orchestrator or the Human runs", doc)
        self.assertIn("No allow entry exists for lessons-rotate on purpose, so the call is never pre-approved by the allow list.", doc)

    def test_doc_commands_exist(self) -> None:
        doc = (masflow.MASFLOW_DIR / "docs" / "protocol.md").read_text(encoding="utf-8")
        start = doc.index("**State-file budgets.**")
        paragraph = doc[start:doc.index("\n", start)]
        commands = set(re.findall(r"masflow\.py ([a-z][a-z-]*)", paragraph))
        self.assertIn("lessons-rotate", commands)
        parser_commands = set(re.findall(r'add_parser\("([a-z-]+)"', Path(masflow.__file__).read_text(encoding="utf-8")))
        self.assertLessEqual(commands, parser_commands)


if __name__ == "__main__":
    unittest.main()
