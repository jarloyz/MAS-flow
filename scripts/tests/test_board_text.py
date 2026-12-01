from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hygiene  # noqa: E402


def board(**columns: str) -> str:
    """Build a board; keyword names use `_` for spaces (In_Progress)."""
    parts = ["# Board", ""]
    for name, body in columns.items():
        parts.append("## " + name.replace("_", " "))
        parts.append(body)
        parts.append("")
    return "\n".join(parts)


class TextUnitsTest(unittest.TestCase):
    def test_units_ignore_whitespace_markers_and_checkbox_state(self) -> None:
        self.assertEqual(hygiene.text_units("- [ ] a  b"), hygiene.text_units("  - [x] a b"))
        self.assertEqual(frozenset({"a b"}), hygiene.text_units("- [ ] a  b"))
        self.assertNotEqual(hygiene.text_units("- [ ] a b"), hygiene.text_units("- [ ] a c"))
        self.assertEqual(frozenset(), hygiene.text_units("\n   \n"))

    def test_meta_fields_plain_and_bold_are_skipped_other_labels_are_units(self) -> None:
        self.assertEqual(("track", "cap", "owner", "next", "review"), hygiene.META_FIELDS)
        for skipped in ("owner: ana", "**Owner:** ana", "**Next:** call", "track: full"):
            with self.subTest(skipped):
                self.assertEqual(frozenset(), hygiene.text_units(skipped))
        self.assertEqual(frozenset({"**Card info:** x"}), hygiene.text_units("**Card info:** x"))
        self.assertEqual(frozenset({"note: keep"}), hygiene.text_units("note: keep"))
        self.assertEqual(frozenset({"Owner: ana"}), hygiene.text_units("Owner: ana"))
        self.assertEqual(frozenset({"[A] body"}), hygiene.text_units("- [A] body · track: full · cap: C-1"))

    def test_struck_id_equals_plain_id_and_link_text_is_kept(self) -> None:
        self.assertEqual(hygiene.text_units("- ~~[A]~~ y"), hygiene.text_units("- [A] y"))
        self.assertEqual(frozenset({"[doc](http://x) y"}), hygiene.text_units("- [doc](http://x) y"))
        self.assertEqual(frozenset({"[x](http://x)"}), hygiene.text_units("[x](http://x)"))


class ArchiveNameTest(unittest.TestCase):
    def test_plain_ids_keep_their_name_others_get_a_digest_suffix(self) -> None:
        self.assertEqual("HU-9.md", hygiene.card_archive_name("HU-9"))
        self.assertEqual("A+B.md", hygiene.card_archive_name("A+B"))
        names = {hygiene.card_archive_name(key) for key in ("A/B", "A B", "A-B")}
        self.assertEqual(3, len(names))
        self.assertEqual(3, len({hygiene.card_archive_name(key) for key in ("", "..", "-x")}))
        for key in ("", "..", "-x", "A/B"):
            self.assertRegex(hygiene.card_archive_name(key), r"-[0-9a-f]{8}\.md$" if key != "A/B" else r"\.md$")
        self.assertLessEqual(len(hygiene.card_archive_name("x" * 300)), 120)
        self.assertNotEqual(hygiene.card_archive_name("x" * 300), hygiene.card_archive_name("x" * 301))
        long_unicode = hygiene.card_archive_name("é" * 100)
        self.assertLessEqual(len(long_unicode.encode("utf-8")), 255)
        self.assertNotEqual(hygiene.card_archive_name("é" * 100), hygiene.card_archive_name("ü" * 100))

    def test_archive_path_stays_inside_archive_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            directory = state_dir / hygiene.CARD_ARCHIVE_DIR
            for key in ("../../etc/x", "a/b", "..", "with\x00nul", "with\nnewline", "/abs"):
                with self.subTest(repr(key)):
                    path = hygiene.card_archive_path(state_dir, key)
                    self.assertEqual(directory, path.parent)
                    self.assertTrue(path.name.endswith(".md"))
                    self.assertNotIn("/", path.name)
                    self.assertNotIn("\x00", path.name)


class SnapshotStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name)

    def archive(self, name: str, content: bytes) -> Path:
        directory = self.state / hygiene.CARD_ARCHIVE_DIR
        directory.mkdir(exist_ok=True)
        path = directory / name
        path.write_bytes(content)
        return path

    def events(self) -> list[dict]:
        return hygiene.state.read_events(self.state)

    def test_board_texts_merge_duplicates_and_split_idless_lines(self) -> None:
        text = board(Inbox="\n".join([
            "- [D] first",
            "- [A] head · track: full",
            "  - sub bullet of A",
            "- **X-1** loose",
            "  - sub of loose",
            "- [D] second",
        ]))
        texts = hygiene.board_texts(text)
        self.assertEqual(["- [D] first", "- [D] second"], texts["D"])
        self.assertEqual(["- [A] head · track: full\n  - sub bullet of A"], texts["A"])
        self.assertEqual(["- **X-1** loose\n  - sub of loose"], texts[hygiene.NO_ID_KEY])
        reordered = hygiene.board_texts(board(Inbox="\n".join([
            "- [A] head · track: full", "  - sub bullet of A", "- **X-1** loose", "  - sub of loose",
        ])))
        self.assertEqual(texts["A"], reordered["A"])
        self.assertEqual(texts[hygiene.NO_ID_KEY], reordered[hygiene.NO_ID_KEY])
        self.assertIn("A B", hygiene.board_texts(board(Inbox="- [A   B] x")))

    def test_archive_units_reads_md_files_and_rejects_unreadable(self) -> None:
        self.assertEqual({}, hygiene.archive_units(self.state))
        self.archive("A.md", "- [ ] b  c\nowner: ana\nz\n".encode("utf-8"))
        self.archive("notes.txt", b"ignored")
        (self.state / hygiene.CARD_ARCHIVE_DIR / "sub.md").mkdir()
        self.assertEqual({"A.md": ["b c", "z"]}, hygiene.archive_units(self.state))
        bad = self.archive("B.md", b"\xff\xfe")
        with self.assertRaisesRegex(hygiene.HygieneError, "UTF-8"):
            hygiene.archive_units(self.state)
        bad.unlink()
        target = self.state / "outside.md"
        target.write_text("x", encoding="utf-8")
        link = self.state / hygiene.CARD_ARCHIVE_DIR / "L.md"
        link.symlink_to(target)
        with self.assertRaisesRegex(hygiene.HygieneError, "symlink"):
            hygiene.archive_units(self.state)
        link.unlink()
        bad = self.archive("C.md", b"x")
        bad.chmod(0)
        try:
            if not bad.is_file() or not _readable(bad):
                with self.assertRaisesRegex(hygiene.HygieneError, "cannot read"):
                    hygiene.archive_units(self.state)
        finally:
            bad.chmod(0o644)

    def test_write_is_deterministic_and_identical_data_writes_nothing(self) -> None:
        self.archive("A.md", b"one\n")
        data = hygiene.build_snapshot(self.state, board(Inbox="- [B] é text"))
        digest, changed = hygiene.write_snapshot(self.state, data)
        self.assertTrue(changed)
        path = self.state / hygiene.SNAPSHOT_NAME
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        self.assertIn("é".encode("utf-8"), raw)
        self.assertTrue(raw.endswith(b"\n"))
        before_mtime = path.stat().st_mtime_ns
        again = hygiene.build_snapshot(self.state, board(Inbox="- [B] é text"))
        self.assertEqual((digest, False), hygiene.write_snapshot(self.state, again))
        self.assertEqual(raw, path.read_bytes())
        self.assertEqual(before_mtime, path.stat().st_mtime_ns)
        self.assertEqual([], self.events())
        self.assertFalse((self.state / ".lock").exists())
        other_digest, changed = hygiene.write_snapshot(self.state, {**data, "cards": {}})
        self.assertTrue(changed)
        self.assertNotEqual(digest, other_digest)
        hygiene.state.append_event(self.state, {"board_snapshot_sha256": other_digest})
        self.assertEqual({**data, "cards": {}}, hygiene.load_snapshot(self.state))

    def test_missing_malformed_or_altered_snapshot_raises(self) -> None:
        path = self.state / hygiene.SNAPSHOT_NAME
        valid = {"version": 1, "cards": {"A": ["t"]}, "archive": {"A.md": ["u"]}}

        def dumped(**changes: object) -> bytes:
            return json.dumps({**valid, **changes}).encode("utf-8")

        cases = [
            ("no file", None, "cannot read"),
            ("directory", "dir", "cannot read"),
            ("invalid utf-8", b"\xff\xfe\x00", "UTF-8"),
            ("invalid json", b"{", "JSON"),
            ("wrong shape", b"[]", "malformed"),
            ("extra key", dumped(extra=1), "malformed"),
            ("missing key", json.dumps({"version": 1, "cards": {}}).encode("utf-8"), "malformed"),
            ("bad version", dumped(version=2), "malformed"),
            ("bool version", dumped(version=True), "malformed"),
            ("cards not object", dumped(cards=[]), "malformed"),
            ("card value not list", dumped(cards={"A": "t"}), "malformed"),
            ("card item not string", dumped(cards={"A": [1]}), "malformed"),
            ("archive item not string", dumped(archive={"A.md": [None]}), "malformed"),
        ]
        for label, content, cause in cases:
            with self.subTest(label):
                if path.is_dir():
                    path.rmdir()
                elif path.exists():
                    path.unlink()
                if content == "dir":
                    path.mkdir()
                elif content is not None:
                    path.write_bytes(content)
                    hygiene.state.append_event(
                        self.state, {"board_snapshot_sha256": hashlib.sha256(content).hexdigest()}
                    )
                with self.assertRaisesRegex(hygiene.HygieneError, cause):
                    hygiene.load_snapshot(self.state)

    def test_snapshot_without_digest_or_hand_edited_is_rejected(self) -> None:
        digest, _ = hygiene.write_snapshot(self.state, hygiene.build_snapshot(self.state, board(Inbox="- [A] t")))
        with self.assertRaisesRegex(hygiene.HygieneError, "digest record"):
            hygiene.load_snapshot(self.state)
        hygiene.state.append_event(self.state, {"mode": "other"})
        with self.assertRaisesRegex(hygiene.HygieneError, "digest record"):
            hygiene.load_snapshot(self.state)
        hygiene.state.append_event(self.state, {"board_snapshot_sha256": digest})
        self.assertEqual({"A": ["- [A] t"]}, hygiene.load_snapshot(self.state)["cards"])
        path = self.state / hygiene.SNAPSHOT_NAME
        edited = json.loads(path.read_text(encoding="utf-8"))
        edited["cards"]["A"].append("SNEAKED")
        path.write_text(json.dumps(edited, indent=2) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(hygiene.HygieneError, "sha256"):
            hygiene.load_snapshot(self.state)


def snap(board_text: str = board(Inbox=""), **archive: list[str]) -> dict:
    """Snapshot dict; archive keys use `_` for `.` (A_md)."""
    return {
        "version": 1,
        "cards": hygiene.board_texts(board_text),
        "archive": {name.replace("_", "."): units for name, units in archive.items()},
    }


GATES_EARLIER = board(Ready="\n".join([
    "- [SHOPIFY-1120-GATES] Gates before 1120 · cap: CAP-SHOPIFY-01 · track: full",
    "  - [ ] G1 run the sandbox scan",
    "  - [x] G2 billing dry-run · decision: keep plan B",
]))
GATES_DONE = board(Done="- [SHOPIFY-1120-GATES] Gates before 1120 · DONE 2026-11-29")


class TextLossTest(unittest.TestCase):
    def test_unchanged_added_moved_reordered_have_no_finding(self) -> None:
        text = board(
            Ready="- [A] alpha · track: full\n  - [ ] step one\n- [B] beta · cap: C-1",
            Inbox="- [C] gamma",
        )
        earlier = snap(text)
        variants = {
            "same": text,
            "added text": text.replace("- [C] gamma", "- [C] gamma\n  - extra line"),
            "new card": text + "\n- [N] brand new",
            "column move": board(
                Ready="- [B] beta · cap: C-1",
                In_Progress="- [A] alpha · track: full\n  - [ ] step one",
                Inbox="- [C] gamma",
            ),
            "reorder": board(
                Ready="- [B] beta · cap: C-1\n- [A] alpha · track: full\n  - [ ] step one",
                Inbox="- [C] gamma",
            ),
            "whitespace": text.replace("step one", "step   one"),
            "checkbox": text.replace("[ ] step one", "[x] step one"),
            "meta changed": text.replace("track: full", "track: fast").replace("cap: C-1", "cap: C-2"),
        }
        for label, variant in variants.items():
            with self.subTest(label):
                self.assertEqual([], hygiene.text_loss(earlier, snap(variant)))

    def test_removed_line_names_card_snapshot_and_archive(self) -> None:
        earlier = snap(board(Ready="- [HU-1] head\n  - keep me\n  - lose me"))
        current = snap(board(Ready="- [HU-1] head\n  - keep me"))
        (finding,) = hygiene.text_loss(earlier, current)
        self.assertEqual(hygiene.TEXT_LOSS_RULE, finding.rule)
        self.assertRegex(finding.id, r"^HU-1#[0-9a-f]{12}$")
        self.assertIn("1 unit(s)", finding.detail)
        self.assertIn("lose me", finding.detail)
        self.assertIn(hygiene.SNAPSHOT_NAME, finding.detail)
        self.assertIn("board_archive/" + hygiene.card_archive_name("HU-1"), finding.detail)

    def test_done_move_shortened_checklist_card_is_a_finding(self) -> None:
        findings = hygiene.text_loss(snap(GATES_EARLIER), snap(GATES_DONE))
        self.assertEqual(1, len(findings))
        self.assertTrue(findings[0].id.startswith("SHOPIFY-1120-GATES#"))
        self.assertIn("3 unit(s)", findings[0].detail)

    def test_done_move_shortened_with_archived_text_is_clean(self) -> None:
        name = hygiene.card_archive_name("SHOPIFY-1120-GATES")
        archived = sorted(hygiene.text_units(GATES_EARLIER))
        current = snap(GATES_DONE)
        current["archive"][name] = archived
        self.assertEqual([], hygiene.text_loss(snap(GATES_EARLIER), current))
        partial = snap(GATES_DONE)
        partial["archive"][name] = archived[:-1]
        self.assertEqual(1, len(hygiene.text_loss(snap(GATES_EARLIER), partial)))

    def test_trimmed_card_needs_its_full_text_archived(self) -> None:
        earlier = snap(board(Ready="- [T-1] head\n  - one\n  - two"))
        gone = snap(board(Ready="- [Z] other"))
        name = hygiene.card_archive_name("T-1")
        self.assertEqual(1, len(hygiene.text_loss(earlier, gone)))
        lacking = snap(board(Ready="- [Z] other"))
        lacking["archive"][name] = ["[T-1] head", "one"]
        self.assertEqual(1, len(hygiene.text_loss(earlier, lacking)))
        full = snap(board(Ready="- [Z] other"))
        full["archive"][name] = ["[T-1] head", "one", "two"]
        self.assertEqual([], hygiene.text_loss(earlier, full))

    def test_removed_sub_bullet_is_a_finding(self) -> None:
        earlier = snap(board(Ready="- [S-1] head\n  - sub a\n    - nested b"))
        current = snap(board(Ready="- [S-1] head\n  - sub a"))
        (finding,) = hygiene.text_loss(earlier, current)
        self.assertIn("nested b", finding.detail)

    def test_duplicate_ids_and_idless_lines(self) -> None:
        text = board(Inbox="\n".join([
            "- [D] first unique", "- [A] card above", "- **X-1** loose line", "- [D] second unique",
        ]))
        earlier = snap(text)
        self.assertEqual([], hygiene.text_loss(earlier, snap(text)))
        cut = text.replace("- [D] second unique", "- [D] second")
        (dup,) = hygiene.text_loss(earlier, snap(cut))
        self.assertTrue(dup.id.startswith("D#"))
        reordered = board(Inbox="\n".join([
            "- [A] card above", "- **X-1** loose line", "- [D] first unique", "- [D] second unique",
        ]))
        self.assertEqual([], hygiene.text_loss(earlier, snap(reordered)))
        removed = text.replace("- **X-1** loose line\n", "")
        (idless,) = hygiene.text_loss(earlier, snap(removed))
        self.assertTrue(idless.id.startswith(hygiene.NO_ID_KEY + "#"))

    def test_archive_truncated_overwritten_or_deleted_is_a_finding(self) -> None:
        earlier = snap(A_md=["u1", "u2"])
        prefix = "board_archive/A.md#"
        for label, current in {
            "truncated": snap(A_md=["u1"]),
            "overwritten": snap(A_md=["zzz"]),
            "deleted": snap(),
        }.items():
            with self.subTest(label):
                (finding,) = hygiene.text_loss(earlier, current)
                self.assertTrue(finding.id.startswith(prefix), finding.id)
        back_on_card = snap(board(Ready="- [A] head\n  - u1\n  - u2"))
        self.assertEqual([], hygiene.text_loss(earlier, back_on_card))
        other_card = snap(board(Ready="- [B] head\n  - u1\n  - u2"))
        self.assertEqual(1, len(hygiene.text_loss(earlier, other_card)))

    def test_finding_id_changes_with_the_lost_text(self) -> None:
        earlier = snap(board(Ready="- [A] head\n  - one\n  - two"))
        lost_one = hygiene.text_loss(earlier, snap(board(Ready="- [A] head\n  - two")))
        lost_two = hygiene.text_loss(earlier, snap(board(Ready="- [A] head\n  - one")))
        again = hygiene.text_loss(earlier, snap(board(Ready="- [A] head\n  - two")))
        self.assertNotEqual(lost_one[0].id, lost_two[0].id)
        self.assertEqual(lost_one[0].id, again[0].id)

    def test_detail_sample_is_cut_and_names_the_sanitised_file(self) -> None:
        long_text = "x" * 200
        earlier = snap(board(Ready=f"- [A/B] head\n  - {long_text}"))
        (finding,) = hygiene.text_loss(earlier, snap(board(Ready="- [A/B] head")))
        self.assertIn("x" * 80, finding.detail)
        self.assertNotIn("x" * 81, finding.detail)
        self.assertIn(hygiene.card_archive_name("A/B"), finding.detail)
        self.assertNotIn("A/B.md", finding.detail)


class AdvanceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name)
        self.long_board = board(Ready="- [A] head\n  - one\n  - two")

    def seed(self, board_text: str) -> None:
        digest, _ = hygiene.write_snapshot(self.state, hygiene.build_snapshot(self.state, board_text))
        hygiene.state.append_event(self.state, {"ts": "t0", "board_snapshot_sha256": digest})

    def events(self) -> list[dict]:
        return hygiene.state.read_events(self.state)

    def test_advance_writes_once_and_records_digest_inside_the_lock(self) -> None:
        self.seed(self.long_board)
        grown = self.long_board + "\n- [B] new card"
        self.assertTrue(hygiene.advance_snapshot(self.state, grown))
        path = self.state / hygiene.SNAPSHOT_NAME
        raw = path.read_bytes()
        events = self.events()
        self.assertEqual(2, len(events))
        last = events[-1]
        self.assertEqual("board_snapshot", last["mode"])
        self.assertIsNone(last["story"])
        self.assertEqual("masflow", last["agent"])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), last["board_snapshot_sha256"])
        self.assertFalse(hygiene.advance_snapshot(self.state, grown))
        self.assertEqual(raw, path.read_bytes())
        self.assertEqual(2, len(self.events()))
        self.assertTrue((self.state / ".lock").exists())

    def test_advance_refuses_a_loss_that_is_not_accepted(self) -> None:
        self.seed(self.long_board)
        path = self.state / hygiene.SNAPSHOT_NAME
        raw = path.read_bytes()
        shortened = board(Ready="- [A] head\n  - one")
        with self.assertRaisesRegex(hygiene.HygieneError, "changed during the run"):
            hygiene.advance_snapshot(self.state, shortened)
        self.assertEqual(raw, path.read_bytes())
        self.assertEqual(1, len(self.events()))
        (finding,) = hygiene.text_loss(
            hygiene.load_snapshot(self.state), hygiene.build_snapshot(self.state, shortened)
        )
        with self.assertRaises(hygiene.HygieneError):
            hygiene.advance_snapshot(self.state, shortened, frozenset({"other#000000000000"}))
        self.assertTrue(hygiene.advance_snapshot(self.state, shortened, frozenset({finding.id})))
        self.assertNotEqual(raw, path.read_bytes())

    def test_advance_without_a_loadable_snapshot_raises_and_creates_none(self) -> None:
        with self.assertRaises(hygiene.HygieneError):
            hygiene.advance_snapshot(self.state, self.long_board)
        self.assertFalse((self.state / hygiene.SNAPSHOT_NAME).exists())
        self.assertEqual([], self.events())

    def test_snapshot_state_first_verified_missing_altered(self) -> None:
        self.assertEqual(("first", None), hygiene.snapshot_state(self.state))
        self.seed(self.long_board)
        self.assertEqual(("verified", "t0"), hygiene.snapshot_state(self.state))
        path = self.state / hygiene.SNAPSHOT_NAME
        raw = path.read_bytes()
        path.unlink()
        self.assertEqual(("missing", "t0"), hygiene.snapshot_state(self.state))
        path.write_bytes(raw + b" ")
        self.assertEqual("altered", hygiene.snapshot_state(self.state)[0])
        path.write_bytes(raw)
        self.assertEqual("verified", hygiene.snapshot_state(self.state)[0])
        path.unlink()
        path.write_bytes(raw)
        other = Path(tempfile.mkdtemp(dir=self.state))
        (other / hygiene.SNAPSHOT_NAME).write_bytes(raw)
        self.assertEqual("altered", hygiene.snapshot_state(other)[0])


def _readable(path: Path) -> bool:
    try:
        path.read_bytes()
    except OSError:
        return False
    return True


if __name__ == "__main__":
    unittest.main()
