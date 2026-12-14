from __future__ import annotations

import contextlib
import fcntl
import multiprocessing
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cardstore  # noqa: E402
import state  # noqa: E402
from cardstore import CardError, CardStore  # noqa: E402

CARD = (
    "---\nid: A-1\ntitle: First card\nstatus: ready\ncap: CAP-X-01\ntrack: fast\n"
    "# a comment\nweird_key:   keep  me \n---\nBody line one.\n\n  - 2026-01-01 older note\n"
)


def card_text(card_id: str = "A-1", status: str = "ready", title: str = "T") -> str:
    return cardstore.format_card(card_id, title, status, {})


def _append_worker(root: str, count: int, tag: str) -> None:
    store = CardStore(Path(root))
    for number in range(count):
        store.update("A-1", lambda text, n=number: cardstore.append_note(text, f"{tag}{n}", "2026-02-02"))


class CardstoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "cards"

    def make(self, card_id: str = "A-1", status: str = "ready") -> CardStore:
        store = CardStore(self.root)
        store.create(card_id, card_text(card_id, status))
        return store

    # codec ------------------------------------------------------------------

    def test_parse_reads_english_fields_and_body(self) -> None:
        card = cardstore.parse_card(CARD)
        self.assertEqual((card.id, card.title, card.status), ("A-1", "First card", "ready"))
        self.assertEqual(card.fields, {"cap": "CAP-X-01", "track": "fast"})
        self.assertEqual(card.extra, {"weird_key": "keep  me"})
        self.assertEqual(card.body, "Body line one.\n\n  - 2026-01-01 older note\n")
        self.assertEqual(card.to_render()["fields"], {"cap": "CAP-X-01", "track": "fast"})

    def test_unknown_fields_survive_set_field(self) -> None:
        changed = cardstore.set_field(CARD, "track", "full")
        self.assertIn("track: full\n", changed)
        self.assertIn("# a comment\nweird_key:   keep  me \n", changed)
        inserted = cardstore.set_field(CARD, "owner", "ana")
        self.assertIn("weird_key:   keep  me \nowner: ana\n---\n", inserted)
        self.assertEqual(cardstore.parse_card(inserted).fields["owner"], "ana")

    def test_quoted_values_round_trip(self) -> None:
        values = ['a "q" b', "back\\slash", "a: b", "a#b", "a · b", "-lead", "null", "~", '"x', "'x",
                  "a #b", " edge", "edge ", "", "'q'", '"d"', "''", "naïve", "[x, y]"]
        for value in values:
            with self.subTest(value=value):
                text = cardstore.format_card("A-1", value, "ready", {"next": value})
                card = cardstore.parse_card(text)
                self.assertEqual((card.title, card.fields.get("next", "")), (value, value))
        self.assertIsNone(cardstore.decode_value("null"))
        self.assertEqual(cardstore.decode_value("'it''s'"), "it's")

    def test_set_field_keeps_body_bytes(self) -> None:
        body = CARD.split("\n---\n", 1)[1]
        changed = cardstore.set_field(CARD, "title", "New: title")
        self.assertTrue(changed.endswith("\n---\n" + body))
        self.assertEqual(cardstore.set_field(CARD, "status", "done").split("\n---\n", 1)[1], body)
        with self.assertRaises(CardError):
            cardstore.set_field(CARD, "status", "nope")
        with self.assertRaises(CardError):
            cardstore.set_field(CARD, "id", "B")
        with self.assertRaises(CardError):
            cardstore.set_field(CARD, "title", "a\nb")

    def test_append_note_keeps_previous_bytes(self) -> None:
        noted = cardstore.append_note(CARD, "new · note", "2026-03-03")
        self.assertTrue(noted.startswith(CARD))
        self.assertEqual(noted[len(CARD):], "  - 2026-03-03 new · note\n")
        bare = cardstore.append_note("x", "n", "d")
        self.assertEqual(bare, "x\n  - d n\n")
        for bad in ("a\nb", "a b", "a\x00b", ""):
            with self.assertRaises(CardError):
                cardstore.append_note(CARD, bad, "2026-03-03")

    def test_parse_refuses_bad_front_matter(self) -> None:
        good = "---\nid: A\ntitle: T\nstatus: ready\n---\n"
        cardstore.parse_card(good)
        cases = {
            "unclosed": "---\nid: A\ntitle: T\nstatus: ready\n",
            "no front matter": "id: A\n",
            "missing key": "---\nid: A\nstatus: ready\n---\n",
            "bad status": "---\nid: A\ntitle: T\nstatus: wip\n---\n",
            "duplicate": "---\nid: A\ntitle: T\ntitle: U\nstatus: ready\n---\n",
            "no colon": "---\nid: A\ntitle: T\nstatus: ready\njunk\n---\n",
            "empty id": "---\nid:\ntitle: T\nstatus: ready\n---\n",
            "bad quote": '---\nid: A\ntitle: "T\\q"\nstatus: ready\n---\n',
        }
        for sep in ("\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", " ", " ", "\x00", "\t"):
            cases["sep " + repr(sep)] = good.replace("title: T", f"title: a{sep}b")
        for name, text in cases.items():
            with self.subTest(name=name), self.assertRaises(CardError):
                cardstore.parse_card(text)

    # files ------------------------------------------------------------------

    def test_odd_id_file_names_do_not_collide(self) -> None:
        names = {cardstore.file_name(i) for i in ("A/B", "A_B", "A-B")}
        self.assertEqual(len(names), 3)
        store = CardStore(self.root)
        for odd in ("A/B", "A_B", "A-B"):
            store.create(odd, card_text(odd))
        stem = cardstore.file_name("A/B")[:-3]
        with self.assertRaises(CardError):
            store.create(stem, card_text(stem))
        with self.assertRaises(CardError):
            store.read(stem)
        self.assertEqual(store.read("A/B")[1].id, "A/B")
        self.assertFalse(cardstore.valid_new_id("A/B"))
        self.assertFalse(cardstore.valid_new_id("-x"))
        self.assertFalse(cardstore.valid_new_id("a\n"))
        self.assertTrue(cardstore.valid_new_id("CARDS-1.a+b_c"))

    def test_read_refuses_id_mismatch_symlink_non_utf8(self) -> None:
        store = self.make()
        (self.root / "B-2.md").write_text(card_text("A-1"), encoding="utf-8")
        with self.assertRaises(CardError):
            store.read("B-2")
        with self.assertRaises(CardError):
            store.cards()
        (self.root / "B-2.md").unlink()
        (self.root / "C-3.md").symlink_to(self.root / "A-1.md")
        with self.assertRaises(CardError):
            store.read("C-3")
        with self.assertRaises(CardError):
            store.cards()
        (self.root / "C-3.md").unlink()
        (self.root / "A-1.md").write_bytes(b"---\nid: A-1\ntitle: \xff\nstatus: ready\n---\n")
        with self.assertRaises(CardError):
            store.read("A-1")
        with self.assertRaises(CardError):
            store.read("missing")

    def test_card_both_live_and_archived_is_refused(self) -> None:
        store = self.make()
        store.archive("A-1", lambda t: cardstore.set_field(t, "status", "done"))
        self.assertFalse((self.root / "A-1.md").exists())
        self.assertEqual(store.read("A-1")[0], self.root / "archive" / "A-1.md")
        (self.root / "A-1.md").write_text(card_text("A-1"), encoding="utf-8")
        with self.assertRaises(CardError):
            store.find("A-1")
        with self.assertRaises(CardError):
            store.cards(include_archive=True)
        with self.assertRaises(CardError):
            store.create("A-1", card_text("A-1"))

    def test_listing_ignores_lock_and_tmp_files(self) -> None:
        store = self.make()
        (self.root / "A-1.md.tmp").write_text("junk", encoding="utf-8")
        (self.root / "notes.txt").write_text("junk", encoding="utf-8")
        (self.root / "dir.md").mkdir()
        self.assertTrue((self.root / ".lock").exists())
        self.assertEqual([card.id for _, card in store.cards()], ["A-1"])
        store.create("Z-9", card_text("Z-9", "done"))
        self.assertEqual([card.id for _, card in store.cards(include_archive=True)], ["A-1", "Z-9"])
        self.assertEqual([card.id for _, card in store.cards()], ["A-1"])

    def test_wrong_place_for_status_is_refused(self) -> None:
        store = self.make()
        (self.root / "archive").mkdir()
        (self.root / "A-1.md").rename(self.root / "archive" / "A-1.md")
        with self.assertRaises(CardError):
            store.read("A-1")

    # writes -----------------------------------------------------------------

    def test_two_processes_append_both_notes(self) -> None:
        self.make()
        context = multiprocessing.get_context("fork")
        workers = [context.Process(target=_append_worker, args=(str(self.root), 20, tag)) for tag in ("a", "b")]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(60)
            self.assertEqual(worker.exitcode, 0)
        body = CardStore(self.root).read("A-1")[1].body
        for tag in ("a", "b"):
            for number in range(20):
                self.assertEqual(body.count(f" {tag}{number}\n"), 1)
        self.assertEqual(body.count(cardstore.NOTE_PREFIX), 40)

    def test_failed_replace_keeps_previous_content(self) -> None:
        store = self.make()
        before = (self.root / "A-1.md").read_text(encoding="utf-8")
        with mock.patch.object(state.os, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                store.update("A-1", lambda t: cardstore.append_note(t, "n", "d"))
        self.assertEqual((self.root / "A-1.md").read_text(encoding="utf-8"), before)
        self.assertFalse((self.root / "A-1.md.tmp").exists())
        with self.assertRaises(RuntimeError):
            store.update("A-1", self._raise)
        self.assertEqual((self.root / "A-1.md").read_text(encoding="utf-8"), before)
        with self.assertRaises(CardError):
            store.update("A-1", lambda t: t.replace("id: A-1", "id: B"))
        with self.assertRaises(CardError):
            store.update("A-1", lambda t: cardstore.set_field(t, "status", "done"))

    @staticmethod
    def _raise(_: str) -> str:
        raise RuntimeError("change failed")

    def test_lock_symlink_refused_target_untouched(self) -> None:
        self.root.mkdir()
        target = self.base / "victim"
        target.write_text("precious", encoding="utf-8")
        (self.root / ".lock").symlink_to(target)
        with self.assertRaises(CardError):
            CardStore(self.root).create("A-1", card_text())
        self.assertEqual(target.read_text(encoding="utf-8"), "precious")
        (self.root / ".lock").unlink()
        (self.root / ".lock").mkdir()
        with self.assertRaises(CardError):
            CardStore(self.root).create("A-1", card_text())

    def test_symlinked_archive_dir_refused_on_close(self) -> None:
        store = self.make()
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        (self.root / "archive").symlink_to(elsewhere)
        with self.assertRaises(CardError):
            store.archive("A-1", lambda t: cardstore.set_field(t, "status", "done"))
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertTrue((self.root / "A-1.md").exists())

    def test_symlinked_root_refused(self) -> None:
        real = self.base / "real"
        real.mkdir()
        self.root.symlink_to(real)
        with self.assertRaises(CardError):
            CardStore(self.root).create("A-1", card_text())
        with self.assertRaises(CardError):
            CardStore(self.root).cards()

    def test_tmp_symlink_target_untouched(self) -> None:
        store = self.make()
        target = self.base / "victim"
        target.write_text("precious", encoding="utf-8")
        (self.root / "A-1.md.tmp").symlink_to(target)
        store.update("A-1", lambda t: cardstore.append_note(t, "n", "d"))
        self.assertEqual(target.read_text(encoding="utf-8"), "precious")
        self.assertIn("  - d n\n", (self.root / "A-1.md").read_text(encoding="utf-8"))
        self.assertFalse((self.root / "A-1.md.tmp").exists())

    def test_write_refuses_symlinked_target_and_missing_lock(self) -> None:
        store = self.make()
        with self.assertRaises(CardError):
            store.write(self.root / "A-1.md", "x")
        target = self.base / "victim"
        target.write_text("precious", encoding="utf-8")
        (self.root / "B-1.md").symlink_to(target)
        with self.assertRaises(CardError):
            store.create("B-1", card_text("B-1"))
        self.assertEqual(target.read_text(encoding="utf-8"), "precious")

    def test_reads_on_missing_root_create_nothing(self) -> None:
        store = CardStore(self.root)
        self.assertIsNone(store.find("A-1"))
        self.assertEqual(store.cards(include_archive=True), [])
        with self.assertRaises(CardError):
            store.read("A-1")
        self.assertFalse(self.root.exists())
        with self.assertRaises(CardError):
            store.create("A-1", "not a card")
        self.assertFalse(self.root.exists())
        self.assertEqual(os.listdir(self.base), [])

    def test_update_archive_on_missing_root_create_nothing(self) -> None:
        store = CardStore(self.root)
        with self.assertRaises(CardError):
            store.update("A-1", lambda text: text)
        with self.assertRaises(CardError):
            store.archive("A-1", lambda text: text)
        self.assertFalse(self.root.exists())
        self.assertEqual(os.listdir(self.base), [])

    # closes field + archive_many --------------------------------------------

    @staticmethod
    def tree(path: Path) -> list[tuple[str, bytes | None]]:
        entries = []
        for current, dirs, files in os.walk(path):
            for name in sorted(dirs):
                entries.append((str(Path(current, name).relative_to(path)), None))
            for name in sorted(files):
                full = Path(current, name)
                entries.append((str(full.relative_to(path)), full.read_bytes()))
        return sorted(entries)

    @staticmethod
    def done(text: str) -> str:
        return cardstore.append_note(cardstore.set_field(text, "status", "done"), "closed", "2026-03-03")

    def make_three(self) -> CardStore:
        store = self.make("A-1")
        store.create("A-2", card_text("A-2"))
        store.create("A-3", card_text("A-3"))
        return store

    def test_closes_is_a_settable_field(self) -> None:
        self.assertIn("closes", cardstore.SETTABLE)
        text = cardstore.set_field(card_text(), "closes", "X, Y")
        self.assertEqual(cardstore.parse_card(text).fields["closes"], "X, Y")
        formatted = cardstore.format_card("A-1", "T", "ready", {"closes": "X, Y"})
        self.assertEqual(cardstore.parse_card(formatted).fields, {"closes": "X, Y"})

    def test_archive_many_archives_all(self) -> None:
        store = self.make_three()
        before = {cid: store.read(cid)[2] for cid in ("A-1", "A-2", "A-3")}
        results = store.archive_many([(cid, self.done) for cid in ("A-1", "A-2", "A-3")])
        self.assertEqual(len(results), 3)
        for cid, new_text in zip(("A-1", "A-2", "A-3"), results):
            self.assertTrue(store.archive_path(cid).is_file())
            self.assertFalse(store.live_path(cid).exists())
            self.assertEqual(cardstore.parse_card(new_text).status, "done")
            self.assertIn(cardstore.parse_card(before[cid]).body, new_text)
            self.assertEqual(store.read(cid)[2], new_text)

    def test_archive_many_writes_nothing_on_bad_change(self) -> None:
        store = self.make_three()

        def boom(text: str) -> str:
            raise ValueError("recheck failed")

        renamed = lambda text: self.done(text).replace("id: A-2", "id: A-9")  # noqa: E731
        for second in (boom, lambda text: text, renamed):
            before = self.tree(self.base)
            expected = ValueError if second is boom else CardError
            with self.assertRaises(expected):
                store.archive_many([("A-1", self.done), ("A-2", second)])
            self.assertEqual(self.tree(self.base), before)

    def test_archive_many_refuses_archived_or_missing_or_duplicate(self) -> None:
        store = self.make_three()
        store.archive("A-3", self.done)
        for changes in ([("A-1", self.done), ("A-3", self.done)],
                        [("A-1", self.done), ("NOPE", self.done)],
                        [("A-1", self.done), ("A-1", self.done)]):
            before = self.tree(self.base)
            with self.assertRaises(CardError):
                store.archive_many(changes)
            self.assertEqual(self.tree(self.base), before)

    def test_archive_many_write_failure_removes_own_copies(self) -> None:
        store = self.make_three()
        store.archive_dir.mkdir()
        before = self.tree(self.base)
        real = CardStore.write
        calls = {"n": 0}

        def flaky(self_: CardStore, path: Path, text: str) -> None:
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("disk full")
            real(self_, path, text)

        with mock.patch.object(CardStore, "write", flaky):
            with self.assertRaises(OSError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertEqual(calls["n"], 2)
        self.assertFalse(store.archive_path("A-1").exists())
        self.assertTrue(store.live_path("A-1").is_file())
        self.assertTrue(store.live_path("A-2").is_file())
        self.assertEqual(self.tree(self.base), before)

    def test_archive_many_missing_root_creates_nothing(self) -> None:
        store = CardStore(self.root)
        with self.assertRaises(CardError):
            store.archive_many([("A-1", self.done)])
        self.assertFalse(self.root.exists())
        self.assertEqual(os.listdir(self.base), [])

    def test_archive_many_empty_list_refused(self) -> None:
        store = self.make()
        before = self.tree(self.base)
        with self.assertRaises(CardError):
            store.archive_many([])
        self.assertEqual(self.tree(self.base), before)

    # archive_many rollback ----------------------------------------------------

    def _fail_check_after_writes(self, count: int):
        """Patch context: after `count` writes, `_check_tree` raises CardError (else the real one runs)."""
        state_ = {"writes": 0, "flag": False}
        real_write, real_check = CardStore.write, CardStore._check_tree

        def write(self_: CardStore, path: Path, text: str) -> None:
            real_write(self_, path, text)
            state_["writes"] += 1
            if state_["writes"] == count:
                state_["flag"] = True

        def check(self_: CardStore) -> None:
            if state_["flag"]:
                raise CardError("tree check failed")
            real_check(self_)

        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(CardStore, "write", write))
        stack.enter_context(mock.patch.object(CardStore, "_check_tree", check))
        return stack

    def _after_writes(self, count: int, action):
        """Patch context: run `action()` right after the `count`-th write."""
        state_ = {"writes": 0}
        real_write = CardStore.write

        def write(self_: CardStore, path: Path, text: str) -> None:
            real_write(self_, path, text)
            state_["writes"] += 1
            if state_["writes"] == count:
                action()

        return mock.patch.object(CardStore, "write", write)

    def test_archive_many_post_write_check_failure_rolls_back(self) -> None:
        store = self.make_three()
        before = self.tree(self.base)
        self.assertFalse(store.archive_dir.exists())
        with self._fail_check_after_writes(2):
            with self.assertRaises(CardError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertEqual(self.tree(self.base), before)
        self.assertTrue(store.live_path("A-1").is_file())
        self.assertTrue(store.live_path("A-2").is_file())

    def test_archive_many_rollback_never_follows_symlinked_archive(self) -> None:
        store = self.make_three()
        store.archive_dir.mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        victim = outside / cardstore.file_name("A-1")
        victim.write_bytes(b"precious outside bytes\n")
        live = {cid: store.live_path(cid).read_bytes() for cid in ("A-1", "A-2")}

        def swap_to_symlink() -> None:
            os.rename(store.archive_dir, self.base / "archive-aside")
            os.symlink(outside, store.archive_dir)

        with self._after_writes(2, swap_to_symlink):  # the real _check_tree raises
            with self.assertRaises(CardError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertEqual(victim.read_bytes(), b"precious outside bytes\n")
        for cid, data in live.items():
            self.assertEqual(store.live_path(cid).read_bytes(), data)

        # (b) archive/ replaced by another REAL directory holding the same name
        os.unlink(store.archive_dir)
        os.rename(self.base / "archive-aside", store.archive_dir)
        for entry in store.archive_dir.iterdir():
            entry.unlink()
        store.archive_dir.rmdir()
        store.archive_dir.mkdir()
        swapped = self.base / "swapped"
        swapped.mkdir()
        (swapped / cardstore.file_name("A-1")).write_bytes(b"other real dir bytes\n")

        def swap_to_real_dir() -> None:
            os.rename(store.archive_dir, self.base / "archive-aside-2")
            os.rename(swapped, store.archive_dir)

        with self._fail_check_after_writes(2), self._after_writes(2, swap_to_real_dir):
            with self.assertRaises(CardError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertEqual((store.archive_dir / cardstore.file_name("A-1")).read_bytes(), b"other real dir bytes\n")
        for cid, data in live.items():
            self.assertEqual(store.live_path(cid).read_bytes(), data)

    def test_archive_many_rollback_never_follows_symlinked_root(self) -> None:
        store = self.make_three()
        outside = self.base / "outside-tree"
        (outside / "archive").mkdir(parents=True)
        victim = outside / "archive" / cardstore.file_name("A-1")
        victim.write_bytes(b"precious outside bytes\n")

        def swap_root() -> None:
            os.rename(self.root, self.base / "cards-aside")
            os.symlink(outside, self.root)

        with self._after_writes(2, swap_root):  # the real _check_tree raises
            with self.assertRaises(CardError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertEqual(victim.read_bytes(), b"precious outside bytes\n")

    def test_archive_many_rollback_error_keeps_original_exception(self) -> None:
        store = self.make_three()
        real_unlink = Path.unlink

        def unlink(path: Path, *args, **kwargs) -> None:
            if path.parent.name == "archive":
                raise OSError("cannot unlink")
            real_unlink(path, *args, **kwargs)

        with self._fail_check_after_writes(2), mock.patch.object(Path, "unlink", unlink):
            with self.assertRaises(CardError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertTrue(store.live_path("A-1").is_file())
        self.assertTrue(store.live_path("A-2").is_file())

    def test_archive_many_rollback_attempts_unlink(self) -> None:
        store = self.make_three()
        real_unlink = Path.unlink
        calls: list[Path] = []

        def unlink(path: Path, *args, **kwargs) -> None:
            calls.append(path)
            real_unlink(path, *args, **kwargs)

        with self._fail_check_after_writes(2), mock.patch.object(Path, "unlink", unlink):
            with self.assertRaises(CardError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertIn(store.archive_path("A-1"), calls)
        self.assertFalse(store.archive_path("A-1").exists())

    def test_archive_many_removes_new_archive_dir_when_check_fails(self) -> None:
        store = self.make()
        live = store.live_path("A-1").read_bytes()
        real_check = CardStore._check_dir
        state_ = {"mkdir_seen": False}
        real_mkdir = Path.mkdir

        def mkdir(path: Path, *args, **kwargs) -> None:
            real_mkdir(path, *args, **kwargs)
            if path == store.archive_dir:
                state_["mkdir_seen"] = True

        def check(self_: CardStore, path: Path) -> bool:
            if state_["mkdir_seen"]:
                raise CardError("check failed after mkdir")
            return real_check(self_, path)

        with mock.patch.object(Path, "mkdir", mkdir), mock.patch.object(CardStore, "_check_dir", check):
            with self.assertRaisesRegex(CardError, "check failed after mkdir"):
                store.archive_many([("A-1", self.done)])
        self.assertFalse(store.archive_dir.exists())
        self.assertEqual(store.live_path("A-1").read_bytes(), live)

    def test_rollback_identity_lstat_error_keeps_original_error(self) -> None:
        for error in (PermissionError("denied"), NotADirectoryError("not a dir")):
            with self.subTest(error=type(error).__name__):
                store = self.make_three()
                real_lstat = os.lstat
                armed = {"on": False}
                real_same = CardStore._same_directories

                def same(self_: CardStore, identity, error=error) -> bool:
                    armed["on"] = True
                    try:
                        return real_same(self_, identity)
                    finally:
                        armed["on"] = False

                def lstat(path, *args, error=error, **kwargs):
                    if armed["on"]:
                        raise error
                    return real_lstat(path, *args, **kwargs)

                with self._fail_check_after_writes(2), mock.patch.object(CardStore, "_same_directories", same), \
                        mock.patch.object(os, "lstat", lstat):
                    with self.assertRaisesRegex(CardError, "tree check failed"):
                        store.archive_many([("A-1", self.done), ("A-2", self.done)])
                self.assertTrue(store.live_path("A-1").is_file())
                self.assertTrue(store.live_path("A-2").is_file())
                self.assertTrue(store.archive_path("A-1").is_file())  # rollback skipped, not crashed
                shutil.rmtree(self.root)

    def test_cardstore_lines_fit_120(self) -> None:
        lines = Path(cardstore.__file__).read_text(encoding="utf-8").splitlines()
        long = [number for number, line in enumerate(lines, 1) if len(line) > 120]
        self.assertEqual(long, [])

    # create_new ---------------------------------------------------------------

    def test_create_new_refuses_existing_file_and_symlink(self) -> None:
        store = self.make()
        outside = self.base / "outside.txt"
        outside.write_bytes(b"outside\n")
        existing = store.live_path("A-1")
        link = store.live_path("B-1")
        dangling = store.live_path("C-1")
        os.symlink(outside, link)
        os.symlink(self.base / "nowhere", dangling)
        before = existing.read_bytes()
        for path in (existing, link, dangling):
            with self.subTest(path=path.name):
                with store.locked():
                    with self.assertRaises(CardError):
                        store.create_new(path, card_text())
        self.assertEqual(existing.read_bytes(), before)
        self.assertEqual(outside.read_bytes(), b"outside\n")
        self.assertTrue(os.path.islink(link) and os.readlink(link) == str(outside))
        self.assertTrue(os.path.islink(dangling) and not dangling.exists())
        self.assertEqual([name for name in os.listdir(self.root) if name.endswith(".tmp")], [])

    def test_create_new_needs_lock_and_returns_identity(self) -> None:
        store = self.make()
        path = store.live_path("N-1")
        text = card_text("N-1")
        with self.assertRaises(CardError):
            store.create_new(path, text)
        with store.locked():
            identity = store.create_new(path, text)
        info = os.lstat(path)
        self.assertEqual(identity, (info.st_dev, info.st_ino))
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        self.assertEqual([name for name in os.listdir(self.root) if name.endswith(".tmp")], [])

    # identity-checked removals, lock pre-check, session ------------------------

    def _swap(self, path: Path, outside: Path | None = None) -> None:
        """Replace `path` by another entry (a new inode, created before the old one goes) holding other bytes."""
        staging = path.with_name("staging.swap")
        if outside is not None:
            os.symlink(outside, staging)
        else:
            staging.write_bytes(b"swapped\n")
        os.replace(staging, path)

    def _swapping_unlink(self, match, outside: Path | None = None):
        """Patch `state.unlink_if_same`: the first call on a path accepted by `match` swaps it, then delegates."""
        real = state.unlink_if_same
        seen: list[Path] = []

        def wrapper(path: Path, identity: tuple[int, int]) -> bool:
            if not seen and match(Path(path)):
                seen.append(Path(path))
                self._swap(Path(path), outside)
            return real(path, identity)

        return mock.patch.object(state, "unlink_if_same", wrapper), seen

    def _probe_flock_blocked(self) -> bool:
        descriptor = os.open(self.root / ".lock", os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(descriptor)
        return False

    def test_lock_with_content_or_hard_link_refused_before_locking(self) -> None:
        store = self.make()
        lock = self.root / ".lock"
        outside = self.base / "outside-lock"
        for name in ("content", "hard link"):
            with self.subTest(name=name):
                if name == "content":
                    lock.write_bytes(b"data")
                else:
                    lock.write_bytes(b"")
                    os.link(lock, outside)
                before = lock.read_bytes()
                with mock.patch.object(state, "locked", side_effect=AssertionError("locked")):
                    with self.assertRaises(CardError):
                        store.create("B-1", card_text("B-1"))
                self.assertEqual(lock.read_bytes(), before)
                self.assertEqual(outside.read_bytes() if outside.exists() else b"", b"")
                self.assertFalse(store.live_path("B-1").exists())

    def test_unsafe_lock_from_state_becomes_card_error(self) -> None:
        store = self.make()
        (self.root / ".lock").write_bytes(b"data")
        with mock.patch.object(CardStore, "_check_tree", lambda self_: None):
            with self.assertRaises(CardError):
                store.create("B-1", card_text("B-1"))
        self.assertFalse(store.live_path("B-1").exists())

    def test_unsafe_error_raised_by_the_body_is_not_rewrapped(self) -> None:
        store = self.make()
        with self.assertRaises(state.UnsafeFileError):
            with store.locked():
                raise state.UnsafeFileError("from the body")

    def test_write_leftover_tmp_swapped_is_kept_and_refused(self) -> None:
        for name in ("file", "symlink"):
            with self.subTest(name=name):
                store = self.make_three() if name == "file" else self.make("A-1")
                outside = self.base / f"outside-{name}"
                outside.write_bytes(b"precious\n")
                leftover = self.root / "A-1.md.tmp"
                leftover.write_bytes(b"old leftover")
                before = store.live_path("A-1").read_bytes()
                patch, seen = self._swapping_unlink(lambda path: path == leftover,
                                                    outside if name == "symlink" else None)
                with patch:
                    with self.assertRaises(CardError):
                        store.update("A-1", lambda t: cardstore.append_note(t, "n", "d"))
                self.assertEqual(seen, [leftover])
                self.assertEqual(os.path.islink(leftover), name == "symlink")
                if name == "file":
                    self.assertEqual(leftover.read_bytes(), b"swapped\n")
                self.assertEqual(outside.read_bytes(), b"precious\n")
                self.assertEqual(store.live_path("A-1").read_bytes(), before)
                shutil.rmtree(self.root)

    def test_create_new_leftover_tmp_swapped_is_kept_and_refused(self) -> None:
        for name in ("file", "symlink"):
            with self.subTest(name=name):
                store = self.make()
                outside = self.base / f"outside-{name}"
                outside.write_bytes(b"precious\n")
                path = store.live_path("N-1")
                leftover = path.with_name("N-1.md.tmp")
                leftover.write_bytes(b"old leftover")
                patch, seen = self._swapping_unlink(
                    lambda candidate: candidate == leftover and os.lstat(candidate).st_size == len(b"old leftover"),
                    outside if name == "symlink" else None)
                with patch, store.locked():
                    with self.assertRaises(CardError):
                        store.create_new(path, card_text("N-1"))
                self.assertEqual(seen, [leftover])
                self.assertEqual(os.path.islink(leftover), name == "symlink")
                if name == "file":
                    self.assertEqual(leftover.read_bytes(), b"swapped\n")
                self.assertEqual(outside.read_bytes(), b"precious\n")
                self.assertFalse(path.exists())
                shutil.rmtree(self.root)

    def test_create_new_swapped_tmp_after_link_is_refused_and_cleaned_by_identity(self) -> None:
        store = self.make()
        path = store.live_path("N-1")
        temporary = path.with_name("N-1.md.tmp")
        patch, seen = self._swapping_unlink(lambda candidate: candidate == temporary)
        with patch, store.locked():
            with self.assertRaises(CardError):
                store.create_new(path, card_text("N-1"))
        self.assertEqual(seen, [temporary])
        self.assertEqual(temporary.read_bytes(), b"swapped\n")
        self.assertFalse(path.exists())

    def test_archive_many_rollback_keeps_swapped_copy(self) -> None:
        store = self.make_three()
        live = {cid: store.live_path(cid).read_bytes() for cid in ("A-1", "A-2")}
        first = store.archive_path("A-1")
        with self._fail_check_after_writes(2), self._after_writes(2, lambda: self._swap(first)):
            with self.assertRaises(CardError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertEqual(first.read_bytes(), b"swapped\n")
        self.assertFalse(store.archive_path("A-2").exists())
        for cid, data in live.items():
            self.assertEqual(store.live_path(cid).read_bytes(), data)

    def test_archive_many_swapped_live_card_kept_and_refused(self) -> None:
        store = self.make_three()
        live = store.live_path("A-1")
        patch, seen = self._swapping_unlink(lambda path: path == live)
        with patch:
            with self.assertRaises(CardError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertEqual(seen, [live])
        self.assertEqual(live.read_bytes(), b"swapped\n")
        self.assertTrue(store.archive_path("A-1").is_file())
        self.assertTrue(store.live_path("A-2").is_file())  # no further unlinks after the refusal
        with self.assertRaises(CardError):
            store.find("A-1")

    def test_archive_many_non_regular_copy_rolls_back(self) -> None:
        store = self.make_three()
        live = {cid: store.live_path(cid).read_bytes() for cid in ("A-1", "A-2")}
        first = store.archive_path("A-1")

        def to_directory() -> None:
            os.unlink(first)
            first.mkdir()

        with self._after_writes(1, to_directory):
            with self.assertRaises(CardError):
                store.archive_many([("A-1", self.done), ("A-2", self.done)])
        self.assertTrue(first.is_dir())
        self.assertFalse(store.archive_path("A-2").exists())
        for cid, data in live.items():
            self.assertEqual(store.live_path(cid).read_bytes(), data)

    def test_session_nests_locked_and_holds_flock(self) -> None:
        store = self.make()
        self.assertFalse(self._probe_flock_blocked())
        with store.session():
            store.update("A-1", lambda t: cardstore.append_note(t, "n", "d"))
            self.assertTrue(self._probe_flock_blocked())
            store.archive("A-1", self.done)
            self.assertTrue(self._probe_flock_blocked())
        self.assertFalse(self._probe_flock_blocked())
        self.assertTrue(store.archive_path("A-1").is_file())

    def test_session_lock_file_replaced_refused(self) -> None:
        store = self.make()
        before = store.live_path("A-1").read_bytes()
        lock = self.root / ".lock"
        with self.assertRaises(CardError):
            with store.session():
                staging = self.root / "staging.swap"
                staging.write_bytes(b"")
                os.replace(staging, lock)
                store.update("A-1", lambda t: cardstore.append_note(t, "n", "d"))
        self.assertEqual(store.live_path("A-1").read_bytes(), before)

    def test_session_nested_locked_rechecks_the_tree(self) -> None:
        store = self.make()
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        with store.session():
            os.symlink(elsewhere, store.archive_dir)
            with self.assertRaises(CardError):
                with store.locked():
                    self.fail("the nested lock must be refused")
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_session_lock_file_removed_refused(self) -> None:
        store = self.make()
        before = store.live_path("A-1").read_bytes()
        with self.assertRaises(CardError):
            with store.session():
                os.unlink(self.root / ".lock")
                store.update("A-1", lambda t: cardstore.append_note(t, "n", "d"))
        self.assertEqual(store.live_path("A-1").read_bytes(), before)

    def test_nested_locked_outside_session_still_refused(self) -> None:
        store = self.make()
        with store.locked():
            with self.assertRaises(CardError):
                with store.locked():
                    pass
            with self.assertRaises(CardError):
                with store.session():
                    pass
        with store.session():
            with self.assertRaises(CardError):
                with store.session():
                    pass
            store.update("A-1", lambda t: cardstore.append_note(t, "n", "d"))

    def test_session_releases_on_exception(self) -> None:
        store = self.make()
        with self.assertRaises(RuntimeError):
            with store.session():
                raise RuntimeError("boom")
        self.assertFalse(self._probe_flock_blocked())
        with store.locked():
            with self.assertRaises(CardError):
                with store.locked():
                    pass
        store.update("A-1", lambda t: cardstore.append_note(t, "n", "d"))

    def test_classifier_doc_uses_status_flag(self) -> None:
        doc = Path(cardstore.__file__).resolve().parents[1] / "docs" / "classifier.md"
        lines = doc.read_text(encoding="utf-8").splitlines()
        self.assertIn("--status", lines[159])
        self.assertNotIn("--estado", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
