"""Bounded events.jsonl read at session start (AC10, RC6, W1): state.read_events_tail, hygiene, panel, hook."""
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hygiene  # noqa: E402
import panel  # noqa: E402
import state  # noqa: E402
from tests import panel_fixtures as fx  # noqa: E402
from tests.test_session_hook import CONFIG as HOOK_CONFIG, HookCase  # noqa: E402

NOW = datetime(2026, 12, 1, 10, 30)
HUGE = 10**9
SCRIPTS = Path(__file__).resolve().parents[1]


def events_path(state_dir: Path) -> Path:
    return state_dir / "events.jsonl"


def filler(count: int) -> bytes:
    return b"".join(
        (json.dumps({"n": n, "pad": "x" * 60}) + "\n").encode("utf-8") for n in range(count)
    )


def prepend_filler(state_dir: Path, count: int) -> int:
    """Put `count` filler events BEFORE the existing ones; returns the byte size of the existing events."""
    path = events_path(state_dir)
    existing = path.read_bytes()
    path.write_bytes(filler(count) + existing)
    return len(existing)


class TailCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)


class ReadEventsTailTest(TailCase):
    def test_small_file_equals_read_events(self) -> None:
        for n in range(5):
            state.append_event(self.tmp, {"n": n, "text": "é"})
        events, truncated = state.read_events_tail(self.tmp, HUGE)
        self.assertFalse(truncated)
        self.assertEqual(events, state.read_events(self.tmp))
        self.assertEqual(len(events), 5)

    def test_reads_only_the_last_max_bytes(self) -> None:
        events_path(self.tmp).write_bytes(filler(200))
        requested: list[int] = []
        real_fdopen = os.fdopen

        def spy(descriptor, mode="r", *args, **kwargs):
            handle = real_fdopen(descriptor, mode, *args, **kwargs)
            if "b" not in mode:
                return handle
            real_read = handle.read

            def read(size=-1):
                requested.append(size)
                return real_read(size)

            return mock.Mock(
                read=read, seek=handle.seek, __enter__=lambda s: s, __exit__=lambda s, *a: handle.close()
            )

        with mock.patch.object(state.os, "fdopen", spy):
            events, truncated = state.read_events_tail(self.tmp, 1000)
        self.assertTrue(truncated)
        self.assertTrue(requested)
        self.assertTrue(all(0 <= size <= 1000 for size in requested))
        self.assertNotIn(0, [event["n"] for event in events])
        self.assertEqual(events[-1]["n"], 199)

    def test_partial_first_line_is_ignored(self) -> None:
        events_path(self.tmp).write_bytes(filler(50))
        lines = events_path(self.tmp).read_bytes().splitlines(keepends=True)
        window = len(lines[-1]) + 10
        events, truncated = state.read_events_tail(self.tmp, window)
        self.assertTrue(truncated)
        self.assertEqual([event["n"] for event in events], [49])

    def test_first_line_of_a_truncated_window_is_always_dropped(self) -> None:
        events_path(self.tmp).write_bytes(filler(10))
        lines = events_path(self.tmp).read_bytes().splitlines(keepends=True)
        window = len(lines[-2]) + len(lines[-1])  # starts exactly at a line start
        events, truncated = state.read_events_tail(self.tmp, window)
        self.assertTrue(truncated)
        self.assertEqual([event["n"] for event in events], [9])
        again, truncated = state.read_events_tail(self.tmp, len(lines[-1]))
        self.assertTrue(truncated)
        self.assertEqual(again, [])

    def test_missing_file_is_empty_and_not_truncated(self) -> None:
        self.assertEqual(state.read_events_tail(self.tmp, 100), ([], False))

    def test_line_splitting_equals_read_events_with_unicode_separators(self) -> None:
        for n in range(6):
            state.append_event(self.tmp, {"n": n, "text": f"a b\u0085c{n}"})
        raw = events_path(self.tmp).read_bytes()
        self.assertIn(" ".encode("utf-8"), raw)
        whole = state.read_events(self.tmp)
        events, truncated = state.read_events_tail(self.tmp, HUGE)
        self.assertFalse(truncated)
        self.assertEqual(events, whole)
        lines = raw.splitlines(keepends=True)
        window = sum(len(line) for line in lines[-3:]) + 3
        events, truncated = state.read_events_tail(self.tmp, window)
        self.assertTrue(truncated)
        self.assertEqual(events, whole[-2:])
        self.assertEqual(events, state.read_events(self.tmp)[len(whole) - len(events):])

    def test_undecodable_window_raises(self) -> None:
        events_path(self.tmp).write_bytes(filler(3) + b"\xff\xfe\n" + filler(1))
        with self.assertRaises(UnicodeDecodeError):
            state.read_events_tail(self.tmp, HUGE)


def edited_baseline(state_dir: Path) -> str:
    """Edit the baseline by hand (no new digest event); returns the sha256 of the edited file."""
    path = state_dir / hygiene.BASELINE_NAME
    path.write_text(path.read_text(encoding="utf-8").replace('"test"', '"edited"'), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


class BoundedBaselineTest(TailCase):
    def test_bounded_load_equals_whole_load_when_digest_is_in_the_window(self) -> None:
        state_dir = fx.make_state(self.tmp)
        size = prepend_filler(state_dir, 100)
        whole = hygiene.load_baseline(state_dir)
        self.assertEqual(hygiene.load_baseline(state_dir, events_max_bytes=size + 50), whole)
        self.assertEqual(hygiene.load_baseline(state_dir, events_max_bytes=HUGE), whole)

    def test_last_digest_in_the_window_wins(self) -> None:
        state_dir = fx.make_state(self.tmp)
        valid = events_path(state_dir).read_bytes()
        stale = (json.dumps({"baseline_sha256": "0" * 64}) + "\n").encode("utf-8")
        events_path(state_dir).write_bytes(stale + valid)
        self.assertEqual(
            hygiene.load_baseline(state_dir, events_max_bytes=HUGE), hygiene.load_baseline(state_dir)
        )
        events_path(state_dir).write_bytes(valid + stale)
        messages = []
        for bound in (None, HUGE, len(valid + stale)):
            with self.assertRaises(hygiene.HygieneError) as caught:
                hygiene.load_baseline(state_dir, events_max_bytes=bound)
            messages.append(str(caught.exception))
        self.assertEqual(len(set(messages)), 1)
        self.assertIn("does not match", messages[0])

    def test_digest_before_the_window_raises_digest_out_of_window(self) -> None:
        state_dir = fx.make_state(self.tmp)
        whole = hygiene.load_baseline(state_dir)
        with events_path(state_dir).open("ab") as handle:
            handle.write(filler(100))
        with self.assertRaises(hygiene.DigestOutOfWindow):
            hygiene.load_baseline(state_dir, events_max_bytes=2000)
        self.assertEqual(hygiene.load_baseline(state_dir), whole)

    def test_untruncated_window_without_digest_keeps_the_no_digest_error(self) -> None:
        state_dir = fx.make_state(self.tmp)
        events_path(state_dir).write_bytes(filler(2))
        with self.assertRaises(hygiene.HygieneError) as caught:
            hygiene.load_baseline(state_dir, events_max_bytes=HUGE)
        self.assertNotIsInstance(caught.exception, hygiene.DigestOutOfWindow)
        self.assertIn("no digest record", str(caught.exception))

    def test_crafted_tail_of_a_cut_line_is_never_a_digest(self) -> None:
        state_dir = fx.make_state(self.tmp)
        digest = edited_baseline(state_dir)
        forged = json.dumps({"baseline_sha256": digest})
        with events_path(state_dir).open("ab") as handle:
            handle.write(filler(20) + ('{"x": 1}' + forged + "\n").encode("utf-8"))
        window = len(forged) + 1  # the window starts at the second `{`
        with self.assertRaises(hygiene.DigestOutOfWindow):
            hygiene.load_baseline(state_dir, events_max_bytes=window)
        with self.assertRaises(hygiene.HygieneError):
            hygiene.load_baseline(state_dir)

    def test_default_call_never_uses_the_tail(self) -> None:
        state_dir = fx.make_state(self.tmp)
        with mock.patch.object(state, "read_events_tail", side_effect=AssertionError("tail used")):
            self.assertEqual(hygiene.load_baseline(state_dir)["version"], 1)
            self.assertEqual(hygiene.load_baseline(state_dir, None)["version"], 1)


class PanelBoundedEventsTest(TailCase):
    def build(self, state_dir: Path) -> dict:
        return panel.build(state_dir, fx.CONFIG, now=NOW)

    def large_state(self) -> tuple[Path, int]:
        state_dir = fx.make_state(self.tmp)
        board = fx.BOARD.replace("## Inbox\n", "## Inbox\n- [I-9] No track here\n")
        (state_dir / "board.md").write_text(board, encoding="utf-8")
        return state_dir, prepend_filler(state_dir, 200)

    def test_panel_equals_whole_read_on_a_large_events_file(self) -> None:
        state_dir, size = self.large_state()
        with mock.patch.object(panel, "EVENTS_TAIL_BYTES", HUGE):
            whole = self.build(state_dir)
        with mock.patch.object(panel, "EVENTS_TAIL_BYTES", size + 50):
            bounded = self.build(state_dir)
        self.assertEqual(bounded["hygiene"], whole["hygiene"])
        self.assertEqual(panel.render_compact(bounded), panel.render_compact(whole))
        self.assertEqual(bounded["hygiene"]["status"], "red")
        self.assertEqual(bounded["hygiene"]["new"], 1)

    def test_digest_outside_the_window_is_unknown_never_green(self) -> None:
        state_dir = fx.make_state(self.tmp)
        with events_path(state_dir).open("ab") as handle:
            handle.write(filler(100))
        with mock.patch.object(panel, "EVENTS_TAIL_BYTES", 2000):
            result = self.build(state_dir)["hygiene"]
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "too large")
        self.assertFalse(result["available"])

    def test_undecodable_window_is_unknown_never_green(self) -> None:
        state_dir = fx.make_state(self.tmp)
        with events_path(state_dir).open("ab") as handle:
            handle.write(b"\xff\xfe broken\n")
        with mock.patch.object(panel, "EVENTS_TAIL_BYTES", HUGE):
            result = self.build(state_dir)["hygiene"]
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["available"])

    def test_whole_history_is_still_readable(self) -> None:
        self.assertEqual(panel.EVENTS_TAIL_BYTES, 4_000_000)
        state_dir, _ = self.large_state()
        self.assertEqual(len(state.read_events(state_dir)), 201)


class SourceScanTest(unittest.TestCase):
    def sources(self) -> list[Path]:
        files = list(SCRIPTS.glob("*.py"))
        files += list((SCRIPTS.parent / "integrations").rglob("*.py"))
        return files

    def test_events_max_bytes_is_passed_only_by_the_panel(self) -> None:
        argument = re.compile(r"events_max_bytes\s*=")
        tail_call = re.compile(r"(?<!def )read_events_tail\(")
        passing = {p.name for p in self.sources() if argument.search(p.read_text(encoding="utf-8"))}
        calling = {p.name for p in self.sources() if tail_call.search(p.read_text(encoding="utf-8"))}
        self.assertEqual(passing, {"panel.py"})
        self.assertEqual(calling, {"hygiene.py"})


class HookBoundedEventsTest(HookCase):
    def large_events(self) -> int:
        return prepend_filler(self.state, 200)

    def test_hook_prints_the_whole_read_panel_on_a_large_events_file(self) -> None:
        size = self.large_events()
        with mock.patch.object(panel, "EVENTS_TAIL_BYTES", HUGE):
            expected = panel.render_compact(panel.build(self.state, HOOK_CONFIG))
        with mock.patch.object(panel, "EVENTS_TAIL_BYTES", size + 50):
            out = self.run_main().decode("utf-8")
        self.assertEqual(out, expected + "\n")

    def test_hook_shows_hygiene_unavailable_when_digest_is_outside(self) -> None:
        with events_path(self.state).open("ab") as handle:
            handle.write(filler(100))
        with mock.patch.object(panel, "EVENTS_TAIL_BYTES", 2000):
            out = self.run_main().decode("utf-8")
        self.assertIn("Hygiene: unavailable (too large)", out)


if __name__ == "__main__":
    unittest.main()
