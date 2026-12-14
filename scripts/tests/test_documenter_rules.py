"""Pins the documenter story-note rule (N1-N4) in the prompt source and in the synced output."""
from __future__ import annotations

import re
import unittest

import masflow
from tests.test_pipeline import CliCase

DOCUMENTER = masflow.MASFLOW_DIR / "agents" / "core" / "documenter.md"
SHARED = masflow.MASFLOW_DIR / "agents" / "core" / "_shared.md"

N1 = ("story notes", "`core_architecture.md`", "capability entry of `product_map.md`", "`history.md` or an ADR",
      "full text", "before anything is removed")
N2 = ("approval rule of this step", "`data.core_architecture_proposal`", "without Human approval")
N3 = ("only story-note text", "status", "entry point", "`deuda:`")
N4 = ("lessons_archive.md", "Grep", "earlier occurrences", "never load it whole")


def sentences(text: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.:;])\s+", text) if part]


def matching(text: str, needles: tuple[str, ...]) -> list[str]:
    return [sentence for sentence in sentences(text) if all(needle in sentence for needle in needles)]


def section(text: str, start: str, end: str) -> str:
    lines = text.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith(start))
    last = next(i for i, line in enumerate(lines) if i > first and line.startswith(end))
    return "\n".join(lines[first:last])


class DocumenterRulesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = DOCUMENTER.read_text(encoding="utf-8")

    def test_story_note_rule_is_pinned(self) -> None:
        step_seven = section(self.text, "7.", "8.")
        shared = SHARED.read_text(encoding="utf-8")
        for needles in (N1, N2, N3):
            self.assertEqual(len(matching(self.text, needles)), 1, needles)
            self.assertEqual(matching(shared, needles), [], needles)
        for needles in (N1, N2):
            self.assertEqual(len(matching(step_seven, needles)), 1, needles)

    def test_lessons_archive_recurrence_search_is_pinned(self) -> None:
        step_five = section(self.text, "5.", "6.")
        self.assertEqual(len(matching(self.text, N4)), 1)
        self.assertEqual(matching(SHARED.read_text(encoding="utf-8"), N4), [])
        self.assertEqual(len(matching(step_five, N4)), 1)


class DocumenterSyncTest(CliCase):
    def test_sync_output_carries_the_story_note_rule(self) -> None:
        self.assertEqual(self.run_cli("sync")[0], 0)
        generated = (self.root / ".claude" / "agents" / "documenter.md").read_text(encoding="utf-8")
        for needles in (N1, N2, N3, N4):
            self.assertEqual(len(matching(generated, needles)), 1, needles)


if __name__ == "__main__":
    unittest.main()
