from __future__ import annotations

import fcntl
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cardindex  # noqa: E402
import state  # noqa: E402
from cardstore import CardStore  # noqa: E402


def card_text(card_id: str, status: str = "ready", title: str = "T", body: str = "", **fields: str) -> str:
    lines = ["---", f"id: {card_id}", f"title: {title}", f"status: {status}"]
    lines += [f"{key}: {value}" for key, value in fields.items()]
    return "\n".join(lines) + "\n---\n" + body


def snapshot(root: Path) -> dict:
    result: dict[str, bytes | None] = {}
    for current, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(current) / name
            result[str(path.relative_to(root))] = path.read_bytes() if path.is_file() and not path.is_symlink() else None
    return result


class IndexCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.cards = self.state / "cards"
        self.cards.mkdir(parents=True)
        (self.cards / "view.json").write_text("{}", encoding="utf-8")
        self.index = self.state / cardindex.INDEX_NAME

    def add(self, card_id: str, **kwargs) -> Path:
        path = self.cards / f"{card_id}.md"
        path.write_text(card_text(card_id, **kwargs), encoding="utf-8")
        return path

    def temps(self) -> list[str]:
        return [name for name in os.listdir(self.state) if name.startswith(cardindex.TEMP_PREFIX)]

    def outside(self, content: bytes = b"outside") -> Path:
        path = self.root / "outside.bin"
        path.write_bytes(content)
        return path

    def query(self, sql: str) -> list[tuple]:
        conn = sqlite3.connect(self.index)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def entries(self) -> list:
        return CardStore(self.cards).cards(include_archive=True)


class BuildTest(IndexCase):
    def test_build_creates_tables_and_one_row_per_card_file(self):
        self.add("C-1", files="a/x.py, b/y.py", cap="CAP-A-01", group="g1", after="C-2", blocks="OUT-9")
        self.add("C-2", title="Second", body="a note body\n", epic="E-1", files="a/x.py")
        state = cardindex.ensure(self.state)
        self.assertTrue(state.rebuilt)
        self.assertEqual(state.path, self.index)
        names = {row[0] for row in self.query("SELECT name FROM sqlite_master")}
        self.assertTrue({"meta", "cards", "files", "edges", "groups", "fts"} <= names)
        self.assertEqual(cardindex.counts(self.index),
                         {"cards": 2, "files": 3, "edges": 2, "groups": 2, "fts": 2})
        self.assertEqual(self.query("SELECT card_id, path FROM files ORDER BY card_id, path"),
                         [("C-1", "a/x.py"), ("C-1", "b/y.py"), ("C-2", "a/x.py")])
        self.assertEqual(self.query("SELECT src, dst, kind, external FROM edges ORDER BY kind"),
                         [("C-2", "C-1", "after", 0), ("C-1", "OUT-9", "blocks", 1)])
        self.assertEqual(self.query("SELECT cap FROM cards WHERE id = 'C-1'"), [("CAP-A-01",)])
        self.assertEqual(self.query("SELECT id FROM fts WHERE fts MATCH 'note'"), [("C-2",)])
        self.assertEqual(self.temps(), [])
        result = cardindex.run_index(self.state)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["summary"], "index already current: 2 card(s)")
        self.assertEqual(result["data"]["counts"]["cards"], 2)

    def test_rebuild_after_add_edit_archive_delete(self):
        first = self.add("C-1", files="a.py")
        self.add("C-2")
        cardindex.ensure(self.state)

        def add() -> None:
            self.add("C-3", files="c.py")

        def edit() -> None:
            first.write_text(card_text("C-1", title="Edited", files="a.py, z.py"), encoding="utf-8")

        def archive() -> None:
            (self.cards / "archive").mkdir(exist_ok=True)
            (self.cards / "C-2.md").unlink()
            (self.cards / "archive" / "C-2.md").write_text(card_text("C-2", status="done"), encoding="utf-8")

        def delete() -> None:
            (self.cards / "C-3.md").unlink()

        expected = [("add", add, 3), ("edit", edit, 3), ("archive", archive, 3), ("delete", delete, 2)]
        for name, mutate, total in expected:
            with self.subTest(name):
                mutate()
                state = cardindex.ensure(self.state)
                self.assertTrue(state.rebuilt)
                self.assertEqual(cardindex.counts(self.index)["cards"], total)
        self.assertEqual(self.query("SELECT id, archived FROM cards ORDER BY id"), [("C-1", 0), ("C-2", 1)])
        self.assertEqual(self.query("SELECT title FROM cards WHERE id = 'C-1'"), [("Edited",)])
        self.assertEqual(state.archived, frozenset({"C-2"}))

    def test_up_to_date_index_not_rewritten(self):
        self.add("C-1", files="a.py")
        cardindex.ensure(self.state)
        before = self.index.read_bytes()
        info = os.stat(self.index)
        state = cardindex.ensure(self.state)
        after = os.stat(self.index)
        self.assertFalse(state.rebuilt)
        self.assertEqual(self.index.read_bytes(), before)
        self.assertEqual((after.st_ino, after.st_mtime_ns), (info.st_ino, info.st_mtime_ns))

    def test_foreign_file_as_index_is_rebuilt(self):
        self.add("C-1")
        self.index.write_bytes(b"this is not a database at all" * 50)
        state = cardindex.ensure(self.state)
        self.assertTrue(state.rebuilt)
        self.assertEqual(cardindex.counts(self.index)["cards"], 1)

    def test_extra_trigger_or_view_forces_rebuild(self):
        self.add("C-1")
        cardindex.ensure(self.state)
        for name, sql in (("view", "CREATE VIEW extra AS SELECT id FROM cards"),
                          ("trigger", "CREATE TRIGGER extra AFTER INSERT ON cards BEGIN SELECT 1; END")):
            with self.subTest(name):
                conn = sqlite3.connect(self.index)
                conn.execute(sql)
                conn.commit()
                conn.close()
                self.assertTrue(cardindex.ensure(self.state).rebuilt)
                self.assertNotIn("extra", {row[0] for row in self.query("SELECT name FROM sqlite_master")})

    def test_connect_ro_rejects_drift(self):
        self.add("C-1")
        state = cardindex.ensure(self.state)
        cardindex.connect_ro(self.index, state.digest).close()
        with self.assertRaises(cardindex.IndexRefusal) as caught:
            cardindex.connect_ro(self.index, "0" * 64)
        self.assertEqual(caught.exception.status, "error")
        conn = sqlite3.connect(self.index)
        conn.execute("CREATE VIEW sneaky AS SELECT id FROM cards")
        conn.commit()
        conn.close()
        with self.assertRaises(cardindex.IndexRefusal):
            cardindex.connect_ro(self.index, state.digest)

    def test_digest_changes_on_content_not_order(self):
        self.add("C-1", files="a.py")
        self.add("C-2", body="x\n")
        entries = self.entries()
        self.assertEqual(cardindex.digest(entries), cardindex.digest(list(reversed(entries))))
        self.add("C-2", body="y\n")
        self.assertNotEqual(cardindex.digest(entries), cardindex.digest(self.entries()))

    def test_writes_nothing_under_cards_and_hostile_title_verbatim(self):
        hostile = "x'); DROP TABLE cards; --"
        self.add("C-1", title=hostile)
        (self.cards / "archive").mkdir()
        (self.cards / "archive" / "C-9.md").write_text(card_text("C-9", status="done"), encoding="utf-8")
        before = snapshot(self.cards)
        cardindex.ensure(self.state)
        cardindex.ensure(self.state)
        self.assertEqual(snapshot(self.cards), before)
        self.assertFalse([name for name in snapshot(self.cards) if name.endswith(".lock")])
        self.assertEqual(self.query("SELECT title FROM cards WHERE id = 'C-1'"), [(hostile,)])
        self.assertEqual(cardindex.counts(self.index)["cards"], 2)


class FailureTest(IndexCase):
    def test_failed_build_keeps_old_index_and_no_temp(self):
        self.add("C-1")
        for name, seeded in (("no_old_index", False), ("old_index", True)):
            with self.subTest(name):
                if seeded:
                    cardindex.ensure(self.state)
                    old = self.index.read_bytes()
                self.add("C-1", title=f"changed {name}")
                with mock.patch.object(cardindex, "_fill", side_effect=sqlite3.OperationalError("boom")):
                    result = cardindex.run_index(self.state)
                self.assertEqual(result["status"], "error")
                self.assertEqual(self.temps(), [])
                if seeded:
                    self.assertEqual(self.index.read_bytes(), old)
                else:
                    self.assertFalse(self.index.exists())

    def test_unreadable_card_keeps_old_index(self):
        self.add("C-1")
        cardindex.ensure(self.state)
        old = self.index.read_bytes()
        (self.cards / "C-2.md").write_text("no front matter", encoding="utf-8")
        result = cardindex.run_index(self.state)
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(self.index.read_bytes(), old)
        self.assertEqual(self.temps(), [])

    def test_symlinked_index_refused(self):
        self.add("C-1")
        outside = self.outside()
        os.symlink(outside, self.index)
        result = cardindex.run_index(self.state)
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(outside.read_bytes(), b"outside")
        self.assertTrue(self.index.is_symlink())
        self.assertEqual(self.temps(), [])

    def _plant_after_check(self, outside: Path, seen: list[int]):
        """Swap the freshly created temporary for a symlink right after the builder's fstat check passed."""
        real_open, real_fstat = os.open, os.fstat
        created: dict[int, Path] = {}

        def opening(path, flags, *args, **kwargs):
            descriptor = real_open(path, flags, *args, **kwargs)
            if cardindex.TEMP_PREFIX in str(path) and str(path).endswith(cardindex.INDEX_NAME):
                created[descriptor] = Path(path)
            return descriptor

        def statting(descriptor):
            info = real_fstat(descriptor)
            built = created.pop(descriptor, None) if isinstance(descriptor, int) else None
            if built is not None:
                seen.append(built.parent.stat().st_mode & 0o777)
                built.unlink()
                os.symlink(outside, built)
            return info

        return mock.patch.multiple("os", open=opening, fstat=statting)

    @unittest.skipUnless(hasattr(sqlite3.Connection, "serialize"), "sqlite3.Connection.serialize needs Python >= 3.11")
    def test_symlinked_temp_refused(self):
        self.add("C-1")
        outside = self.outside(b"")
        seen: list[int] = []
        with self._plant_after_check(outside, seen):
            result = cardindex.run_index(self.state)
        self.assertEqual(seen, [0o700])
        self.assertNotEqual(result["status"], "success")
        self.assertEqual(outside.read_bytes(), b"")
        self.assertFalse(self.index.exists())
        self.assertEqual(self.temps(), [])

    def test_fallback_path_refuses_symlink_planted_before_creation(self):
        self.add("C-1")
        outside = self.outside(b"")
        real_mkdtemp = tempfile.mkdtemp

        def planting(*args, **kwargs):
            directory = real_mkdtemp(*args, **kwargs)
            os.symlink(outside, Path(directory) / cardindex.INDEX_NAME)
            return directory

        with mock.patch.object(cardindex, "_has_serialize", return_value=False), \
                mock.patch("tempfile.mkdtemp", side_effect=planting):
            result = cardindex.run_index(self.state)
        self.assertNotEqual(result["status"], "success")
        self.assertEqual(outside.read_bytes(), b"")
        self.assertFalse(self.index.exists())
        self.assertEqual(self.temps(), [])

    def test_fallback_path_builds_when_serialize_is_absent(self):
        self.add("C-1")
        with mock.patch.object(cardindex, "_has_serialize", return_value=False):
            result = cardindex.run_index(self.state)
        self.assertEqual(result["status"], "success")
        self.assertEqual(cardindex.counts(self.index)["cards"], 1)
        self.assertEqual(self.temps(), [])

    def test_hardlinked_temp_refused(self):
        self.add("C-1")
        outside = self.outside()
        real_mkdtemp = tempfile.mkdtemp

        def planting(*args, **kwargs):
            directory = real_mkdtemp(*args, **kwargs)
            os.link(outside, Path(directory) / cardindex.INDEX_NAME)
            return directory

        with mock.patch("tempfile.mkdtemp", side_effect=planting):
            result = cardindex.run_index(self.state)
        self.assertNotEqual(result["status"], "success")
        self.assertEqual(outside.read_bytes(), b"outside")
        self.assertFalse(self.index.exists())
        self.assertEqual(self.temps(), [])

    def test_old_sqlite_fails_closed(self):
        self.add("C-1")
        with mock.patch.object(sqlite3, "sqlite_version_info", (3, 30, 1)):
            result = cardindex.run_index(self.state)
        self.assertEqual(result["status"], "needs_human")
        self.assertFalse(self.index.exists())
        self.assertEqual(self.temps(), [])

    def test_no_fts5_fails_closed(self):
        self.add("C-1")
        with mock.patch.object(cardindex, "fts5_available", return_value=False):
            result = cardindex.run_index(self.state)
        self.assertEqual(result["status"], "needs_human")
        self.assertIn("FTS5", result["summary"])
        self.assertFalse(self.index.exists())

    def test_unmigrated_refused_no_index(self):
        for setup in ("no_cards", "no_view"):
            with self.subTest(setup):
                tmp = Path(tempfile.mkdtemp())
                self.addCleanup(__import__("shutil").rmtree, tmp)
                if setup == "no_view":
                    (tmp / "cards").mkdir()
                before = snapshot(tmp)
                result = cardindex.run_index(tmp)
                self.assertEqual(result["status"], "needs_human")
                self.assertIn("not migrated", result["summary"])
                self.assertEqual(snapshot(tmp), before)


SCRIPTS = str(Path(__file__).resolve().parents[1])
HOLDER = (
    "import sys, time\n"
    f"sys.path.insert(0, {SCRIPTS!r})\n"
    "import state\n"
    "from pathlib import Path\n"
    "tmp = Path(sys.argv[1])\n"
    "with state.locked(tmp):\n"
    "    (tmp / 'index.sqlite').write_bytes(b'partial build')\n"
    "    print('ready', flush=True)\n"
    "    time.sleep(120)\n"
)


class SweepCase(IndexCase):
    TMP_NAME = "index.sqlite.tmp-abcd1234"

    def make_tmp(self, name: str | None = None) -> Path:
        path = self.state / (name or self.TMP_NAME)
        path.mkdir(mode=0o700)
        return path

    def start_holder(self, tmp: Path) -> subprocess.Popen:
        process = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(self.stop, process)
        self.assertEqual(process.stdout.readline().strip(), "ready")
        return process

    @staticmethod
    def stop(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.send_signal(signal.SIGKILL)
        process.wait()

    def kept(self, result: dict) -> dict:
        return {item["name"]: item["reason"] for item in result["data"]["tmp_kept"]}


class SweepTest(SweepCase):
    def test_probe_flock_conflicts_across_descriptors(self):
        path = self.root / "probe.lock"
        path.write_bytes(b"")
        first = os.open(path, os.O_RDONLY)
        second = os.open(path, os.O_RDONLY)
        try:
            fcntl.flock(first, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.close(first)
            first = -1
            fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            for descriptor in (first, second):
                if descriptor >= 0:
                    os.close(descriptor)

    def test_index_removes_tmp_of_killed_build(self):
        self.add("C-1")
        tmp = self.make_tmp()
        process = self.start_holder(tmp)
        self.assertEqual(sorted(os.listdir(tmp)), [".lock", "index.sqlite"])
        process.send_signal(signal.SIGKILL)
        process.wait()
        result = cardindex.run_index(self.state)
        self.assertEqual(result["status"], "success")
        self.assertFalse(tmp.exists())
        self.assertEqual(result["data"]["tmp_removed"], [self.TMP_NAME])
        self.assertEqual(result["data"]["tmp_kept"], [])
        self.assertEqual(cardindex.counts(self.index)["cards"], 1)

    def test_index_keeps_tmp_of_running_build(self):
        self.add("C-1")
        tmp = self.make_tmp()
        self.start_holder(tmp)
        before = snapshot(tmp)
        result = cardindex.run_index(self.state)
        self.assertEqual(result["status"], "success")
        self.assertEqual(snapshot(tmp), before)
        self.assertEqual(self.kept(result), {self.TMP_NAME: "in_use"})
        self.assertEqual(result["data"]["tmp_removed"], [])

    def test_index_ignores_symlink_and_foreign_names(self):
        self.add("C-1")
        outside = self.root / "outside_dir"
        outside.mkdir()
        (outside / ".lock").write_bytes(b"")
        (outside / "index.sqlite").write_bytes(b"keep")
        before = snapshot(outside)
        os.symlink(outside, self.state / self.TMP_NAME)
        foreign = self.state / "index.sqlite.tmp-zz"
        foreign.mkdir()
        result = cardindex.run_index(self.state)
        self.assertEqual(self.kept(result), {self.TMP_NAME: "not_a_directory"})
        self.assertEqual(snapshot(outside), before)
        self.assertTrue(foreign.is_dir())
        self.assertNotIn("index.sqlite.tmp-zz", str(result["data"]))
        self.assertEqual(result["status"], "warnings")

    def test_index_reports_unproven_tmp(self):
        self.add("C-1")
        bare = self.make_tmp("index.sqlite.tmp-aaaaaaaa")
        (bare / "index.sqlite").write_bytes(b"x")
        extra = self.make_tmp("index.sqlite.tmp-bbbbbbbb")
        (extra / ".lock").write_bytes(b"")
        (extra / "other.txt").write_bytes(b"y")
        before = (snapshot(bare), snapshot(extra))
        result = cardindex.run_index(self.state)
        self.assertEqual(self.kept(result), {"index.sqlite.tmp-aaaaaaaa": "no_owner_lock",
                                             "index.sqlite.tmp-bbbbbbbb": "unexpected_entry"})
        self.assertEqual((snapshot(bare), snapshot(extra)), before)
        self.assertEqual(result["status"], "warnings")
        self.assertIn("advisory", result["summary"])

    def test_owner_lock_symlink_or_hard_link_kept(self):
        self.add("C-1")
        outside = self.outside()
        linked = self.make_tmp("index.sqlite.tmp-aaaaaaaa")
        os.symlink(outside, linked / ".lock")
        hard = self.make_tmp("index.sqlite.tmp-bbbbbbbb")
        os.link(outside, hard / ".lock")
        nlink = os.stat(outside).st_nlink
        result = cardindex.run_index(self.state)
        self.assertEqual(self.kept(result), {"index.sqlite.tmp-aaaaaaaa": "unsafe_owner_lock",
                                             "index.sqlite.tmp-bbbbbbbb": "unsafe_owner_lock"})
        self.assertEqual(outside.read_bytes(), b"outside")
        self.assertEqual(os.stat(outside).st_nlink, nlink)
        self.assertTrue((linked / ".lock").is_symlink())
        self.assertTrue((hard / ".lock").exists())

    def test_build_holds_owner_lock_and_leaves_no_tmp(self):
        self.add("C-1")
        probes: list[bool] = []
        real = cardindex._build_in

        def probing(tmp, *args):
            descriptor = os.open(tmp / ".lock", os.O_RDONLY)
            try:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    probes.append(False)
                except BlockingIOError:
                    probes.append(True)
            finally:
                os.close(descriptor)
            return real(tmp, *args)

        with mock.patch.object(cardindex, "_build_in", side_effect=probing):
            result = cardindex.run_index(self.state)
        self.assertEqual(probes, [True])
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.temps(), [])

    def test_sweep_between_open_and_flock_makes_build_refuse(self):
        self.add("C-1")
        cardindex.ensure(self.state)
        old = self.index.read_bytes()
        self.add("C-1", title="changed")
        real = fcntl.flock
        swept: list[dict] = []

        def racing(descriptor, operation):
            if operation == fcntl.LOCK_EX and not swept:
                swept.append(cardindex.sweep_stale(self.state))
            return real(descriptor, operation)

        with mock.patch.object(state.fcntl, "flock", side_effect=racing):
            result = cardindex.run_index(self.state)
        self.assertEqual(len(swept[0]["removed"]), 1)
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(self.index.read_bytes(), old)
        self.assertEqual(self.temps(), [])

    def test_refusal_sweeps_nothing(self):
        shutil_tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, shutil_tmp)
        dead = shutil_tmp / self.TMP_NAME
        dead.mkdir()
        (dead / ".lock").write_bytes(b"")
        result = cardindex.run_index(shutil_tmp)
        self.assertEqual(result["status"], "needs_human")
        self.assertTrue((dead / ".lock").exists())


if __name__ == "__main__":
    unittest.main()
