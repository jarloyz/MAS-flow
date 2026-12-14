import itertools
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cardgraph  # noqa: E402


def _cards(spec: dict[str, dict]) -> list[dict]:
    return [{"id": cid, "fields": fields} for cid, fields in spec.items()]


class CardOrderTest(unittest.TestCase):
    def test_topological_respects_after_and_blocks(self):
        cards = _cards({"A": {"after": "X"}, "X": {}, "B": {}, "C": {"blocks": "B"}})
        internal, _ = cardgraph.edges(cards)
        ids = ["A", "B", "C", "X"]
        result = cardgraph.order(ids, internal, {i: () for i in ids})
        self.assertLess(result.index("X"), result.index("A"))
        self.assertLess(result.index("C"), result.index("B"))

    def test_ties_follow_rank_keys_then_id(self):
        ids = ["A", "B", "C"]
        self.assertEqual(cardgraph.order(ids, [], {"A": (2,), "B": (1,), "C": (1,)}), ["B", "C", "A"])
        self.assertEqual(cardgraph.order(ids, [], {"A": (1,), "B": (1,), "C": (1,)}), ["A", "B", "C"])
        internal, _ = cardgraph.edges(_cards({"A": {}, "B": {"blocks": "C"}, "C": {}}))
        self.assertEqual(cardgraph.order(ids, internal, {"A": (1,), "B": (9,), "C": (1,)}), ["B", "A", "C"])

    def test_permuted_input_same_order(self):
        cards = _cards({"A": {"after": "B"}, "B": {}, "C": {"blocks": "D"}, "D": {}})
        internal, _ = cardgraph.edges(cards)
        ranks = {"A": (1,), "B": (2,), "C": (1,), "D": (0,)}
        expected = cardgraph.order(["A", "B", "C", "D"], internal, ranks)
        for ids in itertools.permutations(["A", "B", "C", "D"]):
            for edge_perm in itertools.permutations(internal):
                self.assertEqual(cardgraph.order(list(ids), list(edge_perm), ranks), expected)

    def test_cycle_raises_naming_members(self):
        internal, _ = cardgraph.edges(_cards({"A": {"after": "B"}, "B": {"after": "C"}, "C": {"after": "A"}, "D": {}}))
        with self.assertRaises(ValueError) as ctx:
            cardgraph.order(["A", "B", "C", "D"], internal, {})
        for member in ("A", "B", "C"):
            self.assertIn(member, str(ctx.exception))

    def test_closes_and_external_edges_ignored(self):
        ids = ["A", "B"]
        base = cardgraph.order(ids, [], {"A": (1,), "B": (2,)})
        internal = [
            {"from": "B", "to": "A", "kind": "closes"},
            {"from": "B", "to": "Z", "kind": "blocks"},
            {"from": "Z", "to": "A", "kind": "after"},
        ]
        self.assertEqual(cardgraph.order(ids, internal, {"A": (1,), "B": (2,)}), base)

    def test_duplicate_ids_raise(self):
        with self.assertRaises(ValueError):
            cardgraph.order(["A", "A"], [], {})

    def test_descendants_counts_transitive(self):
        chain, _ = cardgraph.edges(_cards({"A": {"blocks": "B"}, "B": {"blocks": "C"}, "C": {}}))
        self.assertEqual(cardgraph.descendants(["A", "B", "C"], chain), {"A": 2, "B": 1, "C": 0})
        diamond, _ = cardgraph.edges(_cards({"A": {"blocks": "B, C"}, "B": {"blocks": "D"}, "C": {"blocks": "D"}, "D": {}}))
        self.assertEqual(cardgraph.descendants(["A", "B", "C", "D"], diamond)["A"], 3)
        self.assertNotIn("Z", cardgraph.descendants(["A"], diamond))


if __name__ == "__main__":
    unittest.main()
