from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import boardmigrate  # noqa: E402
import boardrender  # noqa: E402
import cardstore  # noqa: E402
import hygiene  # noqa: E402

DAY = "2026-01-02"

WORKSPACE_BOARD = """# Board

> Preamble with `backticks` and a **note**.

## In Progress

- [CARDS-1] Cards in files · cap: CAP-X · track: full · epic: EP-1
  - diseño: new layout · after CARDS-0
  next: finish slice 4
  **Owner:** ana

## Blocked

## Ready

- [R-1] Ready card · track: fast · cap: CAP-Y
  after R-0 lands

## Inbox

- [I-1] Inbox card
  more detail

## Done

_Done cards live in the archive._

- [D-1] Done card · cap: C-2
  closed with a note
"""


def tree(root: Path) -> dict[str, bytes | None]:
    found: dict[str, bytes | None] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            found[str(path.relative_to(root))] = None
        elif path.is_file():
            found[str(path.relative_to(root))] = path.read_bytes()
        else:
            found[str(path.relative_to(root)) + "/"] = None
    return found


class MigrateCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.workspace = Path(self._temp.name).resolve() / "ws"
        self.state = self.workspace / ".masflow"
        self.state.mkdir(parents=True)
        self.out = Path(self._temp.name).resolve() / "out"

    def put_board(self, text: str) -> None:
        (self.state / "board.md").write_text(text, encoding="utf-8")

    def put_archive(self, name: str, text: str) -> None:
        directory = self.state / "board_archive"
        directory.mkdir(exist_ok=True)
        (directory / name).write_text(text, encoding="utf-8")


class CheckOnlyTest(MigrateCase):
    def test_check_only_writes_nothing(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        self.put_archive("D-1.md", "full text of D-1\n")
        before = tree(self.workspace)
        result = boardmigrate.migrate(self.state, day=DAY)
        self.assertEqual("success", result["status"], result)
        self.assertEqual(before, tree(self.workspace))
        self.assertFalse((self.state / "cards").exists())
        self.assertFalse((self.state / ".lock").exists())
        self.assertEqual(4, len(result["data"]["cards"]))

    def test_uncontained_line_is_rejected(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        real = boardrender.render_card

        def dropping(card: dict) -> str:
            lines = real(card).split("\n")
            if card["id"] == "I-1":
                lines = [line for line in lines if "more detail" not in line]
            return "\n".join(lines)

        with mock.patch.object(boardrender, "render_card", dropping):
            result = boardmigrate.migrate(self.state, day=DAY)
        self.assertEqual("rejected", result["status"])
        lost = result["data"]["uncontained"]
        self.assertEqual([{"source": "board.md:22", "text": "  more detail"}], lost)

    def test_symlinked_board_archive_needs_human(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        elsewhere = self.workspace / "elsewhere"
        elsewhere.mkdir()
        (self.state / "board_archive").symlink_to(elsewhere, target_is_directory=True)
        self.assertEqual("needs_human", boardmigrate.migrate(self.state, day=DAY)["status"])
        (self.state / "board_archive").unlink()
        self.put_archive("real.md", "x\n")
        (self.state / "board_archive" / "link.md").symlink_to(self.state / "board_archive" / "real.md")
        self.assertEqual("needs_human", boardmigrate.migrate(self.state, day=DAY)["status"])

    def test_workspace_shaped_board_has_no_uncontained_lines(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        result = boardmigrate.migrate(self.state, day=DAY)
        self.assertEqual("success", result["status"], result)
        self.assertEqual([], result["data"]["uncontained"])
        self.assertEqual([], result["data"]["text_loss"])
        plan = boardmigrate.build(WORKSPACE_BOARD, {}, DAY)
        card = cardstore.parse_card(dict(plan.cards)["CARDS-1.md"])
        self.assertEqual({"cap": "CAP-X", "track": "full", "epic": "EP-1", "next": "finish slice 4"}, card.fields)
        self.assertEqual("Cards in files", card.title)
        self.assertIn("  - diseño: new layout · after CARDS-0", card.body)
        self.assertIn("done", [cardstore.parse_card(text).status for path, text in plan.cards
                               if path.startswith("archive/")])
        self.assertEqual(["# Board", "", "> Preamble with `backticks` and a **note**.", ""], plan.view["preamble"])
        self.assertEqual(["_Done cards live in the archive._"], plan.view["sections"]["Done"])
        self.assertEqual([], plan.view["sections"]["Blocked"])

    def test_odd_merged_struck_and_duplicate_ids(self) -> None:
        text = (
            "# Board\n\n## In Progress\n\n- [A+B] merged card · track: full\n\n"
            "## Inbox\n\n- ~~[S-1]~~ struck card\n  struck body\n- [DUP] first\n  first body\n"
            "- [DUP] second · cap: C\n  second body\n\n## Done\n\n- [DUP] done copy\n"
        )
        self.put_board(text)
        result = boardmigrate.migrate(self.state, day=DAY)
        self.assertEqual("success", result["status"], result)
        self.assertEqual([{"id": "DUP", "lines": [11, 13, 18]}], result["data"]["duplicates"])
        plan = boardmigrate.build(text, {}, DAY)
        paths = dict(plan.cards)
        self.assertIn("A+B.md", paths)
        self.assertEqual("struck card", cardstore.parse_card(paths["S-1.md"]).title)
        dup = cardstore.parse_card(paths["DUP.md"])
        self.assertEqual("inbox", dup.status)
        self.assertEqual("first", dup.title)
        for expected in ("  - [DUP] second · cap: C", "  second body", "  - [DUP] done copy"):
            self.assertIn(expected, dup.body)

    def test_unknown_column_kept_as_inbox_with_column_field(self) -> None:
        text = "# Board\n\n## Inbox\n\n## Parked\n\nnote line\n\n- [P-1] parked card\n"
        self.put_board(text)
        result = boardmigrate.migrate(self.state, day=DAY)
        self.assertEqual("success", result["status"], result)
        self.assertEqual([{"id": "P-1", "column": "Parked"}], result["data"]["unknown_columns"])
        plan = boardmigrate.build(text, {}, DAY)
        card = cardstore.parse_card(dict(plan.cards)["P-1.md"])
        self.assertEqual("inbox", card.status)
        self.assertEqual({"column": "Parked"}, card.extra)
        self.assertEqual(["note line"], plan.view["sections"]["Parked"])


class TargetTest(MigrateCase):
    def test_target_writes_cards_and_passes_text_loss(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        self.put_archive("D-1.md", "archived detail\n")
        result = boardmigrate.migrate(self.state, self.out, day=DAY)
        self.assertEqual("success", result["status"], result)
        store = cardstore.CardStore(self.out)
        cards = store.cards(include_archive=True)
        self.assertEqual(4, len(cards))
        view = boardrender.load_view(self.out)
        self.assertIsNotNone(view)
        rendered = boardrender.render([card.to_render() for _, card in cards], view)
        earlier = hygiene.build_snapshot(self.state, WORKSPACE_BOARD)
        current = {"cards": hygiene.board_texts(rendered), "archive": {}}
        self.assertEqual([], hygiene.text_loss(earlier, current))
        self.assertTrue((self.out / "archive" / "D-1.md").is_file())
        self.assertIn("folded from board_archive/D-1.md", (self.out / "archive" / "D-1.md").read_text("utf-8"))

    def test_target_refuses_live_or_nonempty_dir(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        (self.workspace / ".claude").mkdir()
        (self.workspace / ".git").mkdir()
        full = Path(self._temp.name) / "full"
        full.mkdir()
        (full / "x.txt").write_text("x", encoding="utf-8")
        lone = Path(self._temp.name) / "lone"
        lone.mkdir()
        (lone / ".lock").write_text("", encoding="utf-8")
        link = Path(self._temp.name) / "link"
        link.symlink_to(full, target_is_directory=True)
        refused = [
            self.state / "cards", self.state, self.workspace / ".claude" / "x",
            self.workspace / ".git" / "cards", full, link, Path(self._temp.name) / "-x",
        ]
        before = tree(self.workspace)
        for target in refused:
            with self.subTest(target=str(target)):
                result = boardmigrate.migrate(self.state, target, day=DAY)
                self.assertEqual("rejected", result["status"], result)
        self.assertEqual(before, tree(self.workspace))
        self.assertEqual({"x.txt"}, {path.name for path in full.iterdir()})
        self.assertEqual("success", boardmigrate.migrate(self.state, lone, day=DAY)["status"])

    def test_target_refuses_claude_component(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        root = Path(self._temp.name).resolve()
        (root / ".claude").mkdir()
        before = tree(root)
        for target in (root / ".claude" / "cards", root / ".claude"):
            with self.subTest(target=str(target)):
                result = boardmigrate.migrate(self.state, target, day=DAY)
                self.assertEqual("rejected", result["status"], result)
        self.assertEqual(before, tree(root))

    def test_target_refuses_claude_after_symlink(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        root = Path(self._temp.name).resolve()
        (root / "real" / ".claude").mkdir(parents=True)
        (root / "link").symlink_to(root / "real" / ".claude", target_is_directory=True)
        before = tree(root)
        result = boardmigrate.migrate(self.state, root / "link" / "cards", day=DAY)
        self.assertEqual("rejected", result["status"], result)
        self.assertEqual(before, tree(root))

    def test_target_swapped_after_check_refused(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        root = Path(self._temp.name).resolve()
        (root / "real" / ".claude").mkdir(parents=True)
        (root / "link").symlink_to(root / "real" / ".claude", target_is_directory=True)
        before = tree(root)
        target = root / "link" / "cards"
        with mock.patch.object(boardmigrate, "_target_refusal", return_value=(target, None)):
            result = boardmigrate.migrate(self.state, target, day=DAY)
        self.assertEqual("rejected", result["status"], result)
        self.assertEqual("target", result["data"]["refused"][0]["id"])
        self.assertEqual(before, tree(root))
        self.assertEqual([], list((root / "real" / ".claude").iterdir()))

    def test_target_swapped_after_mkdir_removes_created_dir(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        with mock.patch.object(boardmigrate, "_recheck_target", return_value="forced"):
            result = boardmigrate.migrate(self.state, self.out, day=DAY)
        self.assertEqual("rejected", result["status"], result)
        self.assertFalse(self.out.exists())
        self.assertEqual("forced", result["data"]["refused"][0]["cause"])

    def test_target_symlink_loop_refused(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        root = Path(self._temp.name).resolve()
        (root / "l1").symlink_to(root / "l2")
        (root / "l2").symlink_to(root / "l1")
        before = tree(root)
        result = boardmigrate.migrate(self.state, root / "l1" / "cards", day=DAY)
        self.assertEqual("rejected", result["status"], result)
        self.assertEqual(before, tree(root))

    def test_target_under_symlinked_parent_into_state_dir_refused(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        link = Path(self._temp.name).resolve() / "link"
        link.symlink_to(self.state, target_is_directory=True)
        before = tree(self.workspace)
        result = boardmigrate.migrate(self.state, link / "new", day=DAY)
        self.assertEqual("rejected", result["status"], result)
        self.assertEqual(before, tree(self.workspace))
        self.assertFalse((self.state / "new").exists())
        self.assertFalse((self.state / "cards").exists())

    def test_file_name_collision_rejected_nothing_written(self) -> None:
        other = "A-B-" + hashlib.sha256(b"A/B").hexdigest()[:8]
        self.put_board(f"# Board\n\n## Inbox\n\n- [A/B] first\n- [{other}] second\n")
        result = boardmigrate.migrate(self.state, self.out, day=DAY)
        self.assertEqual("rejected", result["status"])
        self.assertEqual([{"path": other + ".md", "ids": ["A/B", other]}], result["data"]["collisions"])
        self.assertFalse(self.out.exists())

    def test_archive_folded_into_card_and_orphan_archived(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        self.put_archive("D-1.md", "# Old title\n- [x] a list item\n\nplain line\n")
        self.put_archive("GONE-7.md", "orphan text\n---\n")
        plan = boardmigrate.build(WORKSPACE_BOARD, {"D-1.md": "plain line\n", "GONE-7.md": "orphan text\n"}, DAY)
        paths = dict(plan.cards)
        folded = cardstore.parse_card(paths["archive/D-1.md"])
        self.assertIn(f"  - {DAY} folded from board_archive/D-1.md", folded.body)
        self.assertIn("  plain line", folded.body)
        orphan = cardstore.parse_card(paths["archive/GONE-7.md"])
        self.assertEqual(("GONE-7", "GONE-7", "done"), (orphan.id, orphan.title, orphan.status))
        self.assertEqual(f"  orphan text\n", orphan.body)
        result = boardmigrate.migrate(self.state, self.out, day=DAY)
        self.assertEqual("success", result["status"], result)
        self.assertEqual([], result["data"]["text_loss"])
        self.assertTrue((self.out / "archive" / "GONE-7.md").is_file())

    def test_live_board_archive_snapshot_untouched_with_target(self) -> None:
        self.put_board(WORKSPACE_BOARD)
        self.put_archive("D-1.md", "archived detail\n")
        hygiene.write_snapshot(self.state, hygiene.build_snapshot(self.state, WORKSPACE_BOARD))
        before = tree(self.workspace)
        result = boardmigrate.migrate(self.state, self.out, day=DAY)
        self.assertEqual("success", result["status"], result)
        self.assertEqual(before, tree(self.workspace))
        self.assertFalse((self.state / "cards").exists())
        self.assertTrue(os.path.isfile(self.out / "view.json"))


if __name__ == "__main__":
    unittest.main()
