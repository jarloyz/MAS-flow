from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cardcandidates  # noqa: E402
import cardgraph  # noqa: E402
import cardindex  # noqa: E402


def card_text(card_id: str, status: str = "ready", title: str = "T", body: str = "", **fields: str) -> str:
    lines = ["---", f"id: {card_id}", f"title: {title}", f"status: {status}"]
    lines += [f"{key}: {value}" for key, value in fields.items()]
    return "\n".join(lines) + "\n---\n" + body


def listing(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


class StubConn:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows

    def execute(self, sql: str, params: tuple = ()):
        return self

    def fetchall(self) -> list[tuple]:
        return self.rows


class CandidatesCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "state"
        self.cards = self.state / "cards"
        self.cards.mkdir(parents=True)
        (self.cards / "view.json").write_text("{}", encoding="utf-8")

    def add(self, card_id: str, archived: bool = False, **kwargs: str) -> None:
        folder = self.cards / "archive" if archived or kwargs.get("status") == "done" else self.cards
        folder.mkdir(exist_ok=True)
        (folder / f"{card_id}.md").write_text(card_text(card_id, **kwargs), encoding="utf-8")

    def graph_fixture(self) -> None:
        self.add("T-1", cap="X", files="a/b.py", title="target")
        self.add("N-1", cap="Y", after="T-1", title="next")
        self.add("F-1", files="tests/test_b.py", title="files")
        self.add("U-1", cap="X", title="unrelated")

    def ids(self, result: dict) -> list[str]:
        return [item["id"] for item in result["data"]["candidates"]]


class CandidatesTest(CandidatesCase):
    def test_card_mode_shape_excludes_self_ties_by_id(self):
        self.add("T-1", cap="X")
        self.add("B-2", cap="X")
        self.add("A-3", cap="X")
        result = cardcandidates.run(self.state, "T-1")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data"]["mode"], "card")
        self.assertEqual(result["data"]["id"], "T-1")
        self.assertEqual(self.ids(result), ["A-3", "B-2"])
        item = result["data"]["candidates"][0]
        self.assertEqual(list(item), ["id", "title", "score", "parts"])
        self.assertEqual(list(item["parts"]), ["capability", "files", "graph", "bm25"])
        self.assertNotIn("rebuilt", json.dumps(result["data"]))

    def test_two_runs_identical(self):
        self.graph_fixture()
        first = cardcandidates.run(self.state, "T-1")
        second = cardcandidates.run(self.state, "T-1")
        self.assertEqual(json.dumps(first, sort_keys=False), json.dumps(second, sort_keys=False))

    def test_graph_and_file_neighbours_outscore_same_cap(self):
        self.graph_fixture()
        result = cardcandidates.run(self.state, "T-1")
        ids = self.ids(result)
        self.assertLess(ids.index("N-1"), ids.index("U-1"))
        self.assertLess(ids.index("F-1"), ids.index("U-1"))
        by_id = {item["id"]: item["parts"] for item in result["data"]["candidates"]}
        self.assertEqual(by_id["U-1"]["capability"], 1.0)
        self.assertEqual(by_id["U-1"]["files"], 0)
        self.assertEqual(by_id["U-1"]["graph"], 0)

    def test_parts_match_cardgraph(self):
        self.graph_fixture()
        nodes = [
            {"id": "T-1", "fields": {"cap": "X", "files": "a/b.py"}},
            {"id": "N-1", "fields": {"cap": "Y", "after": "T-1"}},
            {"id": "F-1", "fields": {"files": "tests/test_b.py"}},
            {"id": "U-1", "fields": {"cap": "X"}},
        ]
        by_files = {other for pair in cardgraph.overlaps(nodes) for other in pair["cards"]} - {"T-1"}
        internal, _ = cardgraph.edges(nodes)
        by_graph = {end for edge in internal for end in (edge["from"], edge["to"])} - {"T-1"}
        result = cardcandidates.run(self.state, "T-1")
        got_files = {item["id"] for item in result["data"]["candidates"] if item["parts"]["files"] > 0}
        got_graph = {item["id"] for item in result["data"]["candidates"] if item["parts"]["graph"] > 0}
        self.assertEqual(got_files, by_files)
        self.assertEqual(got_graph, by_graph)

    def test_free_text_bm25_only(self):
        self.add("A-1", title="zebra crossing", cap="X")
        self.add("B-1", title="zebra", body="zebra zebra stripes")
        self.add("C-1", title="other thing")
        self.add("D-1", status="done", title="zebra done")
        result = cardcandidates.run(self.state, "zebra")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data"]["mode"], "text")
        self.assertIsNone(result["data"]["id"])
        self.assertEqual(sorted(self.ids(result)), ["A-1", "B-1"])
        for item in result["data"]["candidates"]:
            self.assertEqual((item["parts"]["capability"], item["parts"]["files"], item["parts"]["graph"]), (0, 0, 0))
        self.assertEqual(max(item["parts"]["bm25"] for item in result["data"]["candidates"]), 1.0)

    def test_empty_text_and_unknown_id_rejected(self):
        self.add("A-1")
        for query in ("", "   ", "!!! ??", "ZZ-404"):
            with self.subTest(query=query):
                self.assertEqual(cardcandidates.run(self.state, query)["status"], "rejected")
        for limit in (0, 101):
            with self.subTest(limit=limit):
                self.assertEqual(cardcandidates.run(self.state, "A-1", limit=limit)["status"], "rejected")

    def test_text_only_never_card_mode(self):
        self.add("AB-1", title="alpha")
        self.add("CD-1", title="ab mention", body="AB-1 here")
        result = cardcandidates.run(self.state, "AB-1", text_only=True)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data"]["mode"], "text")
        self.assertIsNone(result["data"]["id"])
        self.assertEqual(self.ids(result), ["CD-1"])

    def test_fts_query_whitelist_and_injection(self):
        self.add("A-1", title="alpha")
        cardcandidates.run(self.state, "alpha")
        index = self.state / cardindex.INDEX_NAME
        before = index.read_bytes()
        for text in ('"', "*", "title:", "NEAR(", "OR", "; DROP TABLE cards; --", 'alpha" OR "x'):
            with self.subTest(text=text):
                result = cardcandidates.run(self.state, text, text_only=True)
                self.assertIn(result["status"], ("success", "rejected"))
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(cardcandidates.fts_query("Alpha beta alpha x"), '"alpha" OR "beta"')
        self.assertIsNone(cardcandidates.fts_query("a ! _"))
        self.assertEqual(len(cardcandidates.fts_query(" ".join(f"w{n}" for n in range(60))).split(" OR ")),
                         cardcandidates.MAX_TOKENS)

    def test_forged_index_with_valid_digest_cannot_inject(self):
        self.add("A-1", title="real zebra")
        self.add("D-1", status="done", title="done zebra")
        state = cardindex.ensure(self.state)
        conn = sqlite3.connect(state.path)
        conn.execute("INSERT INTO fts(id, title, notes) VALUES ('FAKE-1', 'zebra zebra zebra', 'zebra')")
        conn.execute("INSERT INTO fts(id, title, notes) VALUES ('D-1', 'zebra zebra zebra', 'zebra')")
        conn.execute("UPDATE cards SET title = 'INJECTED' WHERE id = 'A-1'")
        conn.commit()
        conn.close()
        result = cardcandidates.run(self.state, "zebra")
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.ids(result), ["A-1"])
        self.assertEqual(result["data"]["candidates"][0]["title"], "real zebra")
        self.assertNotIn("INJECTED", json.dumps(result))

    def test_index_swapped_after_ensure_refused(self):
        self.add("A-1", title="real zebra")
        real = cardindex.ensure

        def swapping(state_dir: Path):
            state = real(state_dir)
            fake = Path(self._tmp.name) / "fake.sqlite"
            conn = sqlite3.connect(fake)
            conn.execute("CREATE VIRTUAL TABLE fts USING fts5(id UNINDEXED, title, notes)")
            conn.execute("CREATE TABLE extra(x)")
            conn.execute("INSERT INTO fts(id, title, notes) VALUES ('FAKE-1', 'zebra', 'zebra')")
            conn.commit()
            conn.close()
            os.replace(fake, state.path)
            return state

        with mock.patch.object(cardindex, "ensure", swapping):
            result = cardcandidates.run(self.state, "zebra")
        self.assertNotEqual(result["status"], "success")
        self.assertNotIn("FAKE-1", json.dumps(result))

    def test_bm25_all_zero_raw_gives_zero(self):
        conn = StubConn([("A-1", 0.0), ("B-1", 0.0)])
        self.assertEqual(cardcandidates.bm25_scores(conn, '"x"', {"A-1", "B-1"}), {"A-1": 0.0, "B-1": 0.0})
        conn = StubConn([("A-1", -2.0), ("B-1", -1.0), ("C-1", -4.0)])
        self.assertEqual(cardcandidates.bm25_scores(conn, '"x"', {"A-1", "B-1"}), {"A-1": 1.0, "B-1": 0.5})

    def test_archived_or_deleted_card_not_candidate(self):
        self.add("A-1", title="zebra")
        self.add("ARC-1", archived=True, status="done", title="zebra archived")
        self.add("GONE-1", title="zebra gone")
        (self.cards / "GONE-1.md").unlink()
        result = cardcandidates.run(self.state, "zebra")
        self.assertEqual(self.ids(result), ["A-1"])

    def test_up_to_date_runs_identical_and_index_untouched(self):
        self.graph_fixture()
        cardcandidates.run(self.state, "T-1")
        index = self.state / cardindex.INDEX_NAME
        info = index.stat()
        before = listing(self.cards)
        first = cardcandidates.run(self.state, "T-1")
        second = cardcandidates.run(self.state, "T-1")
        self.assertEqual(first, second)
        after = index.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (info.st_ino, info.st_mtime_ns))
        self.assertEqual(listing(self.cards), before)
        self.assertEqual([p for p in self.state.rglob("*.lock")], [])

    def test_summary_never_echoes_query(self):
        self.add("A-1", title="zqmarkerzq")
        result = cardcandidates.run(self.state, "zqmarkerzq")
        self.assertNotIn("zqmarkerzq", result["summary"])
        self.assertNotIn("zqmarkerzq", result["handoff_log"])
        long_id = "ZZ-" + "A" * 97
        rejected = cardcandidates.run(self.state, long_id)
        self.assertEqual(rejected["status"], "rejected")
        self.assertLessEqual(rejected["summary"].count("A"), cardcandidates.ECHO_MAX)

    def test_existing_lowercase_id_is_card_mode(self):
        self.add("lower-1", cap="X")
        self.add("other-2", cap="X")
        result = cardcandidates.run(self.state, "lower-1")
        self.assertEqual(result["data"]["mode"], "card")
        self.assertEqual(self.ids(result), ["other-2"])


if __name__ == "__main__":
    unittest.main()
