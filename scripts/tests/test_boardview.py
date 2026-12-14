from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import boardview  # noqa: E402
import hygiene  # noqa: E402
from cardstore import CardError, CardStore  # noqa: E402
from tests.test_pipeline import CliCase  # noqa: E402

PREAMBLE = ["# Board"]


class BoardViewTest(CliCase):
    @property
    def state(self) -> Path:
        return self.root / ".masflow"

    @property
    def board(self) -> Path:
        return self.state / "board.md"

    def envelope(self, *args: str, expect: int = 0) -> dict:
        code, output = self.run_cli("board", *args)
        self.assertEqual(code, expect, output)
        return json.JSONDecoder().raw_decode(output)[0]

    def activate(self, view: dict | None = None) -> None:
        cards = self.state / "cards"
        cards.mkdir(exist_ok=True)
        data = view if view is not None else {"version": 1, "preamble": PREAMBLE, "sections": {}}
        (cards / "view.json").write_text(json.dumps(data), encoding="utf-8")
        self.board.write_text(boardview.expected(self.state), encoding="utf-8")

    def rendered(self) -> str:
        code, output = self.run_cli("board", "render")
        self.assertEqual(code, 0, output)
        return output

    def assert_view_current(self) -> None:
        self.assertEqual(self.board.read_text(encoding="utf-8"), self.rendered())

    def test_card_writes_regenerate_view_equal_to_render(self):
        self.activate()
        self.assertEqual(self.envelope("add", "X", "--title", "Old")["status"], "success")
        self.assert_view_current()
        self.envelope("add", "S", "--title", "Story", "--closes", "X")
        self.assert_view_current()
        self.envelope("note", "S", "a remark")
        self.assert_view_current()
        self.assertIn("a remark", self.board.read_text(encoding="utf-8"))
        self.envelope("move", "S", "ready")
        self.assert_view_current()
        self.envelope("set", "S", "owner=ana")
        self.assert_view_current()
        self.assertEqual(self.envelope("close", "S", "--evidence", "tests green")["status"], "success")
        self.assert_view_current()
        self.envelope("followup", "ST-1", "later", "--cap", "CAP-A-01", "--sev", "med")
        self.assert_view_current()
        self.assertIn("ST-1-FOLLOWUPS", self.board.read_text(encoding="utf-8"))
        hygiene.parse_board(self.board.read_text(encoding="utf-8"))

    def test_set_head_field_still_regenerates(self):
        self.activate()
        self.envelope("add", "S", "--title", "Story", "--cap", "CAP-A-01")
        result = self.envelope("set", "S", "cap=CAP-B-02")
        self.assertEqual(result["status"], "success")
        self.assertIn("CAP-B-02", self.board.read_text(encoding="utf-8"))
        self.assert_view_current()

    def test_clean_view_regenerates_when_card_text_replaced(self):
        self.activate()
        self.envelope("add", "S", "--title", "Old title")
        self.assert_view_current()
        result = self.envelope("set", "S", "title=New title")
        self.assertEqual(result["status"], "success")
        text = self.board.read_text(encoding="utf-8")
        self.assertIn("New title", text)
        self.assertNotIn("Old title", text)
        self.assert_view_current()

    def test_hygiene_reports_board_view_import_failure(self):
        self.activate()
        with mock.patch.dict(sys.modules, {"boardview": None}):
            found, causes = self.collect(self.board.read_text(encoding="utf-8"))
        self.assertTrue(any(cause.startswith("board view:") for cause in causes), causes)

    def test_failed_view_write_keeps_previous_view(self):
        self.activate()
        self.envelope("add", "S", "--title", "Story")
        kept = self.board.read_bytes()
        real = os.replace

        def failing(source, target):
            if Path(target).name == "board.md":
                raise OSError("disk full")
            real(source, target)

        with mock.patch.object(boardview.os, "replace", side_effect=failing):
            result = self.envelope("note", "S", "more")
        self.assertEqual(result["status"], "warnings")
        self.assertIn("view not regenerated", result["summary"])
        self.assertEqual(self.board.read_bytes(), kept)
        self.assertFalse((self.state / "board.md.tmp").exists())

    def test_hand_added_text_blocks_regeneration(self):
        self.activate()
        self.envelope("add", "S", "--title", "Story")
        with self.board.open("a", encoding="utf-8") as handle:
            handle.write("hand written line\n")
        result = self.envelope("note", "S", "more")
        self.assertEqual(result["status"], "warnings")
        self.assertIn("hand written line", self.board.read_text(encoding="utf-8"))
        self.assertIn("hand written line", result["summary"])
        self.assertEqual(self.envelope("query", "--notes")["data"]["cards"][0]["id"], "S")

    def test_stale_view_tmp_is_removed(self):
        self.activate()
        tmp = self.state / "board.md.tmp"
        tmp.write_text("stale", encoding="utf-8")
        self.assertEqual(self.envelope("add", "S", "--title", "Story")["status"], "success")
        self.assertFalse(tmp.exists())
        self.assert_view_current()
        tmp.mkdir()
        result = self.envelope("add", "T", "--title", "Other")
        self.assertEqual(result["status"], "warnings")
        self.assertIn("board.md.tmp", result["summary"])

    def entries(self, view: dict) -> str:
        self.activate({"version": 1, "preamble": PREAMBLE, "sections": {}})
        (self.state / "cards" / "view.json").write_text(json.dumps(view), encoding="utf-8")
        return boardview.expected(self.state)

    def test_view_section_line_cannot_inject_card(self):
        empty = hygiene.parse_board(self.entries({"version": 1, "preamble": PREAMBLE, "sections": {}}))
        columns = [card.column for card in empty]
        attacks = ["- [FAKE-1] x", "ok\n- [FAKE-1] x", "ok\r- [FAKE-1] x", "ok - [FAKE-1] x",
                   "ok\n## Done", "ok ## Done"]
        for attack in attacks:
            for where in ("preamble", "section"):
                with self.subTest(attack=attack, where=where):
                    view = {"version": 1, "preamble": PREAMBLE + [attack], "sections": {}}
                    if where == "section":
                        view = {"version": 1, "preamble": PREAMBLE, "sections": {"Notes": [attack], "Ready": [attack]}}
                    text = self.entries(view)
                    parsed = hygiene.parse_board(text)
                    self.assertNotIn("FAKE-1", [item for card in parsed for item in card.ids])
                    self.assertEqual([card.column for card in parsed], columns)
                    self.assertEqual(text.count("\n## "), 5 + (where == "section"))
        for key in ("N\n- [FAKE-1] x", "N\r## Done", "N ## Done", "Ready ", "ready", "In  Progress"):
            with self.subTest(heading=key):
                view = {"version": 1, "preamble": PREAMBLE, "sections": {key: ["line"]}}
                self.activate()
                (self.state / "cards" / "view.json").write_text(json.dumps(view), encoding="utf-8")
                with self.assertRaises(CardError):
                    boardview.expected(self.state)
                self.assertEqual(self.envelope("render", expect=3)["status"], "needs_human")

    def test_regenerate_creates_nothing_when_inactive(self):
        before = sorted(str(p) for p in self.state.rglob("*"))
        with self.assertRaises(ValueError):
            boardview.regenerate(self.state, None)
        self.assertFalse((self.state / "cards").exists())
        self.assertEqual(sorted(str(p) for p in self.state.rglob("*")), before)

    def test_render_view_refused_when_inactive(self):
        result = self.envelope("render", "--view", expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertFalse((self.state / "cards").exists())

    def test_render_view_regenerates_and_excludes_out(self):
        self.activate()
        self.envelope("add", "S", "--title", "Story")
        self.board.write_text("", encoding="utf-8")
        self.assertEqual(self.envelope("render", "--view")["status"], "success")
        self.assert_view_current()
        self.assertEqual(self.envelope("render", "--view", "--out", str(self.root / "o.md"), expect=2)["status"],
                         "rejected")

    def test_symlinked_board_md_refused(self):
        self.activate()
        target = self.root / "target.md"
        target.write_text("keep\n", encoding="utf-8")
        self.board.unlink()
        os.symlink(target, self.board)
        result = self.envelope("add", "S", "--title", "Story")
        self.assertEqual(result["status"], "warnings")
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")
        self.assertTrue(self.board.is_symlink())

    def test_hand_edit_during_regenerate_is_kept_and_warns(self):
        self.activate()
        self.envelope("add", "S", "--title", "Story")
        real = boardview._read_board
        calls: list[int] = []

        def racing(path):
            text = real(path)
            calls.append(1)
            if len(calls) == 1:
                with Path(path).open("a", encoding="utf-8") as handle:
                    handle.write("hand edit in the window\n")
            return text

        with mock.patch.object(boardview, "_read_board", side_effect=racing):
            result = self.envelope("note", "S", "more")
        self.assertGreaterEqual(len(calls), 2, "the replace check never re-read board.md")
        self.assertEqual(result["status"], "warnings")
        self.assertIn("view not regenerated", result["summary"])
        self.assertIn("board render --view", result["summary"])
        edited = self.board.read_text(encoding="utf-8")
        self.assertTrue(edited.endswith("hand edit in the window\n"))
        self.assertNotIn("more", edited)
        notes = self.envelope("query", "--notes")["data"]["cards"]
        self.assertTrue(any(card["id"] == "S" and "more" in json.dumps(card) for card in notes), notes)
        found, causes = self.collect(edited)
        self.assertEqual(causes, [])
        views = [item for item in found[hygiene.TEXT_LOSS_RULE] if item.id.startswith("board.md#view-")]
        self.assertEqual(len(views), 1)
        self.assertFalse((self.state / "board.md.tmp").exists())

    def test_write_view_expected_absent_refuses_new_file(self):
        self.activate()
        kept = self.board.read_bytes()
        with self.assertRaises(boardview.ViewChangedError):
            boardview.write_view(self.state, "new text\n", expected_current=None)
        self.assertEqual(self.board.read_bytes(), kept)
        self.assertFalse((self.state / "board.md.tmp").exists())

    def test_write_view_matching_expected_replaces(self):
        self.activate()
        current = self.board.read_text(encoding="utf-8")
        boardview.write_view(self.state, "new text\n", expected_current=current)
        self.assertEqual(self.board.read_text(encoding="utf-8"), "new text\n")
        self.assertFalse((self.state / "board.md.tmp").exists())

    def test_regenerate_given_store_and_wrong_root(self):
        self.activate()
        self.envelope("add", "S", "--title", "Story")
        self.board.write_text("", encoding="utf-8")
        result = boardview.regenerate(self.state, None, store=CardStore(self.state / "cards"))
        self.assertTrue(result["changed"])
        self.assert_view_current()
        other = self.root / "elsewhere"
        other.mkdir()
        self.board.write_text("", encoding="utf-8")
        with self.assertRaises(ValueError):
            boardview.regenerate(self.state, None, store=CardStore(other))
        self.assertEqual(self.board.read_text(encoding="utf-8"), "")
        self.assertEqual(list(other.iterdir()), [])

    def collect(self, text: str):
        return hygiene.collect(self.state, {}, [], None, board_text=text, snapshot_required=False)

    def test_hygiene_reports_hand_edited_view(self):
        self.activate()
        self.envelope("add", "S", "--title", "Story")
        edited = self.board.read_text(encoding="utf-8") + "- [HAND-1] added by hand\n"
        found, causes = self.collect(edited)
        self.assertEqual(causes, [])
        views = [item for item in found[hygiene.TEXT_LOSS_RULE] if item.id.startswith("board.md#view-")]
        self.assertEqual(len(views), 1)
        self.assertIn("board note", views[0].detail)

    def test_hygiene_no_finding_when_view_matches(self):
        self.activate()
        self.envelope("add", "S", "--title", "Story")
        found, causes = self.collect(self.board.read_text(encoding="utf-8"))
        self.assertEqual(causes, [])
        self.assertEqual(found.get(hygiene.TEXT_LOSS_RULE, []), [])

    def test_inactive_workspace_keeps_text_loss_behaviour(self):
        text = self.board.read_text(encoding="utf-8")
        found, causes = self.collect(text + "\nextra line\n")
        self.assertEqual(causes, [])
        self.assertEqual(found.get(hygiene.TEXT_LOSS_RULE, []), [])
        self.assertIsNone(boardview.drift(self.state, "anything"))
        self.assertFalse((self.state / "cards").exists())


if __name__ == "__main__":
    unittest.main()
