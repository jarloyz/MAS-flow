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


def _readable(path: Path) -> bool:
    try:
        path.read_bytes()
    except OSError:
        return False
    return True


if __name__ == "__main__":
    unittest.main()
