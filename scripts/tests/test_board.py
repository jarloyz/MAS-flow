from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import board  # noqa: E402
import cardstore  # noqa: E402

DAY = "2026-01-02"
BAD_CHARS = ["\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", " ", " ", "\x07"]


def tree(path: Path) -> list[tuple[str, bytes | None]]:
    entries = []
    for current, dirs, files in os.walk(path):
        for name in sorted(dirs):
            entries.append((str(Path(current, name).relative_to(path)), None))
        for name in sorted(files):
            full = Path(current, name)
            entries.append((str(full.relative_to(path)), full.read_bytes()))
    return sorted(entries)


class BoardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.store = cardstore.CardStore(self.tmp / "cards")

    def add(self, card_id: str = "A-1", title: str = "Title", **fields: str) -> dict:
        result = board.add(self.store, card_id, title, fields, day=DAY)
        self.assertEqual(result["status"], "success", result)
        return result

    def live(self, card_id: str = "A-1") -> Path:
        return self.store.live_path(card_id)

    def assert_no_write(self, result: dict, status: str = "rejected") -> None:
        self.assertEqual(result["status"], status, result)


class AddTests(BoardTestCase):
    def test_add_creates_inbox_card(self) -> None:
        result = self.add("A-1", "Hello · world", cap="CAP-X-01", track="fast")
        self.assertEqual(result["data"]["id"], "A-1")
        card = self.store.read("A-1")[1]
        self.assertEqual(card.status, "inbox")
        self.assertEqual(card.title, "Hello · world")
        self.assertEqual(card.fields, {"cap": "CAP-X-01", "track": "fast"})
        self.assertEqual(result["data"]["path"], str(self.live("A-1")))

    def test_add_refuses_live_or_archived_id(self) -> None:
        self.add("A-1")
        self.add("A-2")
        board.close(self.store, "A-2", day=DAY)
        before = tree(self.tmp)
        for card_id in ("A-1", "A-2"):
            self.assert_no_write(board.add(self.store, card_id, "T", {}, day=DAY))
        self.assertEqual(tree(self.tmp), before)

    def test_add_refuses_bad_id_writes_nothing(self) -> None:
        self.add("A-1")
        before = tree(self.tmp)
        for bad in ("A/B", "a b", "-x", "--x", ""):
            self.assert_no_write(board.add(self.store, bad, "T", {}, day=DAY))
        self.assertEqual(tree(self.tmp), before)

    def test_add_refuses_unknown_field_or_bad_value(self) -> None:
        before = tree(self.tmp)
        self.assert_no_write(board.add(self.store, "B-1", "T", {"foo": "x"}, day=DAY))
        self.assert_no_write(board.add(self.store, "B-1", "T", {"cap": "a · b"}, day=DAY))
        self.assert_no_write(board.add(self.store, "B-1", "T", {"cap": ""}, day=DAY))
        self.assert_no_write(board.add(self.store, "B-1", "", {}, day=DAY))
        self.assert_no_write(board.add(self.store, "B-1", "T", {}, status="done", day=DAY))
        for char in BAD_CHARS:
            with self.subTest(char=repr(char)):
                self.assert_no_write(board.add(self.store, "B" + char + "1", "T", {}, day=DAY))
                self.assert_no_write(board.add(self.store, "B-1", "T" + char + "x", {}, day=DAY))
                self.assert_no_write(board.add(self.store, "B-1", "T", {"cap": "x" + char}, day=DAY))
        self.assertEqual(tree(self.tmp), before)


class NoteTests(BoardTestCase):
    def test_note_appends_one_dated_line(self) -> None:
        self.add()
        old = self.live().read_bytes()
        result = board.note(self.store, "A-1", "hello", day=DAY)
        self.assertEqual(result["status"], "success", result)
        new = self.live().read_bytes()
        self.assertTrue(new.startswith(old))
        self.assertEqual(new[len(old):], f"  - {DAY} hello\n".encode())

    def test_note_refuses_unknown_or_closed_card(self) -> None:
        self.add("A-1")
        self.add("A-2")
        board.close(self.store, "A-2", day=DAY)
        before = tree(self.tmp)
        self.assert_no_write(board.note(self.store, "NOPE", "x", day=DAY))
        self.assert_no_write(board.note(self.store, "A-2", "x", day=DAY))
        self.assert_no_write(board.note(self.store, "-A", "x", day=DAY))
        self.assert_no_write(board.note(self.store, "A-1", "  ", day=DAY))
        self.assertEqual(tree(self.tmp), before)

    def test_note_refuses_line_separators_no_write(self) -> None:
        self.add()
        before = tree(self.tmp)
        for char in BAD_CHARS:
            with self.subTest(char=repr(char)):
                self.assert_no_write(board.note(self.store, "A-1", "a" + char + "b", day=DAY))
                self.assert_no_write(board.note(self.store, "A-1", "a", day="d" + char))
        self.assertEqual(tree(self.tmp), before)


class SetTests(BoardTestCase):
    def test_set_changes_only_that_field(self) -> None:
        self.add("A-1", "T", cap="CAP-X-01", track="fast")
        board.note(self.store, "A-1", "keep me", day=DAY)
        old = self.live().read_text().split("\n")
        result = board.set_field(self.store, "A-1", "track=full")
        self.assertEqual(result["status"], "success", result)
        new = self.live().read_text().split("\n")
        self.assertEqual(len(old), len(new))
        diff = [(a, b) for a, b in zip(old, new) if a != b]
        self.assertEqual(diff, [("track: fast", "track: full")])

    def test_set_refuses_unknown_id_or_field(self) -> None:
        self.add()
        before = tree(self.tmp)
        for target, assignment in (("A-1", "status=done"), ("A-1", "id=Z"), ("A-1", "foo=x"),
                                   ("A-1", "track"), ("A-1", "track="), ("A-1", "cap=a · b"),
                                   ("A-1", "title="), ("NOPE", "track=fast"), ("-A", "track=fast")):
            with self.subTest(assignment=assignment, target=target):
                self.assert_no_write(board.set_field(self.store, target, assignment))
        self.assertEqual(tree(self.tmp), before)

    def test_set_splits_on_first_equals(self) -> None:
        self.add()
        board.set_field(self.store, "A-1", "title=a=b · c")
        self.assertEqual(self.store.read("A-1")[1].title, "a=b · c")


class MoveCloseTests(BoardTestCase):
    def test_move_changes_status_and_notes_it(self) -> None:
        self.add()
        result = board.move(self.store, "A-1", "ready", day=DAY)
        self.assertEqual(result["status"], "success", result)
        card = self.store.read("A-1")[1]
        self.assertEqual(card.status, "ready")
        self.assertIn(f"  - {DAY} moved inbox -> ready", card.body)

    def _between_find_and_write(self, mutate) -> None:
        real_update = cardstore.CardStore.update

        fired: list[bool] = []

        def update(store, card_id, change):
            if not fired:
                fired.append(True)
                mutate()
            return real_update(store, card_id, change)
        patcher = mock.patch.object(cardstore.CardStore, "update", update)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_move_notes_status_seen_under_the_lock(self) -> None:
        self.add()
        self._between_find_and_write(lambda: board.move(self.store, "A-1", "blocked", day=DAY))
        result = board.move(self.store, "A-1", "ready", day=DAY)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["data"]["from"], "blocked")
        card = self.store.read("A-1")[1]
        self.assertEqual(card.status, "ready")
        self.assertIn(f"  - {DAY} moved blocked -> ready", card.body)
        self.assertNotIn("moved inbox -> ready", card.body)

    def test_move_into_status_reached_meanwhile_is_rejected(self) -> None:
        self.add()
        self._between_find_and_write(lambda: board.move(self.store, "A-1", "ready", day=DAY))
        result = board.move(self.store, "A-1", "ready", day=DAY)
        self.assertEqual(result["status"], "rejected", result)
        card = self.store.read("A-1")[1]
        self.assertEqual(card.status, "ready")
        self.assertEqual(card.body.count("moved"), 1)

    def test_move_of_card_closed_meanwhile_is_rejected(self) -> None:
        self.add()
        self._between_find_and_write(lambda: board.close(self.store, "A-1", day=DAY))
        result = board.move(self.store, "A-1", "ready", day=DAY)
        self.assertEqual(result["status"], "rejected", result)
        self.assertFalse(self.live().exists())
        card = self.store.read("A-1")[1]
        self.assertEqual(card.status, "done")
        self.assertNotIn("moved", card.body)

    def test_move_refuses_invalid_status(self) -> None:
        self.add()
        before = tree(self.tmp)
        for status in ("done", "closed", "inbox", ""):
            with self.subTest(status=status):
                self.assert_no_write(board.move(self.store, "A-1", status, day=DAY))
        self.assert_no_write(board.move(self.store, "NOPE", "ready", day=DAY))
        self.assertEqual(tree(self.tmp), before)

    def test_close_moves_to_archive_done_with_note(self) -> None:
        self.add("A-1", "T", cap="CAP-X-01")
        body = self.store.read("A-1")[1].body
        result = board.close(self.store, "A-1", day=DAY)
        self.assertEqual(result["status"], "success", result)
        self.assertFalse(self.live().exists())
        archived = self.store.archive_path("A-1")
        self.assertEqual(result["data"]["path"], str(archived))
        card = cardstore.parse_card(archived.read_text())
        self.assertEqual(card.status, "done")
        self.assertTrue(card.body.startswith(body))
        self.assertTrue(card.body.endswith(f"  - {DAY} closed\n"))

    def test_close_refuses_unknown_or_closed(self) -> None:
        self.add()
        board.close(self.store, "A-1", day=DAY)
        before = tree(self.tmp)
        self.assert_no_write(board.close(self.store, "A-1", day=DAY))
        self.assert_no_write(board.close(self.store, "NOPE", day=DAY))
        self.assertEqual(tree(self.tmp), before)


class QueryTests(BoardTestCase):
    def test_query_filters_and_projects_fields(self) -> None:
        self.add("A-2", "Two", cap="CAP-X-01", track="fast")
        self.add("A-1", "One", cap="CAP-Y-01")
        self.add("A-3", "Three")
        board.move(self.store, "A-3", "ready", day=DAY)
        self.add("A-4", "Four")
        board.close(self.store, "A-4", day=DAY)
        rows = board.query(self.store)["data"]["cards"]
        self.assertEqual([row["id"] for row in rows], ["A-1", "A-2", "A-3"])
        self.assertEqual(rows[1], {"id": "A-2", "title": "Two", "status": "inbox",
                                   "cap": "CAP-X-01", "track": "fast"})
        self.assertEqual([r["id"] for r in board.query(self.store, status="ready")["data"]["cards"]], ["A-3"])
        self.assertEqual([r["id"] for r in board.query(self.store, status="done")["data"]["cards"]], ["A-4"])
        self.assertEqual(len(board.query(self.store, status="all")["data"]["cards"]), 4)
        by_cap = board.query(self.store, cap="CAP-X-01", fields=["id", "track", "owner"])
        self.assertEqual(by_cap["data"]["cards"], [{"id": "A-2", "track": "fast", "owner": None}])
        self.assertEqual(board.query(self.store, status="bogus")["status"], "rejected")
        json.dumps(board.query(self.store, status="all", notes=True))

    def test_query_notes_only_with_flag(self) -> None:
        self.add()
        board.note(self.store, "A-1", "hello", day=DAY)
        plain = board.query(self.store)["data"]["cards"][0]
        self.assertNotIn("notes", plain)
        with_notes = board.query(self.store, notes=True)["data"]["cards"][0]
        self.assertEqual(with_notes["notes"], [f"  - {DAY} created", f"  - {DAY} hello"])

    def test_query_on_missing_root_creates_nothing(self) -> None:
        before = tree(self.tmp)
        result = board.query(self.store, status="all")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data"]["cards"], [])
        self.assertEqual(tree(self.tmp), before)


class RefusalTests(BoardTestCase):
    def test_refusals_on_missing_root_create_nothing(self) -> None:
        before = tree(self.tmp)
        for result in (board.note(self.store, "NOPE", "x", day=DAY),
                       board.set_field(self.store, "NOPE", "track=fast"),
                       board.move(self.store, "NOPE", "ready", day=DAY),
                       board.close(self.store, "NOPE", day=DAY),
                       board.add(self.store, "a b", "T", {}, day=DAY)):
            self.assert_no_write(result)
        self.assertEqual(tree(self.tmp), before)
        self.assertFalse((self.tmp / "cards").exists())

    def test_store_in_unsafe_state_needs_human(self) -> None:
        self.add("A-1")
        self.add("A-2")
        board.close(self.store, "A-2", day=DAY)
        # the same card both live and archived
        self.live("A-2").write_bytes(self.store.archive_path("A-2").read_bytes())
        for result in (board.note(self.store, "A-2", "x", day=DAY), board.close(self.store, "A-2", day=DAY),
                       board.add(self.store, "A-2", "T", {}, day=DAY), board.query(self.store, status="all")):
            self.assert_no_write(result, "needs_human")
        self.live("A-2").unlink()
        # unreadable card file
        self.live("A-1").write_bytes(b"not a card")
        self.assert_no_write(board.note(self.store, "A-1", "x", day=DAY), "needs_human")
        self.assert_no_write(board.query(self.store), "needs_human")
        # symlinked store root
        link = self.tmp / "linked"
        link.symlink_to(self.tmp / "cards")
        linked = cardstore.CardStore(link)
        self.assert_no_write(board.note(linked, "A-1", "x", day=DAY), "needs_human")


if __name__ == "__main__":
    unittest.main()
