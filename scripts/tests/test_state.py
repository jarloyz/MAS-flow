"""state.py events: the ASCII writer owned by state, and planlane.append_event delegating to it (AC5)."""
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
