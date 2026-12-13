from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hygiene  # noqa: E402
from tests.test_pipeline import CliCase  # noqa: E402


class BoardCliTest(CliCase):
    @property
    def state(self) -> Path:
        return self.root / ".masflow"

    def tree(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.state)): p.read_bytes() if p.is_file() else b""
                for p in sorted(self.state.rglob("*"))}

    def envelope(self, *args: str, expect: int = 0) -> dict:
        code, output = self.run_cli("board", *args)
        self.assertEqual(code, expect, output)
        return json.loads(output)

    def test_add_then_query(self):
        result = self.envelope("add", "C-1", "--title", "First card", "--cap", "CAP-X-01", "--track", "fast")
        self.assertEqual(result["status"], "success")
        self.envelope("add", "C-2", "--title", "Other", "--cap", "CAP-Y-01")
        found = self.envelope("query", "--cap", "CAP-X-01", "--fields", "id,track,,")
        self.assertEqual(found["data"]["cards"], [{"id": "C-1", "track": "fast"}])

    def test_refusal_exit_code_and_no_write(self):
        self.envelope("add", "C-1", "--title", "First")
        before = self.tree()
        result = self.envelope("add", "C-1", "--title", "Again", expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.tree(), before)

    def test_note_set_move_close_round_trip(self):
        self.envelope("add", "C-1", "--title", "First")
        self.envelope("note", "C-1", "a remark")
        self.envelope("set", "C-1", "owner=ana")
        self.envelope("move", "C-1", "ready")
        shown = self.envelope("query", "--notes", "--fields", "id,status,owner")["data"]["cards"][0]
        self.assertEqual((shown["status"], shown["owner"]), ("ready", "ana"))
        self.assertTrue(any("a remark" in line for line in shown["notes"]))
        self.envelope("close", "C-1")
        self.assertEqual(self.envelope("query")["data"]["cards"], [])
        self.assertEqual(len(self.envelope("query", "--status", "all")["data"]["cards"]), 1)

    def test_render_prints_view(self):
        self.envelope("add", "C-1", "--title", "First card", "--status", "ready")
        code, output = self.run_cli("board", "render")
        self.assertEqual(code, 0)
        self.assertIn("## Ready", output)
        self.assertIn("- [C-1] First card", output)

    def test_render_refuses_live_board_md(self):
        live = self.state / "board.md"
        before = live.read_bytes()
        result = self.envelope("render", "--out", str(live), expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(live.read_bytes(), before)

    def test_render_out_refuses_existing_file(self):
        existing = self.root / "view.md"
        existing.write_text("mine\n", encoding="utf-8")
        result = self.envelope("render", "--out", str(existing), expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(existing.read_text(encoding="utf-8"), "mine\n")
        fresh = self.root / "fresh.md"
        self.assertEqual(self.envelope("render", "--out", str(fresh))["status"], "success")
        self.assertTrue(fresh.is_file())

    def test_render_dir_creates_nothing(self):
        self.assertFalse((self.state / "cards").exists())
        before = self.tree()
        code, output = self.run_cli("board", "render")
        self.assertEqual(code, 0, output)
        self.envelope("query")
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.state / "cards").exists())

    def test_migrate_check_only_on_init_board(self):
        before = self.tree()
        result = self.envelope("migrate")
        self.assertEqual(result["status"], "success")
        self.assertEqual((result["data"]["uncontained"], result["data"]["text_loss"]), ([], []))
        self.assertEqual(self.tree(), before)

    def test_migrate_target_then_render_dir(self):
        target = self.root / "cards-out"
        result = self.envelope("migrate", "--target", str(target))
        self.assertEqual(result["status"], "success")
        code, output = self.run_cli("board", "render", "--dir", str(target))
        self.assertEqual(code, 0, output)
        board_text = (self.state / "board.md").read_text(encoding="utf-8")
        earlier = {"cards": hygiene.board_texts(board_text), "archive": hygiene.archive_units(self.state)}
        current = {"cards": hygiene.board_texts(output), "archive": {}}
        self.assertEqual(hygiene.text_loss(earlier, current), [])
        self.assertFalse((self.state / "cards").exists())


if __name__ == "__main__":
    unittest.main()
