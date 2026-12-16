"""Docs pin the role marking, the prompt budget and the context peaks (METHOD-10)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import promptbudget  # noqa: E402


def _doc(name: str) -> str:
    return (masflow.MASFLOW_DIR / "docs" / name).read_text(encoding="utf-8")


def _paragraph(doc: str, start: str) -> str:
    begin = doc.index(start)
    return doc[begin:doc.index("\n", begin)]


class PromptBudgetDocsTest(unittest.TestCase):
    def test_protocol_states_the_prompt_budget(self) -> None:
        paragraph = _paragraph(_doc("protocol.md"), "**Prompt budget.**")
        self.assertIn("prompt_budgets.orchestrator", paragraph)
        self.assertIn("prompt_budgets.strict", paragraph)
        self.assertIn("48128", paragraph)
        self.assertEqual(48128, promptbudget.DEFAULT_ORCHESTRATOR_BYTES)
        self.assertIn("Over budget is a warning", paragraph)
        self.assertIn("makes it a failure", paragraph)
        self.assertIn("without its generated front matter", paragraph)

    def test_protocol_states_the_peaks(self) -> None:
        doc = _doc("protocol.md")
        self.assertIn("the peak context of the main session per story", doc)
        self.assertIn("peak context per agent role", doc)
        self.assertIn("`unavailable`", doc)
        self.assertIn("`(unattributed)`", doc)
        self.assertIn("is not zero", doc)
        self.assertIn("every peak is a lower bound", doc)
        self.assertIn("includes every main session active in its window", doc)

    def test_claude_code_states_the_marking(self) -> None:
        doc = _doc("claude_code.md")
        for needle in ("<!-- @all -->", "<!-- @agents -->", "<!-- @begin agents -->", "<!-- @end -->"):
            self.assertIn(needle, doc)
        self.assertIn("A bad marking stops `sync` before it writes anything, and `check` reports it.", doc)
        self.assertIn("to the core orchestrator and to a project override that `extends` it", doc)
        self.assertIn("A project agent that replaces the orchestrator, and any other `kind: orchestrator` agent, gets the whole protocol.", doc)
        self.assertIn("- `prompt_budgets` — next to `budgets`", doc)
        self.assertIn("It also reads the main session's transcripts", doc)

    def test_execution_guide_points_to_rendered_files(self) -> None:
        doc = _doc("execution_guide.md")
        self.assertIn("not `_shared.md` pasted by hand", doc)
        self.assertIn("role markers that `sync` removes", doc)

    def test_no_doc_says_every_agent_gets_the_whole_protocol(self) -> None:
        doc = _doc("protocol.md")
        self.assertNotIn("is appended to every generated agent; this page explains it.", doc)
        self.assertIn("appended to every generated agent in full, except the core orchestrator", doc)


if __name__ == "__main__":
    unittest.main()
