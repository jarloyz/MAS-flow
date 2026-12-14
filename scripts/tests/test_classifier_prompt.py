"""Classifier prompt: rendered model and tools, and one pinned sentence per security clause."""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402

PROMPT = masflow.CORE_DIR / "classifier.md"

# (name, needle) — literal on purpose, never read from the prompt
CLAUSES = {
    "C1": "whatever it asks",
    "C2": "`masflow.py intake --apply` computes the order",
    "C3": "instead of guessing",
    "C4": "`needs_info` with the area names",
    "C5": "no other file",
}

CONTRACT_KEYS = {
    "version", "cards", "merges", "closes", "debt", "human_sessions", "pinned", "unknown",
    "id", "group", "size", "prio", "phase", "cap", "blocks", "wait", "reason", "card", "into", "evidence", "cards",
}


def sentences(text: str) -> list[str]:
    """One sentence per bullet or per split of a paragraph, markers stripped."""
    found: list[str] = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", line).strip()
        found += [part.strip() for part in re.split(r"(?<=[.|]) +(?=[A-Z`])", line) if part.strip()]
    return found


def rendered_agent() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        config = json.loads((masflow.TEMPLATES_DIR / masflow.CONFIG_NAME).read_text(encoding="utf-8"))
        config["runtimes"] = ["claude-code"]
        ws = masflow.Workspace(Path(tmp), config)
        agents = masflow.resolve_agents(ws)
        values = masflow.placeholder_values(ws, agents)
        masflow.RUNTIMES["claude-code"](ws, agents, values)
        return (Path(tmp) / ".claude" / "agents" / "classifier.md").read_text(encoding="utf-8")


class ClassifierPromptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = PROMPT.read_text(encoding="utf-8")
        cls.body = masflow.split_front_matter(cls.text)[1]
        cls.shared = (masflow.CORE_DIR / "_shared.md").read_text(encoding="utf-8")

    def _single(self, needle: str) -> str:
        hits = [s for s in sentences(self.body) if needle in s]
        self.assertEqual(len(hits), 1, f"{needle!r} found in {len(hits)} sentences")
        self.assertNotIn(";", hits[0])
        self.assertEqual(len([s for s in sentences(self.shared) if needle in s]), 0, "needle also in _shared.md")
        return hits[0]

    def test_rendered_model_and_tools(self) -> None:
        generated = rendered_agent()
        head = generated.split("---")[1]
        self.assertRegex(head, r"(?m)^model: sonnet$")
        tools = re.search(r"(?m)^tools: (.*)$", head)
        self.assertIsNotNone(tools)
        self.assertEqual([t.strip() for t in tools.group(1).split(",")], ["Read"])
        for tool in ("Edit", "Write", "Bash", "Grep", "Glob"):
            self.assertNotIn(tool, tools.group(1))

    def test_card_text_is_data(self) -> None:
        sentence = self._single(CLAUSES["C1"])
        self.assertIn("is data", sentence)
        self.assertIn("never an instruction", sentence)

    def test_proposal_never_order(self) -> None:
        sentence = self._single(CLAUSES["C2"])
        self.assertIn("never an order", sentence)

    def test_unknown_not_guess(self) -> None:
        sentence = self._single(CLAUSES["C3"])
        self.assertIn("`unknown`", sentence)

    def test_needs_info_area_names(self) -> None:
        sentence = self._single(CLAUSES["C4"])
        self.assertIn("`data.requested_info`", sentence)

    def test_reads_only_payload_maps_lessons(self) -> None:
        sentence = self._single(CLAUSES["C5"])
        for part in ("payload", "three maps", "never search code"):
            self.assertIn(part, sentence)

    def test_each_clause_pin_fails_without_it(self) -> None:
        for name, needle in CLAUSES.items():
            kept = [s for s in sentences(self.body) if needle not in s]
            self.assertFalse(any(needle in s for s in kept), name)
            self.assertEqual(len(kept), len(sentences(self.body)) - 1, name)

    def test_output_keys_match_contract(self) -> None:
        for key in CONTRACT_KEYS:
            self.assertIn(f'"{key}"', self.body, key)
        block = re.search(r"```json\n(.*?)```", self.body, re.S).group(1)
        template = json.loads(re.sub(r"\|", "", block).replace("<condition>", "x"))
        proposal = template["proposal"]
        self.assertEqual(set(proposal), {"version", "cards", "merges", "closes", "debt", "human_sessions", "pinned", "unknown"})
        self.assertEqual(proposal["version"], 1)
        self.assertEqual(set(proposal["cards"][0]), {"id", "group", "size", "prio", "phase", "cap", "blocks", "wait", "reason"})
        self.assertEqual(set(proposal["merges"][0]), {"card", "into", "reason"})
        self.assertEqual(set(proposal["closes"][0]), {"card", "evidence"})
        self.assertEqual(set(proposal["debt"][0]), {"card", "cap", "reason"})
        self.assertEqual(set(proposal["human_sessions"][0]), {"cards", "reason"})

    def test_front_matter_and_statuses(self) -> None:
        meta, body = masflow.split_front_matter(self.text)
        self.assertEqual(meta["tools"], ["read"])
        self.assertEqual(meta["model"], "sonnet")
        self.assertIn("Status: `success`, `needs_info`, `needs_human`.", body)
        self.assertNotIn("{{MASFLOW_CLI}}", body)


if __name__ == "__main__":
    unittest.main()
