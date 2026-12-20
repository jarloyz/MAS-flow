"""state.py events: the ASCII writer owned by state, and planlane.append_event delegating to it (AC5)."""
import errno
import fcntl
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import planlane  # noqa: E402
import state  # noqa: E402

EVENT = {"message": "café", "sep": "a b\u0085c", "emoji": "\U0001F600", "n": 1}
GOLDEN = (b'{"message": "caf\\u00e9", "sep": "a b\\u0085c", "emoji": "\\ud83d\\ude00", "n": 1}\n')


class AppendAsciiEventTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name) / "state"

    def test_append_ascii_event_golden_bytes(self):
        state.append_ascii_event(self.dir, EVENT)
        self.assertEqual((self.dir / "events.jsonl").read_bytes(), GOLDEN)

    def test_append_ascii_event_one_line_per_event(self):
        state.append_ascii_event(self.dir, EVENT)
        state.append_ascii_event(self.dir, {"n": 2, "message": "ñ"})
        data = (self.dir / "events.jsonl").read_bytes()
        self.assertEqual(data.count(b"\n"), 2)
        self.assertTrue(all(byte < 0x80 for byte in data))
        self.assertEqual(state.read_events(self.dir), [EVENT, {"n": 2, "message": "ñ"}])

    def test_append_event_stays_non_ascii(self):
        state.append_event(self.dir, {"message": "café"})
        self.assertIn("é".encode("utf-8"), (self.dir / "events.jsonl").read_bytes())

    def test_planlane_append_event_delegates_to_state(self):
        with mock.patch.object(state, "append_ascii_event") as writer:
            planlane.append_event(self.dir, EVENT)
        writer.assert_called_once_with(self.dir, EVENT)
        planlane.append_event(self.dir, EVENT)
        self.assertEqual((self.dir / "events.jsonl").read_bytes(), GOLDEN)


class SafePrimitivesCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.dir = self.root / "state"
        self.dir.mkdir()
        self.outside = self.root / "outside.txt"
        self.outside.write_text("keep\n", encoding="utf-8")


class ProbeTest(SafePrimitivesCase):
    def test_probe_nofollow_creat_dangling_symlink_eloop(self):
        link = self.root / "dangling"
        link.symlink_to(self.root / "nowhere")
        with self.assertRaises(OSError) as caught:
            os.open(link, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        self.assertEqual(caught.exception.errno, errno.ELOOP)
        self.assertFalse((self.root / "nowhere").exists())

    def test_probe_nonblock_open_readerless_fifo_enxio(self):
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        with self.assertRaises(OSError) as caught:
            os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        self.assertEqual(caught.exception.errno, errno.ENXIO)

    def test_probe_flock_conflicts_between_fds_same_process(self):
        first = os.open(self.outside, os.O_RDWR)
        second = os.open(self.outside, os.O_RDWR)
        self.addCleanup(os.close, first)
        self.addCleanup(os.close, second)
        fcntl.flock(first, fcntl.LOCK_EX)
        with self.assertRaises(BlockingIOError):
            fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)


class LockedTest(SafePrimitivesCase):
    def test_locked_refuses_unsafe_lock_files(self):
        lock = self.dir / ".lock"
        target = self.root / "target-not-created"

        def symlink_outside():
            lock.symlink_to(self.outside)

        def symlink_dangling():
            lock.symlink_to(target)

        def directory():
            lock.mkdir()

        def fifo():
            os.mkfifo(lock)

        def with_content():
            lock.write_text("x", encoding="utf-8")

        def hard_link():
            os.link(self.outside, lock)

        for name, make in (("symlink", symlink_outside), ("dangling", symlink_dangling), ("directory", directory),
                           ("fifo", fifo), ("content", with_content), ("hardlink", hard_link)):
            with self.subTest(name):
                if lock.is_dir() and not lock.is_symlink():
                    lock.rmdir()
                elif os.path.lexists(lock):
                    lock.unlink()
                make()
                with self.assertRaises(state.UnsafeFileError):
                    with state.locked(self.dir):
                        self.fail("lock must not be taken")
                self.assertEqual(self.outside.read_bytes(), b"keep\n")
                self.assertFalse(target.exists())

    def test_locked_refuses_hard_link_to_empty_file(self):
        empty = self.root / "empty.txt"
        empty.write_bytes(b"")
        os.link(empty, self.dir / ".lock")
        with self.assertRaises(state.UnsafeFileError):
            with state.locked(self.dir):
                self.fail("lock must not be taken")

    def test_locked_empty_lock_works_and_yields_identity(self):
        with state.locked(self.dir) as identity:
            info = (self.dir / ".lock").stat()
            self.assertEqual(identity, (info.st_dev, info.st_ino))
        with state.locked(self.dir):
            pass
        self.assertEqual((self.dir / ".lock").read_bytes(), b"")

    def test_locked_non_blocking_refuses_a_held_lock(self):
        with state.locked(self.dir):
            other = os.open(self.dir / ".lock", os.O_RDWR)
            self.addCleanup(os.close, other)
            with self.assertRaises(state.LockBusy):
                with state.locked(self.dir, blocking=False):
                    self.fail("lock must not be taken")
        self.assertTrue(issubclass(state.LockBusy, state.UnsafeFileError))

    def test_locked_non_blocking_takes_a_free_lock(self):
        with state.locked(self.dir, blocking=False) as identity:
            info = (self.dir / ".lock").stat()
            self.assertEqual(identity, (info.st_dev, info.st_ino))
        with state.locked(self.dir, blocking=False):
            pass

    def test_locked_busy_closes_its_descriptor(self):
        def open_count():
            return len(os.listdir("/proc/self/fd"))

        with state.locked(self.dir):
            before = open_count()
            for _ in range(3):
                with self.assertRaises(state.LockBusy):
                    with state.locked(self.dir, blocking=False):
                        self.fail("lock must not be taken")
            self.assertEqual(open_count(), before)


class WriteAtomicTest(SafePrimitivesCase):
    def setUp(self):
        super().setUp()
        self.dest = self.dir / "file.md"
        self.tmp_path = self.dir / "file.md.tmp"

    def test_write_atomic_refuses_linked_or_dir_tmp(self):
        os.link(self.outside, self.tmp_path)
        with self.assertRaises(state.UnsafeFileError):
            state.write_atomic(self.dest, "new")
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")
        self.assertFalse(self.dest.exists())
        self.tmp_path.unlink()
        self.tmp_path.mkdir()
        with self.assertRaises(state.UnsafeFileError):
            state.write_atomic(self.dest, "new")
        self.assertTrue(self.tmp_path.is_dir())

    def test_write_atomic_removes_and_recreates_leftover_tmp(self):
        self.tmp_path.write_text("old", encoding="utf-8")
        old_inode = self.tmp_path.stat().st_ino
        state.write_atomic(self.dest, "fresh")
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "fresh")
        self.assertFalse(self.tmp_path.exists())
        self.tmp_path.symlink_to(self.outside)
        state.write_atomic(self.dest, "again")
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "again")
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")
        self.assertFalse(self.tmp_path.is_symlink())
        self.assertNotEqual(self.dest.stat().st_ino, self.outside.stat().st_ino)
        self.assertIsInstance(old_inode, int)

    def test_write_atomic_leftover_tmp_held_open_cannot_reach_destination(self):
        self.tmp_path.write_text("old", encoding="utf-8")
        held = os.open(self.tmp_path, os.O_WRONLY)
        self.addCleanup(os.close, held)
        state.write_atomic(self.dest, "fresh")
        inode = self.dest.stat().st_ino
        os.write(held, b"EVIL")
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "fresh")
        self.assertEqual(self.dest.stat().st_ino, inode)

    def test_write_atomic_second_eexist_is_refused(self):
        self.tmp_path.write_text("old", encoding="utf-8")
        with mock.patch.object(state, "unlink_if_same", return_value=True) as remover:
            with self.assertRaises(state.UnsafeFileError):
                state.write_atomic(self.dest, "new")
        remover.assert_called_once()
        self.assertFalse(self.dest.exists())

    def test_write_atomic_never_tries_to_remove_directory_tmp(self):
        self.tmp_path.mkdir()
        with mock.patch.object(state, "unlink_if_same") as remover:
            with self.assertRaises(state.UnsafeFileError):
                state.write_atomic(self.dest, "new")
        remover.assert_not_called()

    def test_write_atomic_check_failure_keeps_destination(self):
        self.dest.write_text("kept", encoding="utf-8")

        def boom():
            raise RuntimeError("no")

        with self.assertRaises(RuntimeError):
            state.write_atomic(self.dest, "new", check=boom)
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "kept")
        self.assertFalse(self.tmp_path.exists())

    def test_write_atomic_runs_check_before_replace(self):
        seen = []
        state.write_atomic(self.dest, "new", check=lambda: seen.append(self.dest.exists()))
        self.assertEqual(seen, [False])
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "new")


class UnlinkIfSameTest(SafePrimitivesCase):
    def identity(self, path):
        info = os.lstat(path)
        return (info.st_dev, info.st_ino)

    def test_unlink_if_same_keeps_other_inode_and_symlink(self):
        victim = self.dir / "victim"
        victim.write_text("a", encoding="utf-8")
        self.assertTrue(state.unlink_if_same(victim, self.identity(victim)))
        self.assertFalse(victim.exists())
        victim.symlink_to(self.outside)
        self.assertTrue(state.unlink_if_same(victim, self.identity(victim)))
        self.assertFalse(victim.is_symlink())
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")
        victim.write_text("a", encoding="utf-8")
        old = self.identity(victim)
        victim.unlink()
        victim.write_text("b", encoding="utf-8")
        self.assertFalse(state.unlink_if_same(victim, old))
        self.assertEqual(victim.read_text(encoding="utf-8"), "b")
        victim.unlink()
        victim.symlink_to(self.outside)
        self.assertFalse(state.unlink_if_same(victim, old))
        self.assertTrue(victim.is_symlink())
        victim.unlink()
        victim.mkdir()
        self.assertFalse(state.unlink_if_same(victim, self.identity(victim)))
        self.assertTrue(victim.is_dir())
        victim.rmdir()
        self.assertFalse(state.unlink_if_same(victim, old))

    def test_unlink_if_same_with_dir_fd(self):
        sub = self.dir / "sub"
        sub.mkdir()
        target = sub / "victim"
        target.write_text("a", encoding="utf-8")
        handle = os.open(sub, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, handle)
        identity = self.identity(target)
        self.assertFalse(state.unlink_if_same("victim", (0, 0), dir_fd=handle))
        self.assertTrue(target.exists())
        for bad in ("sub/victim", "../outside", ".", "..", ""):
            self.assertFalse(state.unlink_if_same(bad, identity, dir_fd=handle), bad)
        self.assertTrue(target.exists())
        self.assertTrue(state.unlink_if_same("victim", identity, dir_fd=handle))
        self.assertFalse(target.exists())
        self.assertFalse(state.unlink_if_same("victim", identity, dir_fd=handle))
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")


class EventSafetyTest(SafePrimitivesCase):
    def test_append_refuses_hard_linked_log(self):
        os.link(self.outside, self.dir / "events.jsonl")
        with self.assertRaises(state.EventLogError):
            state.append_event(self.dir, {"a": 1})
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")

    def test_check_event_log_refuses_hard_link(self):
        os.link(self.outside, self.dir / "events.jsonl")
        with self.assertRaises(state.EventLogError):
            state.check_event_log(self.dir)

    def test_append_to_directory_raises_event_log_error(self):
        (self.dir / "events.jsonl").mkdir()
        with self.assertRaises(state.EventLogError):
            state.append_event(self.dir, {"a": 1})

    def test_append_to_readerless_fifo_returns_with_event_log_error(self):
        os.mkfifo(self.dir / "events.jsonl")
        caught: list[BaseException] = []

        def attempt():
            try:
                state.append_event(self.dir, {"a": 1})
            except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
                caught.append(exc)

        thread = threading.Thread(target=attempt, daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(caught), 1)
        self.assertIsInstance(caught[0], state.EventLogError)


class EventReadSafetyTest(SafePrimitivesCase):
    def attempt(self, reader):
        caught: list[BaseException] = []

        def run():
            try:
                reader()
            except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
                caught.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "reader blocked")
        return caught

    def test_read_events_refuses_fifo_dir_symlink(self):
        events = self.dir / "events.jsonl"
        readers = {"read_events": lambda: state.read_events(self.dir),
                   "read_events_tail": lambda: state.read_events_tail(self.dir, 1024)}
        makers = {"fifo": lambda: os.mkfifo(events), "directory": events.mkdir,
                  "symlink": lambda: events.symlink_to(self.outside)}
        for reader_name, reader in readers.items():
            for kind, make in makers.items():
                with self.subTest(reader=reader_name, kind=kind):
                    make()
                    try:
                        caught = self.attempt(reader)
                    finally:
                        if events.is_dir() and not events.is_symlink():
                            events.rmdir()
                        else:
                            events.unlink()
                    self.assertEqual(len(caught), 1, caught)
                    self.assertIsInstance(caught[0], state.EventLogError)
                    self.assertIn("events.jsonl", str(caught[0]))
                    self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")

    def test_read_events_missing_and_regular_unchanged(self):
        self.assertEqual(state.read_events(self.dir), [])
        self.assertEqual(state.read_events_tail(self.dir, 10), ([], False))
        self.assertFalse((self.dir / "events.jsonl").exists())
        (self.dir / "events.jsonl").write_text('{"n": 1}\nnot json\n{"n": 2}\n{"n": 3}\n', encoding="utf-8")
        self.assertEqual(state.read_events(self.dir), [{"n": 1}, {"n": 2}, {"n": 3}])
        self.assertEqual(state.read_events_tail(self.dir, 1024),
                         ([{"n": 1}, {"n": 2}, {"n": 3}], False))
        # window of 14 bytes starts inside the {"n": 2} line: it is cut, only {"n": 3} survives
        self.assertEqual(state.read_events_tail(self.dir, 14), ([{"n": 3}], True))


if __name__ == "__main__":
    unittest.main()
