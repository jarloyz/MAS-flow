from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import boardrender  # noqa: E402
import hygiene  # noqa: E402


def card(card_id: str, title: str = "", status: str = "inbox", fields: dict | None = None, body: str = "") -> dict:
    return {"id": card_id, "title": title, "status": status, "fields": fields or {}, "body": body}


class RenderTest(unittest.TestCase):
    def test_render_has_columns_titles_fields_notes(self) -> None:
        text = boardrender.render([
            card("A-1", "First", "ready", {"cap": "CAP-X-01", "track": "fast"}, "  - 2026-01-01 a note\n"),
            card("B-2", "Second", "done"),
        ])
        self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))
        for name in ("In Progress", "Blocked", "Ready", "Inbox", "Done"):
            self.assertIn("## " + name + "\n", text)
        self.assertIn("- [A-1] First · cap: CAP-X-01 · track: fast", text)
        self.assertIn("  - 2026-01-01 a note", text)
        self.assertIn("- [B-2] Second", text)

    def test_render_round_trips_through_parse_board(self) -> None:
        fields = {"cap": "CAP-X-01", "track": "full", "epic": "E1", "after": "Z", "owner": "me",
                  "next": "do it", "review": "2026-02-02"}
        cards = [card("A-1", "First", "blocked", fields), card("A-2", "Two", "done"), card("A-0", "Zero", "blocked")]
        parsed = hygiene.parse_board(boardrender.render(cards))
        self.assertEqual(["A-0", "A-1", "A-2"], sorted(c.raw_id for c in parsed))
        by_id = {c.raw_id: c for c in parsed}
        self.assertEqual("Blocked", by_id["A-1"].column)
        self.assertEqual("Done", by_id["A-2"].column)
        for key, value in fields.items():
            self.assertEqual(value, hygiene._field(by_id["A-1"], key), key)

    def test_safe_line_keeps_text_units(self) -> None:
        for line in ("- [X] a", "  - ~~[X]~~ b", "---", "_x_", "# h", "## h"):
            repaired = boardrender.safe_line(line)
            self.assertEqual(hygiene.text_units(line), hygiene.text_units(repaired), line)
            self.assertFalse(hygiene._CARD_START.match(repaired), line)
            self.assertFalse(hygiene._ends_card(repaired), line)
            self.assertFalse(repaired.startswith("## "), line)
        self.assertIsNone(boardrender.safe_line("   "))
        self.assertEqual("  plain text", boardrender.safe_line("  plain text"))

    def test_body_lines_stay_in_their_card(self) -> None:
        body = "  - indented note\n- [X] looks like a card\nflush text\n---\n  more"
        text = boardrender.render([card("A-1", "T", "ready", body=body)])
        texts = hygiene.board_texts(text)
        self.assertEqual(["A-1"], [k for k in texts if k != hygiene.NO_ID_KEY])
        self.assertIn("  - indented note", texts["A-1"][0])
        self.assertIn("flush text", "\n".join(texts[hygiene.NO_ID_KEY]))
        self.assertEqual(1, len(hygiene.parse_board(text)))

    def test_head_skips_field_already_in_title(self) -> None:
        rendered = boardrender.render_card(card("A-1", "T ·  track:  fast", "ready", {"track": "fast", "cap": "C"}))
        self.assertEqual("- [A-1] T ·  track:  fast · cap: C", rendered)

    def test_view_preamble_and_section_lines_rendered(self) -> None:
        view = {"version": 1, "preamble": ["# Mine", "", "intro"], "sections": {"Ready": ["note", "", "more"]}}
        text = boardrender.render([card("A-1", "T", "ready")], view)
        self.assertTrue(text.startswith("# Mine\n\nintro\n\n## In Progress"))
        self.assertIn("## Ready\nnote\nmore\n- [A-1] T", text)

    def test_unknown_view_section_rendered_after_done(self) -> None:
        view = {"version": 1, "preamble": ["# B"], "sections": {"Parked": ["p1"]}}
        text = boardrender.render([], view)
        self.assertLess(text.index("## Done"), text.index("## Parked"))
        self.assertIn("## Parked\np1\n", text)

    def test_unknown_status_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            boardrender.render([card("A-1", status="weird")])

    def test_body_with_unicode_line_separators_stays_in_card(self) -> None:
        body = "  a\x85- [Y] b\n  c ## d"
        text = boardrender.render([card("A-1", "T", "ready", body=body)])
        self.assertEqual(1, len(hygiene.parse_board(text)))
        self.assertEqual(["Ready"], sorted({c.column for c in hygiene.parse_board(text)}))


class LoadViewTest(unittest.TestCase):
    def test_load_view_refuses_malformed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(boardrender.load_view(root))
            path = root / "view.json"
            good = {"version": 1, "preamble": ["# B"], "sections": {"Ready": ["x"]}}
            path.write_text(json.dumps(good), encoding="utf-8")
            self.assertEqual(good, boardrender.load_view(root))
            for bad in ("{", "[]", json.dumps({**good, "version": 2}), json.dumps({**good, "preamble": [1]}),
                        json.dumps({**good, "sections": {"Ready": "x"}})):
                path.write_text(bad, encoding="utf-8")
                with self.assertRaises(ValueError, msg=bad):
                    boardrender.load_view(root)
            path.write_bytes(b"\xff\xfe")
            with self.assertRaises(ValueError):
                boardrender.load_view(root)
            path.unlink()
            target = root / "real.json"
            target.write_text(json.dumps(good), encoding="utf-8")
            path.symlink_to(target)
            with self.assertRaises(ValueError):
                boardrender.load_view(root)


class ClosesTest(unittest.TestCase):
    def test_render_card_draws_closes(self) -> None:
        text = boardrender.render_card(card("A-1", "T", fields={"cap": "C", "closes": "X, Y"}))
        self.assertTrue(text.split("\n")[0].endswith("· cap: C · closes: X, Y"), text)


def listing(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


class ClaudeRefusalTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / ".masflow"
        self.state.mkdir()

    def refuse(self, out: Path, fragment: str = "") -> None:
        before = listing(self.root)
        with self.assertRaises(ValueError, msg=str(out)) as caught:
            boardrender.write_out(self.state, out, "new")
        self.assertIn(fragment, str(caught.exception))
        self.assertEqual(before, listing(self.root))

    def test_write_out_refuses_claude_component(self) -> None:
        (self.root / "a" / ".claude" / "b").mkdir(parents=True)
        self.refuse(self.root / "a" / ".claude" / "b" / "v.md", ".claude")

    def test_write_out_refuses_claude_after_symlink(self) -> None:
        (self.root / "real" / ".claude").mkdir(parents=True)
        (self.root / "link").symlink_to(self.root / "real" / ".claude", target_is_directory=True)
        self.refuse(self.root / "link" / "v.md", ".claude")

    def test_write_out_refuses_claude_under_home(self) -> None:
        home = self.root / "home"
        (home / ".claude").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            out = Path(os.path.expanduser("~/.claude/v.md"))
        self.assertEqual(home / ".claude" / "v.md", out)
        self.refuse(out, ".claude")

    def test_write_out_refuses_claude_case_and_trailing_dot(self) -> None:
        (self.root / ".CLAUDE").mkdir()
        (self.root / ".claude.").mkdir()
        self.refuse(self.root / ".CLAUDE" / "v.md", ".CLAUDE")
        self.refuse(self.root / ".claude." / "v.md", ".claude.")

    def test_write_out_refuses_symlink_loop(self) -> None:
        (self.root / "l1").symlink_to(self.root / "l2")
        (self.root / "l2").symlink_to(self.root / "l1")
        self.refuse(self.root / "l1" / "v.md")

    def test_write_out_rechecks_before_open(self) -> None:
        (self.root / "real" / ".claude").mkdir(parents=True)
        (self.root / "link").symlink_to(self.root / "real" / ".claude", target_is_directory=True)
        real = boardrender.claude_refusal
        calls: list[Path] = []

        def first_blind(path: Path) -> str | None:
            calls.append(path)
            return None if len(calls) == 1 else real(path)

        before = listing(self.root)
        with mock.patch.object(boardrender, "claude_refusal", first_blind):
            with self.assertRaises(ValueError):
                boardrender.write_out(self.state, self.root / "link" / "v.md", "new")
        self.assertEqual(2, len(calls))
        self.assertEqual(before, listing(self.root))
        self.assertEqual([], listing(self.root / "real" / ".claude"))

    def test_claude_refusal_accepts_lookalikes(self) -> None:
        for name in (".claude2", "claude", "x.claude"):
            self.assertIsNone(boardrender.claude_refusal(self.root / name / "v.md"), name)


class WriteOutTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()
        self.state = self.ws / ".masflow"
        self.state.mkdir()
        (self.state / "board.md").write_text("keep", encoding="utf-8")
        (self.ws / ".claude").mkdir()
        (self.ws / ".git").mkdir()
        (self.ws / "out").mkdir()

    def refuse(self, out: Path) -> None:
        with self.assertRaises(ValueError, msg=str(out)):
            boardrender.write_out(self.state, out, "new")

    def test_write_out_refuses_state_dir(self) -> None:
        (self.state / "board_archive").mkdir()
        existing = self.ws / "out" / "existing.md"
        existing.write_text("old", encoding="utf-8")
        target = self.ws / "out" / "target.md"
        target.write_text("target", encoding="utf-8")
        link = self.ws / "out" / "link.md"
        link.symlink_to(target)
        tmp_target = self.ws / "out" / "tmpvictim"
        tmp_target.write_text("victim", encoding="utf-8")
        (self.ws / "out" / "view.md.tmp").symlink_to(tmp_target)
        cases = [
            self.state / "board.md", self.state / "board_archive" / "x.md", self.state / "new.md", existing,
            self.ws / "out" / "view.json", self.ws / ".claude" / "settings.json", self.ws / ".claude" / "x.md",
            self.ws / ".git" / "x.md", link, self.ws / "out" / "-x.md", self.ws / "out" / "view.md",
            self.ws / "missing" / "x.md",
        ]
        for out in cases:
            self.refuse(out)
        self.assertEqual("keep", (self.state / "board.md").read_text(encoding="utf-8"))
        self.assertEqual("victim", tmp_target.read_text(encoding="utf-8"))
        self.assertEqual("old", existing.read_text(encoding="utf-8"))
        self.assertEqual("target", target.read_text(encoding="utf-8"))
        self.assertEqual([], [p for p in (self.state / "board_archive").iterdir()])
        self.assertFalse((self.state / "new.md").exists())
        self.assertFalse((self.ws / ".claude" / "x.md").exists())

    def test_write_out_refuses_path_through_symlinked_parent(self) -> None:
        (self.ws / "alias").symlink_to(self.state)
        self.refuse(self.ws / "alias" / "board2.md")
        self.assertFalse((self.state / "board2.md").exists())

    def test_write_out_writes_outside_state_dir(self) -> None:
        out = self.ws / "out" / "view.md"
        written = boardrender.write_out(self.state, out, "héllo\n")
        self.assertEqual(out, written)
        self.assertEqual("héllo\n", out.read_text(encoding="utf-8"))
        self.assertEqual(["view.md"], sorted(p.name for p in (self.ws / "out").iterdir()))
        self.assertFalse(os.path.lexists(str(out) + ".tmp"))
        self.refuse(out)


if __name__ == "__main__":
    unittest.main()
