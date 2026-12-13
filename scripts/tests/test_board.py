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


class ClassifierSetTests(BoardTestCase):
    def raw(self, card_id: str = "A-1") -> bytes:
        return self.live(card_id).read_bytes()

    def test_set_sev_valid_stored_invalid_rejected(self) -> None:
        self.add()
        self.assertEqual(board.set_field(self.store, "A-1", "sev=high")["status"], "success")
        self.assertEqual(board.query(self.store, fields=["id", "sev"])["data"]["cards"],
                         [{"id": "A-1", "sev": "high"}])
        before = self.raw()
        for assignment in ("sev=bad", "sev=", "sev=a · b"):
            with self.subTest(assignment=assignment):
                self.assert_no_write(board.set_field(self.store, "A-1", assignment))
        self.assertEqual(self.raw(), before)

    def test_set_phase_only_from_phases(self) -> None:
        self.add()
        result = board.set_field(self.store, "A-1", "phase=cut", phases=["cut", "ship"])
        self.assertEqual(result["status"], "success", result)
        before = self.raw()
        for phases in (["ship"], None, "x"):
            with self.subTest(phases=phases):
                self.assert_no_write(board.set_field(self.store, "A-1", "phase=cut", phases=phases))
        self.assertEqual(self.raw(), before)

    def test_set_blocks_existing_ids_only(self) -> None:
        self.add("A-1")
        self.add("B-1")
        self.add("C-1")
        board.close(self.store, "C-1", day=DAY)
        before = self.raw()
        for assignment in ("blocks=NOPE", "blocks=A-1", "blocks=B-1,B-1"):
            with self.subTest(assignment=assignment):
                self.assert_no_write(board.set_field(self.store, "A-1", assignment))
        self.assertEqual(self.raw(), before)
        result = board.set_field(self.store, "A-1", "blocks=B-1, C-1")
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.store.read("A-1")[1].fields["blocks"], "B-1, C-1")

    def test_set_keeps_unknown_keys_byte_for_byte(self) -> None:
        self.add("A-1", "T", cap="CAP-X-01")
        path = self.live()
        lines = path.read_text().split("\n")
        lines.insert(1, "foo: 'a b'")
        lines.insert(2, "# a comment")
        path.write_text("\n".join(lines))
        old = path.read_text().split("\n")
        self.assertEqual(board.set_field(self.store, "A-1", "prio=2")["status"], "success")
        new = path.read_text().split("\n")
        self.assertIn("foo: 'a b'", new)
        self.assertIn("# a comment", new)
        diff = [line for line in new if line not in old]
        self.assertEqual(diff, ["prio: 2"])
        self.assertEqual([line for line in old if line not in new], [])

    def test_files_entry_separator_or_control_refused(self) -> None:
        before = tree(self.tmp)
        values = ["a.py · b.py"] + ["a.py, b" + char + ".py" for char in BAD_CHARS]
        for value in values:
            with self.subTest(add=value):
                self.assert_no_write(board.add(self.store, "A-1", "T", {"files": value}, day=DAY))
        self.assert_no_write(board.add(self.store, "A-1", "T", {"blocks": "A-1 · B-2"}, day=DAY))
        self.assertEqual(tree(self.tmp), before)
        self.add("A-1")
        raw = self.raw()
        for value in values:
            with self.subTest(set=value):
                self.assert_no_write(board.set_field(self.store, "A-1", "files=" + value))
        self.assertEqual(self.raw(), raw)

    def test_add_validates_classifier_fields(self) -> None:
        result = board.add(self.store, "A-1", "T", {"sev": "bad"}, day=DAY)
        self.assert_no_write(result)
        self.assertFalse((self.tmp / "cards").exists())
        ok = board.add(self.store, "A-1", "T", {"sev": "high", "prio": "3"}, day=DAY)
        self.assertEqual(ok["status"], "success", ok)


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


class ClosesTests(BoardTestCase):
    def test_set_closes_records_ids(self) -> None:
        for name in ("S", "X", "Y"):
            self.add(name)
        result = board.set_field(self.store, "S", "closes=X,  Y", day=DAY)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["data"]["value"], "X, Y")
        self.assertEqual(result["data"]["written"], [str(self.live("S"))])
        card = self.store.read("S")[1]
        self.assertEqual(card.fields["closes"], "X, Y")
        self.assertIn(f"  - {DAY} closes: X, Y", card.body)

    def test_add_with_closes(self) -> None:
        self.add("X")
        self.add("Y")
        board.close(self.store, "Y", day=DAY)
        result = board.add(self.store, "S", "T", {"closes": "X ,Y"}, day=DAY)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.store.read("S")[1].fields["closes"], "X, Y")
        self.assertEqual(result["data"]["written"], [str(self.live("S"))])

    def test_closes_refuses_unknown_self_or_duplicate_id(self) -> None:
        self.add("S")
        self.add("X")
        before = tree(self.tmp)
        for value, named in (("NOPE", "NOPE"), ("S", "S"), ("X,X", "X"), ("X,", "empty"),
                             ("-X", "-X"), ("X,a/b", "a/b")):
            with self.subTest(value=value):
                result = board.set_field(self.store, "S", "closes=" + value, day=DAY)
                self.assert_no_write(result)
                self.assertIn(named, result["summary"])
                if value != "S":
                    self.assert_no_write(board.add(self.store, "N", "T", {"closes": value}, day=DAY))
        self.assertEqual(tree(self.tmp), before)

    def test_replace_and_clear_closes_keep_old_value_in_text(self) -> None:
        for name in ("S", "X", "Y"):
            self.add(name)
        board.set_field(self.store, "S", "closes=X", day=DAY)
        board.set_field(self.store, "S", "closes=Y", day=DAY)
        cleared = board.set_field(self.store, "S", "closes=", day=DAY)
        self.assertEqual(cleared["status"], "success", cleared)
        self.assertEqual(cleared["data"]["value"], "")
        card = self.store.read("S")[1]
        self.assertNotIn("closes", card.fields)
        for line in ("closes: X", "closes: X -> Y", "closes cleared: Y"):
            self.assertIn(f"  - {DAY} {line}", card.body)
        self.assert_no_write(board.set_field(self.store, "S", "closes=", day=DAY))
        self.assert_no_write(board.set_field(self.store, "S", "track=", day=DAY))
        result = board.close(self.store, "S", day=DAY)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["data"]["closed"], ["S"])
        self.assertTrue(self.live("X").exists() and self.live("Y").exists())


class CloseEvidenceTests(BoardTestCase):
    def setup_cards(self) -> None:
        self.add("X")
        board.note(self.store, "X", "earlier", day=DAY)
        self.add("Y")
        self.add("S")
        board.set_field(self.store, "S", "closes=X,Y", day=DAY)

    def test_close_with_closes_needs_evidence(self) -> None:
        self.setup_cards()
        before = tree(self.tmp)
        self.assert_no_write(board.close(self.store, "S", day=DAY))
        self.assert_no_write(board.close(self.store, "S", day=DAY, evidence="  "))
        self.assertEqual(tree(self.tmp), before)

    def test_close_with_evidence_closes_listed_cards(self) -> None:
        self.setup_cards()
        result = board.close(self.store, "S", day=DAY, evidence="tests green")
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["data"]["closed"], ["S", "X", "Y"])
        self.assertEqual(result["data"]["already_closed"], [])
        self.assertEqual(len(result["data"]["written"]), 3)
        for name in ("S", "X", "Y"):
            self.assertFalse(self.live(name).exists())
            self.assertEqual(self.store.read(name)[1].status, "done")
        self.assertIn(f"  - {DAY} closed: tests green", self.store.read("S")[1].body)
        x_body = self.store.read("X")[1].body
        self.assertIn(f"  - {DAY} closed by S: tests green", x_body)
        self.assertIn(f"  - {DAY} earlier", x_body)
        self.assertIn("closed by S", self.store.read("Y")[1].body)

    def test_close_evidence_without_closes(self) -> None:
        self.add("S")
        result = board.close(self.store, "S", day=DAY, evidence="proof")
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["data"]["closed"], ["S"])
        self.assertIn(f"  - {DAY} closed: proof", self.store.read("S")[1].body)

    def test_close_skips_already_closed_target(self) -> None:
        self.setup_cards()
        board.close(self.store, "X", day=DAY)
        before = self.store.archive_path("X").read_bytes()
        result = board.close(self.store, "S", day=DAY, evidence="proof")
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["data"]["already_closed"], ["X"])
        self.assertEqual(result["data"]["closed"], ["S", "Y"])
        self.assertEqual(self.store.archive_path("X").read_bytes(), before)

    def test_close_refuses_closes_changed_before_lock(self) -> None:
        self.setup_cards()
        real = cardstore.CardStore.archive_many
        snapshot: list = []

        def archive_many(store, changes):
            path = self.live("S")
            path.write_text(cardstore.set_field(path.read_text(), "closes", "X"))
            snapshot.append(tree(self.tmp))
            return real(store, changes)
        with mock.patch.object(cardstore.CardStore, "archive_many", archive_many):
            result = board.close(self.store, "S", day=DAY, evidence="proof")
        self.assert_no_write(result)
        self.assertEqual(tree(self.tmp), snapshot[0])

    def test_close_refuses_hand_edited_bad_closes(self) -> None:
        self.add("S")
        path = self.live("S")
        for bad in ("S", "NOPE", "S2,,X", "a/b"):
            with self.subTest(bad=bad):
                path.write_text(cardstore.set_field(path.read_text(), "closes", bad))
                before = tree(self.tmp)
                self.assert_no_write(board.close(self.store, "S", day=DAY, evidence="p"))
                self.assertEqual(tree(self.tmp), before)

    def test_evidence_refuses_format_chars(self) -> None:
        self.setup_cards()
        before = tree(self.tmp)
        for evidence in ("a\u202eb", "a\u200bb", "a\nb"):
            with self.subTest(evidence=evidence):
                self.assert_no_write(board.close(self.store, "S", day=DAY, evidence=evidence))
        self.assertEqual(tree(self.tmp), before)


class FollowupTests(BoardTestCase):
    def test_followup_creates_then_appends(self) -> None:
        first = board.followup(self.store, "HU-1", "T1", {"cap": "CAP-X-01"}, day=DAY, sev="med")
        self.assertEqual(first["status"], "success", first)
        self.assertEqual(first["data"]["written"], [str(self.live("HU-1-FOLLOWUPS"))])
        second = board.followup(self.store, "HU-1", "T2", {"cap": "CAP-X-01"}, day=DAY, sev="med")
        self.assertEqual(second["status"], "success", second)
        card = self.store.read("HU-1-FOLLOWUPS")[1]
        self.assertEqual(card.status, "inbox")
        self.assertEqual(card.title, "Follow-ups of HU-1")
        self.assertEqual(card.fields, {"cap": "CAP-X-01"})
        self.assertLess(card.body.index("T1"), card.body.index("T2"))
        self.assertEqual(len(board.query(self.store, status="all")["data"]["cards"]), 1)

    def test_followup_create_race_appends(self) -> None:
        real = cardstore.CardStore.create

        def create(store, card_id, text):
            rival = cardstore.append_note(cardstore.format_card(card_id, "Follow-ups of HU-1", "inbox", {}),
                                          "created", DAY)
            real(store, card_id, rival)
            raise cardstore.CardError("a card file named x already exists")
        with mock.patch.object(cardstore.CardStore, "create", create):
            result = board.followup(self.store, "HU-1", "T1", day=DAY, sev="med")
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(self.store.read("HU-1-FOLLOWUPS")[1].body.count("T1"), 1)

    def test_followup_other_create_error_needs_human(self) -> None:
        with mock.patch.object(cardstore.CardStore, "create", side_effect=cardstore.CardError("boom")):
            self.assert_no_write(board.followup(self.store, "HU-1", "T1", day=DAY, sev="med"), "needs_human")

    def test_followup_refuses_bad_story(self) -> None:
        for story in ("", "-x", "a/b", "..", ".x"):
            with self.subTest(story=story):
                self.assert_no_write(board.followup(self.store, story, "T", day=DAY, sev="med"))
        self.assertFalse((self.tmp / "cards").exists())
        self.add("A-1")
        before = tree(self.tmp)
        self.assert_no_write(board.followup(self.store, "-x", "T", day=DAY, sev="med"))
        self.assertEqual(tree(self.tmp), before)

    def test_followup_refuses_bad_text_and_fields(self) -> None:
        for text in ("a\u202eb", "a\nb", " "):
            self.assert_no_write(board.followup(self.store, "HU-1", text, day=DAY, sev="med"))
        self.assert_no_write(board.followup(self.store, "HU-1", "T", {"owner": "x"}, day=DAY, sev="med"))
        self.assertFalse((self.tmp / "cards").exists())

    def test_followup_refuses_archived_card_and_field_mismatch(self) -> None:
        board.followup(self.store, "HU-1", "T1", {"cap": "CAP-X-01"}, day=DAY, sev="med")
        before = tree(self.tmp)
        self.assert_no_write(board.followup(self.store, "HU-1", "T2", {"cap": "CAP-Y-01"}, day=DAY, sev="med"))
        self.assertEqual(tree(self.tmp), before)
        board.close(self.store, "HU-1-FOLLOWUPS", day=DAY)
        before = tree(self.tmp)
        self.assert_no_write(board.followup(self.store, "HU-1", "T2", day=DAY, sev="med"))
        self.assertEqual(tree(self.tmp), before)

    def test_followup_requires_valid_sev(self) -> None:
        for sev in (None, "critical", "low", "info", ""):
            with self.subTest(sev=sev):
                self.assert_no_write(board.followup(self.store, "HU-1", "T", day=DAY, sev=sev))
        self.assertFalse((self.tmp / "cards").exists())

    def test_followup_refuses_closing_words(self) -> None:
        for text in ("resolved later", "Duplicado of X"):
            with self.subTest(text=text):
                self.assert_no_write(board.followup(self.store, "HU-1", text, day=DAY, sev="med"))
        self.assertFalse((self.tmp / "cards").exists())

    def test_followup_refuses_unsafe_text(self) -> None:
        for text in ("a · b", "sev: low", "SEV: low", "it's", "a`b", "a$b", "a\\b"):
            with self.subTest(text=text):
                self.assert_no_write(board.followup(self.store, "HU-1", text, day=DAY, sev="high"))
        self.assertFalse((self.tmp / "cards").exists())

    def test_followup_note_carries_sev(self) -> None:
        board.followup(self.store, "HU-1", "check the thing", day=DAY, sev="med")
        self.assertIn("sev: med · check the thing", self.store.read("HU-1-FOLLOWUPS")[1].body)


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
