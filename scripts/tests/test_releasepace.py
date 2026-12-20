import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import releasepace as rp  # noqa: E402

NOW = datetime(2026, 6, 30, 12, 0, tzinfo=timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def ev(moment, story, track="full", agent="planner", mode="plan", status="success"):
    return {"ts": iso(moment), "story": story, "track": track, "agent": agent, "mode": mode, "status": status}


def closed(story, start, end, track="full"):
    return [ev(start, story, track), ev(end, story, track, "masflow", "archive_story")]


def card(cid, state, track="full"):
    return {"id": cid, "state": state, "track": track}


PACES = {"full": {"closed": 4, "throughput_week": 1.0, "median_lead_hours": 10.0}}


class MedianTest(unittest.TestCase):
    def test_median_odd_even_empty(self):
        self.assertEqual(rp.median([3, 1, 2]), 2)
        self.assertEqual(rp.median([4, 1, 3, 2]), 2.5)
        self.assertIsNone(rp.median([]))


class PaceTest(unittest.TestCase):
    def test_pace_counts_only_stories_closed_in_window(self):
        events = (closed("OLD", NOW - timedelta(days=29), NOW - timedelta(days=28))
                  + closed("IN", NOW - timedelta(days=28), NOW - timedelta(days=27))
                  + closed("FUT", NOW - timedelta(hours=2), NOW + timedelta(hours=1)))
        result = rp.pace(events, NOW)
        self.assertEqual(result["full"]["closed"], 1)
        self.assertEqual(result["full"]["throughput_week"], 0.25)
        self.assertEqual(result["full"]["median_lead_hours"], 24.0)

    def test_track_joined_from_story_events(self):
        start = NOW - timedelta(days=3)
        events = [ev(start, "A", "standard"), ev(start + timedelta(hours=1), "A", "full"),
                  ev(start + timedelta(hours=2), "A", 5), ev(start + timedelta(hours=3), "A", "x" * 33),
                  {**ev(start + timedelta(hours=4), "A", "fast"), "plan": "P"},
                  ev(start + timedelta(hours=5), "A", None, "masflow", "archive_story")]
        self.assertEqual(list(rp.pace(events, NOW)), ["full"])

    def test_normal_track(self):
        self.assertEqual(rp.normal_track("full"), "full")
        for bad in (["a"], {}, 3, None, "", "x" * 33):
            self.assertEqual(rp.normal_track(bad), rp.NO_TRACK)

    def test_refused_archive_does_not_close(self):
        start = NOW - timedelta(days=3)
        events = [ev(start, "A"), ev(start + timedelta(hours=1), "A", agent="masflow", mode="archive_story", status="needs_human")]
        self.assertEqual(rp.pace(events, NOW), {})

    def test_hostile_events_are_skipped(self):
        start = NOW - timedelta(days=3)
        events = ["x", 3, None, [], {"story": "Z"}, {"ts": 5, "story": "Z"}, {"ts": "garbage", "story": "Z"},
                  {"ts": iso(start), "story": 7}, {"ts": "9" * 5000, "story": "Z"},
                  {"ts": "0001-01-01T00:00:00+05:00", "story": "H"},
                  ev(start, "A", None), ev(start, "B", "y" * 10000),
                  ev(start, "C", "full"), ev(start + timedelta(hours=1), "C", "full", "masflow", "archive_story")]
        self.assertEqual(rp.pace(events, NOW)["full"]["closed"], 1)
        self.assertEqual(rp.pace("nope", NOW), {})
        self.assertIsInstance(rp.starts(events), dict)


class LateTest(unittest.TestCase):
    def test_late_when_older_than_twice_median(self):
        starts = {"A": NOW - timedelta(hours=20, minutes=1), "B": NOW - timedelta(hours=20)}
        self.assertEqual(rp.late([("A", "full"), ("B", "full")], starts, PACES, NOW), ["A"])

    def test_card_absent_from_starts_is_not_late(self):
        starts = {"A": NOW - timedelta(days=90)}
        self.assertEqual(rp.late([("EPIC", "full"), ("A + B", "full")], starts, PACES, NOW), [])

    def test_track_without_closed_story_has_no_pace_and_is_never_late(self):
        starts = {"A": NOW - timedelta(days=90)}
        self.assertEqual(rp.late([("A", "fast"), ("A", rp.NO_TRACK)], starts, PACES, NOW), [])

    def test_unhashable_track_is_not_late_and_does_not_raise(self):
        starts = {"A": NOW - timedelta(days=90)}
        self.assertEqual(rp.late([("A", ["full"])], starts, PACES, NOW), [])

    def test_start_after_now_is_never_late(self):
        self.assertEqual(rp.late([("A", "full")], {"A": NOW + timedelta(days=1)}, PACES, NOW), [])

    def test_starts_includes_open_and_closed(self):
        events = closed("A", NOW - timedelta(days=2), NOW - timedelta(days=1)) + [ev(NOW - timedelta(days=1), "B")]
        self.assertEqual(set(rp.starts(events)), {"A", "B"})


class ForecastTest(unittest.TestCase):
    def test_verdict_arrives(self):
        result = rp.forecast([card("A", "done"), card("B", "in_progress")], PACES, 28, [])
        self.assertEqual(result, {"verdict": "arrives", "drop": []})

    def test_verdict_at_risk_late(self):
        result = rp.forecast([card("A", "in_progress")], PACES, 28, ["A"])
        self.assertEqual(result, {"verdict": "at risk", "drop": []})

    def test_verdict_at_risk_no_pace(self):
        self.assertEqual(rp.forecast([card("A", "not_started", "fast")], PACES, 28, [])["verdict"], "at risk")
        self.assertEqual(rp.forecast([card("A", "not_started", None)], PACES, 28, [])["verdict"], "at risk")

    def test_drop_not_started_first_and_only_as_needed(self):
        one = {"full": {"closed": 1}}
        cards = [card("I", "in_progress"), card("N", "not_started")]
        # capacity 1 over 28 days: excess 1
        self.assertEqual(rp.forecast(cards, one, 28, []), {"verdict": "does not arrive", "drop": ["N"]})
        # capacity 0: excess 2
        self.assertEqual(rp.forecast(cards, one, 27, [])["drop"], ["N", "I"])
        two = [card("N1", "not_started"), card("N2", "not_started")]
        self.assertEqual(rp.forecast(two, one, 28, [])["drop"], ["N2"])
        cards = [card("a1", "in_progress", "a"), card("a2", "not_started", "a"), card("b1", "not_started", "b"),
                 card("b2", "in_progress", "b"), card("a3", "not_started", "a")]
        paces = {"a": {"closed": 1}, "b": {"closed": 1}}
        # a: remaining 3, capacity 1 -> drop a3, a2; b: remaining 2 -> drop b1
        self.assertEqual(rp.forecast(cards, paces, 28, [])["drop"], ["a2", "b1", "a3"])

    def test_overdue_drops_every_card_not_done(self):
        cards = [card("D", "done"), card("I", "in_progress"), card("N", "not_started")]
        self.assertEqual(rp.forecast(cards, PACES, -1, []), {"verdict": "does not arrive", "drop": ["N", "I"]})

    def test_zero_days_left_with_remaining_does_not_arrive(self):
        result = rp.forecast([card("N", "not_started")], PACES, 0, [])
        self.assertEqual(result, {"verdict": "does not arrive", "drop": ["N"]})

    def test_all_done_arrives_with_zero_throughput(self):
        self.assertEqual(rp.pace([], NOW), {})
        self.assertEqual(rp.forecast([card("A", "done")], {}, 0, []), {"verdict": "arrives", "drop": []})

    def test_non_int_closed_counts_as_zero(self):
        cards = [card("N", "not_started")]
        for bad in (float("nan"), True, 2.5, "3"):
            result = rp.forecast(cards, {"full": {"closed": bad}}, 28, [])
            self.assertEqual(result, {"verdict": "does not arrive", "drop": ["N"]})

    def test_hostile_values_fail_closed(self):
        huge = 10 ** 400
        paces = {"full": {"closed": huge}}
        self.assertEqual(rp.forecast([card("N", "not_started")], paces, huge, [])["verdict"], "arrives")
        self.assertEqual(rp.forecast([card("N", "not_started")], PACES, float("inf"), [])["verdict"], "does not arrive")
        self.assertEqual(rp.forecast([card("N", "not_started")], PACES, None, [])["verdict"], "does not arrive")
        self.assertEqual(rp.forecast("x", PACES, 5, [])["verdict"], "arrives")
        self.assertEqual(rp.forecast([3, {"state": 9}], PACES, 28, [])["verdict"], "at risk")


if __name__ == "__main__":
    unittest.main()
