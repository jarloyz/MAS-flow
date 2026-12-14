from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import board  # noqa: E402
import boardmigrate  # noqa: E402
import boardrender  # noqa: E402
import boardview  # noqa: E402
import cardstore  # noqa: E402
import hygiene  # noqa: E402
import state  # noqa: E402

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

    def test_migrate_keeps_classifier_and_repeated_segments(self) -> None:
        text = ("# Board\n\n## Inbox\n\n- [K-1] head · sev: med · first text · sev: med · second text"
                " · cap: CAP-A-01 · cap: CAP-B-01\n")
        self.put_board(text)
        result = boardmigrate.migrate(self.state, day=DAY)
        self.assertEqual("success", result["status"], result)
        self.assertEqual([], result["data"]["uncontained"])
        self.assertEqual([], result["data"]["text_loss"])
        plan = boardmigrate.build(text, {}, DAY)
        card = cardstore.parse_card(dict(plan.cards)["K-1.md"])
        self.assertEqual("CAP-A-01", card.fields["cap"])
        self.assertNotIn("sev", card.fields)
        self.assertEqual(2, card.title.count("sev: med"))
        self.assertIn("cap: CAP-B-01", card.title)
        result = boardmigrate.migrate(self.state, self.out, day=DAY)
        self.assertEqual("success", result["status"], result)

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


class ApplyTest(MigrateCase):
    """`apply`: proof first, confirmation, create-only writes under the card lock, rollback by identity."""

    def setUp(self) -> None:
        super().setUp()
        self.reset()

    def reset(self, board_text: str = WORKSPACE_BOARD) -> None:
        shutil.rmtree(self.state)
        self.state.mkdir(parents=True)
        self.put_board(board_text)
        self.put_archive("D-1.md", "archived detail\n")
        hygiene.accept(self.state, {}, [], hygiene.enabled_rules({}), [], "seed", board_text=board_text)

    @property
    def cards(self) -> Path:
        return self.state / "cards"

    def events(self) -> list[dict]:
        return [event for event in state.read_events(self.state) if event.get("mode") == "board_migrate"]

    def backups(self) -> list[Path]:
        return sorted(self.state.glob("board.pre-cards-*.md"))

    def apply(self, confirm=None, **kwargs) -> dict:
        confirm = confirm if confirm is not None else (lambda expected, question: True)
        return boardmigrate.apply(self.state, confirm, day=DAY, **kwargs)

    def assert_refused_untouched(self, result: dict, called: list) -> None:
        self.assertEqual("rejected", result["status"], result)
        self.assertEqual([], called)
        self.assertEqual([], self.events())
        self.assertEqual([], self.backups())

    def test_apply_writes_cards_view_backup_and_snapshot(self) -> None:
        old = (self.state / "board.md").read_bytes()
        result = self.apply()
        self.assertEqual("success", result["status"], result)
        self.assertEqual(boardview.expected(self.state), (self.state / "board.md").read_text("utf-8"))
        self.assertTrue(boardview.is_active(self.state))
        self.assertEqual([old], [path.read_bytes() for path in self.backups()])
        self.assertEqual("verified", hygiene.snapshot_state(self.state)[0])
        events = self.events()
        self.assertEqual(1, len(events))
        self.assertEqual("migrated", events[0]["outcome"])
        self.assertEqual(4, events[0]["cards"])
        self.assertRegex(events[0]["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertIsNone(events[0]["story"])
        self.assertTrue((self.cards / "archive" / "D-1.md").is_file())

    def test_apply_writes_only_through_create_new(self) -> None:
        recorded: list[Path] = []
        real = cardstore.CardStore.create_new

        def recording(store, path, text):
            recorded.append(path)
            return real(store, path, text)

        def forbidden(*args, **kwargs):
            raise AssertionError("apply must write only through create_new")

        with mock.patch.object(cardstore.CardStore, "create_new", recording), \
                mock.patch.object(cardstore.CardStore, "write", forbidden), \
                mock.patch.object(cardstore.CardStore, "create", forbidden):
            result = self.apply()
        self.assertEqual("success", result["status"], result)
        planned = {self.cards / path for path, _ in boardmigrate.build(WORKSPACE_BOARD, {"D-1.md": "archived detail\n"}, DAY).cards}
        self.assertEqual(planned | {self.cards / "view.json"}, set(recorded))

    def test_apply_keeps_existing_followup_cards(self) -> None:
        board.followup(cardstore.CardStore(self.cards), "X", "a note", {}, sev="med")
        kept = (self.cards / "X-FOLLOWUPS.md").read_bytes()
        result = self.apply()
        self.assertEqual("success", result["status"], result)
        self.assertEqual(kept, (self.cards / "X-FOLLOWUPS.md").read_bytes())
        self.assertIn("[X-FOLLOWUPS]", (self.state / "board.md").read_text("utf-8"))

    def _failing_second_create(self, error: BaseException):
        real = cardstore.CardStore.create_new
        calls: list[Path] = []

        def wrapper(store, path, text):
            calls.append(path)
            if len(calls) == 2:
                raise error
            return real(store, path, text)

        return mock.patch.object(cardstore.CardStore, "create_new", wrapper)

    def _own_files(self) -> set[str]:
        return {name for name in tree(self.cards) if name != ".lock"}

    def test_keyboard_interrupt_mid_write_rolls_back_and_reraises(self) -> None:
        board.followup(cardstore.CardStore(self.cards), "X", "a note", {}, sev="med")
        before = tree(self.state)
        before_cards = self._own_files()
        with self._failing_second_create(KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.apply()
        self.assertEqual(before_cards, self._own_files())
        self.assertFalse((self.cards / "view.json").exists())
        self.assertFalse((self.cards / "archive").exists())
        after = tree(self.state)
        for name, content in before.items():
            self.assertEqual(content, after.get(name), name)
        self.assertEqual([], self.events())

    def test_exception_mid_write_still_returns_rolled_back_envelope(self) -> None:
        board.followup(cardstore.CardStore(self.cards), "X", "a note", {}, sev="med")
        before_cards = self._own_files()
        with self._failing_second_create(OSError("disk full")):
            result = self.apply()
        self.assertEqual("needs_human", result["status"], result)
        self.assertTrue(result["summary"].startswith("migration rolled back"), result)
        self.assertEqual(before_cards, self._own_files())
        self.assertFalse((self.cards / "archive").exists())

    def test_apply_proves_before_asking(self) -> None:
        called: list = []

        def confirm(expected: str, question: str) -> bool:
            called.append(expected)
            return True

        real = boardrender.render_card

        def dropping(card: dict) -> str:
            return "\n".join(line for line in real(card).split("\n") if "more detail" not in line)

        def run_dropping() -> dict:
            with mock.patch.object(boardrender, "render_card", dropping):
                return self.apply(confirm)

        def store_card_in_board() -> dict:
            self.reset(WORKSPACE_BOARD + "- [Z-FOLLOWUPS] already here\n")
            board.followup(cardstore.CardStore(self.cards), "Z", "n", {}, sev="med")
            return self.apply(confirm)

        def unverified() -> dict:
            (self.state / "board_snapshot.json").unlink()
            return self.apply(confirm)

        def view_json() -> dict:
            self.cards.mkdir()
            (self.cards / "view.json").write_text("{}", encoding="utf-8")
            return self.apply(confirm)

        def foreign_entry() -> dict:
            self.cards.mkdir()
            (self.cards / "I-1.md.tmp").write_text("x", encoding="utf-8")
            return self.apply(confirm)

        def other_store_card() -> dict:
            cardstore.CardStore(self.cards).create("S-1", cardstore.format_card("S-1", "t", "inbox", {}, ""))
            return self.apply(confirm)

        cases = {"uncontained": run_dropping, "store card in board": store_card_in_board,
                 "unverified snapshot": unverified, "view.json": view_json, "foreign entry": foreign_entry,
                 "store card that is not a followup": other_store_card}
        for name, case in cases.items():
            with self.subTest(case=name):
                self.reset()
                result = case()
                self.assert_refused_untouched(result, called)
        self.reset()
        self.cards.mkdir()
        (self.cards / "I-1.md.tmp").write_text("x", encoding="utf-8")
        self.assertIn("I-1.md.tmp", self.apply(confirm)["summary"])

    def test_apply_refuses_store_card_in_board(self) -> None:
        self.reset(WORKSPACE_BOARD + "- [Z-FOLLOWUPS] already here\n")
        board.followup(cardstore.CardStore(self.cards), "Z", "n", {}, sev="med")
        before = tree(self.workspace)
        result = self.apply()
        self.assertEqual("rejected", result["status"], result)
        self.assertIn("also on board.md", result["summary"])
        self.assertEqual(before, tree(self.workspace))
        self.assertEqual([], self.events())

    def test_apply_refuses_failed_proof_writes_nothing(self) -> None:
        before = tree(self.workspace)
        real = boardrender.render_card

        def dropping(card: dict) -> str:
            return "\n".join(line for line in real(card).split("\n") if "more detail" not in line)

        with mock.patch.object(boardrender, "render_card", dropping):
            result = self.apply()
        self.assertEqual("rejected", result["status"], result)
        self.assertEqual(1, len(result["data"]["uncontained"]))
        self.assertEqual(before, tree(self.workspace))
        self.assertEqual([], self.events())

    def test_apply_refuses_wrong_or_missing_confirmation(self) -> None:
        before = tree(self.workspace)
        asked: list[tuple[str, str]] = []

        def answering(value):
            def confirm(expected: str, question: str):
                asked.append((expected, question))
                return value
            return confirm

        for value in (False, None, 1, "MIGRATE 4"):
            with self.subTest(answer=value):
                result = boardmigrate.apply(self.state, answering(value), day=DAY)
                self.assertEqual("rejected", result["status"], result)
        self.assertEqual({"MIGRATE 4"}, {expected for expected, _ in asked})
        missing = boardmigrate.apply(self.state, None, day=DAY)
        self.assertEqual("rejected", missing["status"], missing)
        self.assertIn("needs a terminal", missing["summary"])
        self.assertEqual(before, tree(self.workspace))
        self.assertEqual([], self.events())

    def test_apply_refuses_unverified_snapshot(self) -> None:
        for name, damage in (("missing", lambda: (self.state / "board_snapshot.json").unlink()),
                             ("altered", lambda: (self.state / "board_snapshot.json").write_text("{}", encoding="utf-8"))):
            with self.subTest(snapshot=name):
                self.reset()
                damage()
                before = tree(self.workspace)
                result = self.apply()
                self.assertEqual("rejected", result["status"], result)
                self.assertIn("snapshot", result["summary"])
                self.assertEqual(before, tree(self.workspace))
                self.assertEqual([], self.events())

    def test_apply_refuses_board_or_store_changed_during_confirm(self) -> None:
        def edit_board() -> None:
            with (self.state / "board.md").open("a", encoding="utf-8") as handle:
                handle.write("  an extra line\n")

        def planted_card() -> None:
            self.cards.mkdir(exist_ok=True)
            (self.cards / "I-1.md").write_text("mine\n", encoding="utf-8")

        def planted_view() -> None:
            self.cards.mkdir(exist_ok=True)
            (self.cards / "view.json").write_text("{}", encoding="utf-8")

        def edit_archive() -> None:
            (self.state / "board_archive" / "D-1.md").write_text("edited\n", encoding="utf-8")

        def add_archive() -> None:
            self.put_archive("NEW.md", "new\n")

        for name, change in (("board", edit_board), ("planted card", planted_card), ("view.json", planted_view),
                             ("archive edit", edit_archive), ("archive add", add_archive)):
            with self.subTest(change=name):
                self.reset()

                def confirm(expected: str, question: str) -> bool:
                    change()
                    return True

                result = self.apply(confirm)
                self.assertEqual("rejected", result["status"], result)
                self.assertIn("changed during confirmation", result["summary"])
                self.assertEqual(["changed_during_confirm"], [event["outcome"] for event in self.events()])
                self.assertEqual(0, self.events()[0]["cards"])
                files = {str(path.relative_to(self.cards)) for path in self.cards.rglob("*") if path.is_file()}
                self.assertLessEqual(files, {".lock", "I-1.md", "view.json"})
                self.assertFalse((self.cards / "archive").exists())
                self.assertFalse((self.cards / "CARDS-1.md").exists())
                self.assertIn(str(self.cards), result["data"]["leftovers"])
                self.assertIn(str(self.backups()[0]), result["data"]["leftovers"])
                if name == "planted card":
                    self.assertEqual("mine\n", (self.cards / "I-1.md").read_text("utf-8"))
                if name == "view.json":
                    self.assertEqual("{}", (self.cards / "view.json").read_text("utf-8"))
        self.reset()
        stamps = iter(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=second) for second in range(100))
        with mock.patch.object(boardmigrate, "_utcnow", lambda: next(stamps)):
            changed = self.apply(lambda expected, question: edit_board() or True)
            asked: list[str] = []
            second = self.apply(lambda expected, question: asked.append(expected) or False)
        self.assertEqual("rejected", changed["status"])
        self.assertEqual(["MIGRATE 4"], asked)
        self.assertEqual("rejected", second["status"])
        self.assertIn("not confirmed", second["summary"])

    def test_apply_refuses_planted_or_symlinked_view_json(self) -> None:
        elsewhere = self.workspace / "elsewhere.json"
        elsewhere.write_text("outside\n", encoding="utf-8")

        def plant_regular() -> None:
            self.cards.mkdir(exist_ok=True)
            (self.cards / "view.json").write_text("{}", encoding="utf-8")

        def plant_link() -> None:
            self.cards.mkdir(exist_ok=True)
            (self.cards / "view.json").symlink_to(elsewhere)

        for name, plant in (("regular", plant_regular), ("symlink", plant_link)):
            for when in ("before", "from the confirmation"):
                with self.subTest(kind=name, when=when):
                    self.reset()
                    called: list = []
                    if when == "before":
                        plant()
                        result = self.apply(lambda expected, question: called.append(expected) or True)
                        self.assertEqual([], called)
                        self.assertIn("already migrated", result["summary"])
                    else:
                        def confirm(expected: str, question: str) -> bool:
                            plant()
                            return True

                        result = self.apply(confirm)
                        self.assertIn("changed during confirmation", result["summary"])
                    self.assertEqual("rejected", result["status"], result)
                    self.assertEqual("outside\n", elsewhere.read_text("utf-8"))
                    link = self.cards / "view.json"
                    self.assertEqual(name == "symlink", link.is_symlink())
                    self.assertEqual("{}" if name == "regular" else "outside\n", link.read_text("utf-8"))

    def test_apply_rolls_back_on_readback_mismatch(self) -> None:
        old = (self.state / "board.md").read_bytes()
        with mock.patch.object(boardmigrate, "_read_back", return_value="forced mismatch"):
            result = self.apply()
        self.assertEqual("needs_human", result["status"], result)
        self.assertEqual(old, (self.state / "board.md").read_bytes())
        self.assertEqual({".lock"}, {path.name for path in self.cards.iterdir()})
        self.assertEqual(["rolled_back"], [event["outcome"] for event in self.events()])
        self.assertIn(str(self.cards), result["data"]["leftovers"])
        self.assertEqual([old], [path.read_bytes() for path in self.backups()])

        self.reset()

        def swap(*args, **kwargs):
            (self.cards / "I-1.md").unlink()
            (self.cards / "I-1.md").write_text("foreign\n", encoding="utf-8")
            return "forced mismatch"

        with mock.patch.object(boardmigrate, "_read_back", swap):
            result = self.apply()
        self.assertEqual("needs_human", result["status"], result)
        self.assertEqual({".lock", "I-1.md"}, {path.name for path in self.cards.iterdir()})
        self.assertEqual("foreign\n", (self.cards / "I-1.md").read_text("utf-8"))
        self.assertEqual(old, (self.state / "board.md").read_bytes())
        self.assertIn(str(self.backups()[0]), result["data"]["leftovers"])

    def test_apply_event_story_is_ascii_and_clipped(self) -> None:
        result = self.apply(story="é\n" + "x" * 400)
        self.assertEqual("success", result["status"], result)
        raw = (self.state / "events.jsonl").read_bytes()
        raw.decode("ascii")
        story = self.events()[0]["story"]
        self.assertEqual(300, len(story))
        self.assertTrue(story.startswith("é x"))
        self.assertIsNotNone(re.match(r"^\d{8}T\d{6}$", self.backups()[0].stem[len("board.pre-cards-"):]))


if __name__ == "__main__":
    unittest.main()
