from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cardgraph  # noqa: E402


def card(card_id: str, **fields: str) -> dict:
    return {"id": card_id, "fields": fields}


class EdgesTest(unittest.TestCase):
    def test_edges_from_after_blocks_closes(self):
        cards = [
            card("A", after="B, ,C"),
            card("B", blocks="D"),
            card("C", closes="A"),
            card("D", after="some prose, B"),
        ]
        internal, external = cardgraph.edges(cards)
        self.assertEqual(internal, [
            {"from": "B", "to": "A", "kind": "after"},
            {"from": "B", "to": "D", "kind": "after"},
            {"from": "B", "to": "D", "kind": "blocks"},
            {"from": "C", "to": "A", "kind": "after"},
            {"from": "C", "to": "A", "kind": "closes"},
        ])
        self.assertEqual(external, [{"card": "D", "kind": "after", "target": "some prose"}])

    def test_edges_deduplicated(self):
        internal, _ = cardgraph.edges([card("A", after="B, B"), card("B")])
        self.assertEqual(internal, [{"from": "B", "to": "A", "kind": "after"}])


class CyclesTest(unittest.TestCase):
    def test_cycles_reported_with_members(self):
        ids = ["A", "B", "C", "S", "Z"]
        internal = [
            {"from": "A", "to": "B", "kind": "after"},
            {"from": "B", "to": "C", "kind": "after"},
            {"from": "C", "to": "A", "kind": "after"},
            {"from": "S", "to": "S", "kind": "blocks"},
            {"from": "C", "to": "Z", "kind": "blocks"},
        ]
        self.assertEqual(cardgraph.cycles(ids, internal), [["A", "B", "C"], ["S"]])

    def test_no_cycle_empty_list(self):
        internal = [{"from": "A", "to": "B", "kind": "after"}, {"from": "B", "to": "C", "kind": "after"}]
        self.assertEqual(cardgraph.cycles(["A", "B", "C"], internal), [])


class OverlapTest(unittest.TestCase):
    def test_overlap_test_file_to_code_file(self):
        result = cardgraph.overlaps([card("A", files="scripts/foo_test.py"), card("B", files="scripts/foo.py")])
        self.assertEqual(result, [{"cards": ["A", "B"], "paths": [["scripts/foo_test.py", "scripts/foo.py"]]}])

    def test_overlap_class_name_to_snake_file(self):
        result = cardgraph.overlaps([card("A", files="PlayerTuning"), card("B", files="game/player_tuning.gd")])
        self.assertEqual(result, [{"cards": ["A", "B"], "paths": [["PlayerTuning", "game/player_tuning.gd"]]}])

    def test_normalised_equal_paths(self):
        result = cardgraph.overlaps([card("A", files="a/./x/../y.txt"), card("B", files="a/y.txt")])
        self.assertEqual(result[0]["paths"], [["a/y.txt", "a/y.txt"]])

    def test_glob_and_stoplist(self):
        result = cardgraph.overlaps([
            card("A", files="docs/*.md"),
            card("B", files="docs/guide.md"),
            card("C", files="pkg/__init__.py"),
            card("D", files="other/__init__.py"),
            card("E", files="nothing"),
        ])
        self.assertEqual(result, [{"cards": ["A", "B"], "paths": [["docs/*.md", "docs/guide.md"]]}])
        self.assertIsNone(cardgraph.stem("pkg/__init__.py"))
        self.assertIsNone(cardgraph.stem("src/*.py"))
        self.assertIsNone(cardgraph.stem("web/index.js"))
        self.assertEqual(cardgraph.stem("src/foo.spec.ts"), "foo")
        self.assertEqual(cardgraph.stem("tests/test_bar.py"), "bar")

    def test_footprint_normalises_and_drops_empty(self):
        self.assertEqual(cardgraph.footprint({"files": " a/./b.py, ,c//d.py,,z.py "}), ["a/b.py", "c/d.py", "z.py"])
        self.assertEqual(cardgraph.footprint({}), [])
        self.assertEqual(cardgraph.footprint({"files": None}), [])


if __name__ == "__main__":
    unittest.main()
