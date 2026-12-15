"""Tests for stats per story: uncut human waits, human contacts, tokens per story and the hardened transcript reader."""
from __future__ import annotations

import json
import os
import signal
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import stats  # noqa: E402
from tests.test_pipeline import CliCase  # noqa: E402

KINDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def event(ts: str, story, agent: str, status: str = "success", **extra) -> dict:
    return {"ts": ts, "story": story, "agent": agent, "status": status, **extra}


def assistant(ts: str, message_id, usage, **extra) -> dict:
    return {"timestamp": ts, "type": "assistant", "message": {"id": message_id, "usage": usage}, **extra}


def build_ac1_fixture(root: Path, transcripts: Path) -> None:
    """Events and transcripts whose pre-story report is pinned by `test_pre_story_keys_are_unchanged`."""
    events = [
        event("2026-01-01T10:00:00+00:00", "HU-1", "planner", track="full"),
        event("2026-01-01T11:00:00+00:00", "HU-1", "guard", "rejected", mode="code_audit", slice="1"),
        event("2026-01-01T11:30:00+00:00", "HU-1", "guard", "success", mode="code_audit", slice="1"),
        event("2026-01-01T12:00:00+00:00", "HU-1", "orchestrator", slice="1", slice_status="closed"),
        event("2026-01-01T12:30:00+00:00", "HU-1", "masflow", mode="checks"),
        event("2026-01-02T09:00:00+00:00", "HU-2", "planner", "needs_human", track="standard"),
        event("2026-01-02T09:30:00+00:00", "HU-2", "human"),
        event("2026-01-02T10:00:00+00:00", "HU-2", "tester", "warnings", mode="story", message="sev: med x"),
    ]
    (root / ".masflow" / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    directory = transcripts / "session" / "subagents"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "agent-1.meta.json").write_text(json.dumps({"agentType": "architect"}), encoding="utf-8")
    first = [
        {"timestamp": "2026-01-01T10:00:00Z", "type": "user", "message": {"content": "go"}},
        assistant("2026-01-01T10:02:00Z", "m1", {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 50}),
        assistant("2026-01-01T10:02:00Z", "m1", {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 50}),
        {"timestamp": "2026-01-01T12:00:00Z", "type": "user", "message": {"content": "tool result"}},
        assistant("2026-01-01T12:01:00Z", "m2", {"input_tokens": 2000, "output_tokens": 10}),
    ]
    (directory / "agent-1.jsonl").write_text("\n".join(json.dumps(line) for line in first), encoding="utf-8")
    second = [
        {"timestamp": "2026-01-02T09:00:00Z", "type": "user", "message": {"content": "go"}},
        assistant("2026-01-02T09:01:00Z", "m3", {"input_tokens": 10, "cache_creation_input_tokens": 5, "output_tokens": 7}),
    ]
    (directory / "agent-2.jsonl").write_text("\n".join(json.dumps(line) for line in second), encoding="utf-8")


PRE_STORY_JSON = {
    "budgets": [], "escapes": {"by_gate": {}, "sources": ["lessons.md"], "unattributed": 0},
    "evidence_table": [{"changed": 1, "changed_pct": 50, "gate": "guard code_audit", "runs": 2},
                       {"changed": 0, "changed_pct": 0, "gate": "masflow checks", "runs": 1},
                       {"changed": 1, "changed_pct": 100, "gate": "tester story", "runs": 1}],
    "gate_yield": [{"changed": 1, "changed_pct": 50, "escapes": 0, "gate": "guard code_audit", "rejected": 1, "returns": 0,
                    "runs": 2, "unclassified": 0},
                   {"changed": 0, "changed_pct": 0, "escapes": 0, "gate": "masflow checks", "rejected": 0, "returns": 0,
                    "runs": 1, "unclassified": 0},
                   {"changed": 1, "changed_pct": 100, "escapes": 0, "gate": "tester story", "rejected": 0, "returns": 1,
                    "runs": 1, "unclassified": 0}],
    "gates": [{"gate": "guard code_audit", "needs_human": 0, "reject_rate": 0.5, "rejected": 1, "runs": 2, "warnings": 0},
              {"gate": "masflow checks", "needs_human": 0, "reject_rate": 0.0, "rejected": 0, "runs": 1, "warnings": 0},
              {"gate": "tester story", "needs_human": 0, "reject_rate": 0.0, "rejected": 0, "runs": 1, "warnings": 1}],
    "log": {"agents": {}, "statuses": {}},
    "stories": [{"events": 3, "first": "2026-01-02T09:00:00+00:00", "last": "2026-01-02T10:00:00+00:00", "lead_hours": 1.0,
                 "needs_human": 1, "rejected": 0, "slices_closed": 0, "story": "HU-2", "track": "standard"},
                {"events": 5, "first": "2026-01-01T10:00:00+00:00", "last": "2026-01-01T12:30:00+00:00", "lead_hours": 2.5,
                 "needs_human": 0, "rejected": 1, "slices_closed": 1, "story": "HU-1", "track": "full"}],
}
PRE_STORY_TRANSCRIPTS = {
    "active_hours": 0.1, "idle_hours": 2.0,
    "agents": [{"active_min": 3.0, "agent": "architect", "avg_min": 3.0, "avg_output_tokens": 60, "avg_peak_context": 2000,
                "runs": 1, "share": 0.75},
               {"active_min": 1.0, "agent": "?", "avg_min": 1.0, "avg_output_tokens": 7, "avg_peak_context": 15,
                "runs": 1, "share": 0.25}],
}
PRE_STORY_TEXT = (
    "Stories (from events.jsonl)\n  story  track     lead h  events  slices closed  rejected  needs_human\n"
    "  HU-2   standard  1.0     3       0              0         1\n  HU-1   full      2.5     5       1              1         0\n\n"
    "Gates ? runs vs rejections (a gate that never rejects can run less often)\n"
    "  gate              runs  rejected  warnings  needs_human  reject rate\n"
    "  guard code_audit  2     1         0         0            50%\n  masflow checks    1     0         0         0            0%\n"
    "  tester story      1     0         1         0            0%\n\n"
    "Agent time (Claude Code transcripts, 0.1 active hours; 2.0 h of pauses > 5 min excluded)\n"
    "  agent      runs  % time  avg min  avg peak ctx  avg out tok\n  architect  1     75%     3.0      2000          60\n"
    "  ?          1     25%     1.0      15            7\n\n"
    "Gate yield (rejected + returned with sev med/high = changed the outcome)\n"
    "  gate              runs  rejected  returns  unclassified  changed %  escapes\n"
    "  guard code_audit  2     1         0        0             50%        0\n  masflow checks    1     0         0        0             0%         0\n"
    "  tester story      1     0         1        0             100%       0\n\n"
    "Evidence table\n  gate              runs  changed  changed %\n  guard code_audit  2     1        50%\n"
    "  masflow checks    1     0        0%\n  tester story      1     1        100%\n\n"
    "Escapes read from: lessons.md; unattributed: 0; not matching a gate row: 0\n"
)


class CliBase(CliCase):
    def setUp(self):
        super().setUp()
        self.state = self.root / ".masflow"
        self.transcripts = self.root / "transcripts"
        self.subagents = self.transcripts / "session" / "subagents"
        self.subagents.mkdir(parents=True)

    def write_events(self, events: list) -> None:
        (self.state / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

    def write_transcript(self, name: str, lines: list, meta: dict | None = None) -> Path:
        path = self.subagents / f"{name}.jsonl"
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        if meta is not None:
            (self.subagents / f"{name}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return path

    def report(self, *args: str) -> dict:
        code, output = self.run_cli("stats", "--json", "--transcripts", str(self.transcripts), *args)
        self.assertEqual(code, 0, output)
        return json.loads(output)

    def text(self, *args: str) -> str:
        code, output = self.run_cli("stats", "--transcripts", str(self.transcripts), *args)
        self.assertEqual(code, 0, output)
        return output

    def snapshot(self, *roots: Path) -> dict:
        files = {}
        for root in roots or (self.state, self.transcripts):
            for path in sorted(root.rglob("*")):
                info = path.lstat()
                files[str(path)] = (info.st_mtime_ns, info.st_size, path.read_bytes() if path.is_file() and not path.is_symlink() else None)
        return files


class PureFunctionsTest(unittest.TestCase):
    def test_waits_are_uncut_and_p50_p75_use_nearest_rank(self):
        events = [event("2026-01-01T10:00:00+00:00", "A", "x", "needs_human"), event("2026-01-01T10:02:00+00:00", "A", "human"),
                  event("2026-01-01T10:00:00+00:00", "B", "x", "needs_human"), event("2026-01-01T13:00:00+00:00", "B", "human")]
        self.assertEqual(stats.human_waits(events), {"count": 2, "p50_min": 2.0, "p75_min": 180.0, "open_waits": 0})

    def test_no_waits_is_null_and_unanswered_is_open(self):
        self.assertEqual(stats.human_waits([]), {"count": 0, "p50_min": None, "p75_min": None, "open_waits": 0})
        events = [event("2026-01-01T10:00:00+00:00", "A", "x", "needs_human")]
        self.assertEqual(stats.human_waits(events), {"count": 0, "p50_min": None, "p75_min": None, "open_waits": 1})

    def test_several_needs_human_before_one_human_is_one_wait_from_the_first(self):
        events = [event("2026-01-01T10:00:00+00:00", "A", "x", "needs_human"), event("2026-01-01T10:20:00+00:00", "A", "y", "needs_human"),
                  event("2026-01-01T11:00:00+00:00", "A", "human")]
        self.assertEqual(stats.human_waits(events), {"count": 1, "p50_min": 60.0, "p75_min": 60.0, "open_waits": 0})

    def test_waits_compare_aware_times_not_strings(self):
        events = [event("2026-01-01T10:00:00-05:00", "A", "x", "needs_human"), event("2026-01-01T15:30:00Z", "A", "human")]
        self.assertEqual(stats.human_waits(events)["p50_min"], 30.0)
        shuffled = [event("2026-01-01T15:30:00Z", "A", "human"), event("2026-01-01T10:00:00-05:00", "A", "x", "needs_human")]
        self.assertEqual(stats.human_waits(shuffled)["p50_min"], 30.0)

    def test_bad_timestamps_and_stories_are_left_out_of_waits(self):
        events = [event("nope", "A", "x", "needs_human"), event(5, "A", "human"), event("2026-01-01T10:00:00Z", None, "x", "needs_human"),
                  event("2026-01-01T11:00:00Z", None, "human"), event("2026-01-01T10:00:00Z", [1], "x", "needs_human"), "x", None]
        self.assertEqual(stats.human_waits(events), {"count": 0, "p50_min": None, "p75_min": None, "open_waits": 0})

    def test_contacts_per_story_zero_allowed_and_unattributed(self):
        events = [event("2026-01-01T10:00:00Z", "A", "human"), event("2026-01-01T10:01:00Z", "A", "human"),
                  event("2026-01-01T10:02:00Z", "B", "human"), event("2026-01-01T10:03:00Z", "C", "planner"),
                  event("2026-01-01T10:04:00Z", None, "human"), event("2026-01-01T10:05:00Z", [1], "human"),
                  event("2026-01-01T10:06:00Z", "", "human"), "x"]
        self.assertEqual(stats.human_contacts(events), {"per_story": {"A": 2, "B": 1, "C": 0}, "unattributed": 3})

    def test_plan_keyed_events_are_ignored_everywhere(self):
        events = [event("2026-01-01T10:00:00Z", "P", "x", "needs_human", plan="P"), event("2026-01-01T11:00:00Z", "P", "human", plan="P"),
                  event("2026-01-01T12:00:00Z", None, "human", plan="P")]
        self.assertEqual(stats.human_waits(events)["open_waits"], 0)
        self.assertEqual(stats.human_contacts(events), {"per_story": {}, "unattributed": 0})
        self.assertEqual(stats.story_windows(events), [])

    def test_windows_close_on_archive_or_stay_open(self):
        events = [event("2026-01-01T10:00:00Z", "A", "planner"), event("2026-01-01T12:00:00Z", "A", "masflow", mode="archive_story"),
                  event("2026-01-01T11:00:00Z", "B", "planner"), event("2026-01-01T13:00:00Z", "B", "guard"),
                  event("2026-01-01T14:00:00Z", "C", "masflow", mode="archive_story")]
        windows = {w["story"]: w for w in stats.story_windows(events)}
        self.assertEqual((windows["A"]["open"], windows["A"]["end"].hour), (False, 12))
        self.assertEqual((windows["B"]["open"], windows["B"]["end"]), (True, None))
        self.assertEqual(windows["C"]["start"], windows["C"]["end"])

    def test_refused_archive_does_not_close_the_window(self):
        events = [event("2026-01-01T10:00:00Z", "A", "planner"), event("2026-01-01T11:00:00Z", "A", "masflow", "needs_human", mode="archive_story"),
                  event("2026-01-01T12:00:00Z", "A", "guard"), event("2026-01-01T13:00:00Z", "A", "masflow", "error", mode="archive_story"),
                  event("2026-01-01T14:00:00Z", "A", "masflow", "success", mode="archive_story")]
        self.assertEqual(stats.story_windows(events)[0]["end"].hour, 14)
        self.assertTrue(stats.story_windows(events[:4])[0]["open"])

    def test_tokens_overlap_goes_to_the_window_that_started_last(self):
        t = lambda hour: datetime(2026, 1, 1, hour, tzinfo=timezone.utc)  # noqa: E731
        windows = [{"story": "A", "start": t(8), "end": None, "open": True}, {"story": "B", "start": t(10), "end": t(12), "open": False}]
        result = stats.tokens_per_story(windows, [(t(11), "m1", 1, 2, 3, 4, "assistant"), (t(9), "m2", 10, 0, 0, 0, "assistant"),
                                                  (t(7), "m3", 0, 5, 0, 0, "assistant"), (t(11), "m1", 99, 99, 99, 99, "assistant")])
        self.assertEqual(result["per_story"]["B"], {"input_tokens": 1, "output_tokens": 2, "cache_creation_input_tokens": 3,
                                                    "cache_read_input_tokens": 4, "open": False})
        self.assertEqual(result["per_story"]["A"]["input_tokens"], 10)
        self.assertTrue(result["per_story"]["A"]["open"])
        self.assertEqual(result["unattributed"]["output_tokens"], 5)


class PreStoryKeysTest(CliBase):
    def test_pre_story_keys_are_unchanged(self):
        build_ac1_fixture(self.root, self.transcripts)
        report = self.report()
        for key, value in PRE_STORY_JSON.items():
            self.assertEqual(report[key], value, key)
        transcripts = report["transcripts"]
        self.assertEqual({k: v for k, v in transcripts.items() if k in PRE_STORY_TRANSCRIPTS}, PRE_STORY_TRANSCRIPTS)
        self.assertEqual((transcripts["skipped_files"], transcripts["skipped_records"]), (0, 0))
        output = self.text()
        self.assertTrue(output.startswith(PRE_STORY_TEXT), output)
        self.assertIn("Human waits", output[len(PRE_STORY_TEXT):])
        self.assertTrue(output.isascii())

    def test_no_transcripts_dir_gives_null_tokens(self):
        build_ac1_fixture(self.root, self.transcripts)
        code, output = self.run_cli("stats", "--json", "--transcripts", str(self.root / "none"))
        report = json.loads(output)
        self.assertEqual((code, report["transcripts"], report["tokens_per_story"]), (0, None, None))
        self.assertEqual(report["human_waits"]["count"], 1)
        code, output = self.run_cli("stats", "--transcripts", str(self.root / "none"))
        self.assertIn("Tokens per story: no Claude Code transcripts", output)


class HumanCliTest(CliBase):
    def test_waits_in_json_and_text(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "x", "needs_human"), event("2026-01-01T10:02:00Z", "A", "human"),
                           event("2026-01-02T10:00:00Z", "B", "x", "needs_human"), event("2026-01-02T13:00:00Z", "B", "human"),
                           event("2026-01-03T10:00:00Z", "C", "x", "needs_human")])
        report = self.report()
        self.assertEqual(report["human_waits"], {"count": 2, "p50_min": 2.0, "p75_min": 180.0, "open_waits": 1})
        self.assertIn("2 answered, p50 2.0 min, p75 180.0 min, 1 still open", self.text())

    def test_no_waits_prints_label_and_nulls(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])
        report = self.report()
        self.assertEqual(report["human_waits"], {"count": 0, "p50_min": None, "p75_min": None, "open_waits": 0})
        self.assertIn("no human waits", self.text())

    def test_contacts_include_story_that_is_not_a_string(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "human"), event("2026-01-01T10:01:00Z", "A", "human"),
                           event("2026-01-01T10:02:00Z", "B", "human"), event("2026-01-01T10:03:00Z", "C", "planner"),
                           event("2026-01-01T10:04:00Z", None, "human"), event("2026-01-01T10:05:00Z", [1], "human")])
        report = self.report()
        self.assertEqual(report["human_contacts"], {"per_story": {"A": 2, "B": 1, "C": 0}, "unattributed": 2})
        self.assertEqual(len(report["stories"]), 3)

    def test_days_applies_to_waits_and_contacts(self):
        now = datetime.now(timezone.utc)
        old = now.replace(year=now.year - 1).isoformat()
        self.write_events([event(old, "OLD", "x", "needs_human"), event(old, "OLD", "human"),
                           event(now.isoformat(), "NEW", "human")])
        self.assertEqual(self.report()["human_contacts"]["per_story"], {"OLD": 1, "NEW": 1})
        recent = self.report("--days", "7")
        self.assertEqual(recent["human_contacts"]["per_story"], {"NEW": 1})
        self.assertEqual(recent["human_waits"]["count"], 0)

    def test_track_with_newline_renders_on_one_line(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner", track="std\nFAKE row")])
        output = self.text()
        self.assertIn("std?FAKE row", output)
        self.assertTrue(all(not line.lstrip().startswith("FAKE") for line in output.splitlines()), output)

    def test_story_with_newline_renders_on_one_line(self):
        story = "S1\nFAKE line"
        self.write_events([event("2026-01-01T10:00:00Z", story, "human")])
        self.write_transcript("a", [assistant("2026-01-01T10:01:00Z", "m1", {"output_tokens": 3})], {"agentType": "x"})
        output = self.text()
        self.assertTrue(all(not line.lstrip().startswith("FAKE") for line in output.splitlines()), output)
        self.assertIn("S1?FAKE line", output)
        self.assertTrue(self.run_cli("stats", "--json", "--transcripts", str(self.transcripts))[1].isascii())


class TokensCliTest(CliBase):
    def test_tokens_attributed_by_window_and_equal_direct_call(self):
        events = [event("2026-01-01T10:00:00Z", "A", "planner"), event("2026-01-01T12:00:00Z", "A", "masflow", mode="archive_story"),
                  event("2026-01-01T13:00:00Z", "B", "planner"), event("2026-01-01T13:30:00Z", "B", "guard"),
                  event("2026-01-02T08:00:00Z", "C", "planner")]
        self.write_events(events)
        usage = lambda n: {"input_tokens": n, "output_tokens": n * 2, "cache_creation_input_tokens": n * 3, "cache_read_input_tokens": n * 4}  # noqa: E731
        self.write_transcript("a", [
            assistant("2026-01-01T11:00:00Z", "m1", usage(1)), assistant("2026-01-01T11:00:00Z", "m1", usage(1)),
            assistant("2026-01-01T13:10:00Z", "m2", usage(2)), assistant("2026-01-01T12:30:00Z", "m3", usage(100)),
            assistant("2026-01-03T09:00:00Z", "m4", usage(5)), assistant("2026-01-01T09:00:00Z", "m5", usage(7)),
        ], {"agentType": "executor"})
        report = self.report()
        tokens = report["tokens_per_story"]
        self.assertEqual(tokens["per_story"]["A"], {"input_tokens": 1, "output_tokens": 2, "cache_creation_input_tokens": 3,
                                                    "cache_read_input_tokens": 4, "open": False})
        self.assertEqual(tokens["per_story"]["B"]["input_tokens"], 2)
        self.assertTrue(tokens["per_story"]["B"]["open"])
        self.assertEqual(tokens["per_story"]["C"]["input_tokens"], 5)
        self.assertEqual(tokens["unattributed"]["input_tokens"], 107)
        loaded = stats.read_transcripts(self.transcripts)
        direct = stats.tokens_per_story(stats.story_windows(events), stats.token_records(loaded, None))
        self.assertEqual(direct, tokens)
        self.assertIn("Tokens per story", self.text())

    def test_days_drops_old_transcripts_from_tokens(self):
        now = datetime.now(timezone.utc)
        old = now.replace(year=now.year - 1).isoformat()
        self.write_events([event(now.isoformat(), "A", "planner")])
        self.write_transcript("old", [assistant(old, "m1", {"input_tokens": 9})])
        self.write_transcript("new", [assistant(now.isoformat(), "m2", {"input_tokens": 4})])
        tokens = self.report("--days", "7")["tokens_per_story"]
        self.assertEqual((tokens["per_story"]["A"]["input_tokens"], tokens["unattributed"]["input_tokens"]), (4, 0))


class ReaderRefusalTest(CliBase):
    def setUp(self):
        super().setUp()
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])
        self.valid = [assistant("2026-01-01T11:00:00Z", "ok", {"input_tokens": 3, "output_tokens": 4})]
        self.write_transcript("good", self.valid, {"agentType": "executor"})
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "agent-x.jsonl").write_text(json.dumps(assistant("2026-01-01T11:00:00Z", "secret", {"input_tokens": 1000})) + "\n")

    def check(self, expected_files: int, expected_input: int = 3) -> dict:
        def timeout(signum, frame):
            raise TimeoutError("stats hung on a transcript path")

        previous = signal.signal(signal.SIGALRM, timeout)
        signal.alarm(10)
        try:
            report = self.report()
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
        self.assertEqual(report["transcripts"]["skipped_files"], expected_files)
        self.assertEqual(report["tokens_per_story"]["per_story"]["A"]["input_tokens"], expected_input)
        return report

    def test_symlinked_transcript_is_refused(self):
        (self.subagents / "link.jsonl").symlink_to(self.outside / "agent-x.jsonl")
        self.check(1)

    def test_fifo_transcript_is_refused_without_hanging(self):
        os.mkfifo(self.subagents / "pipe.jsonl")
        self.check(1)

    def test_directory_named_like_a_transcript_is_refused(self):
        (self.subagents / "x.jsonl").mkdir()
        self.check(1)

    def test_hard_linked_transcript_is_refused(self):
        os.link(self.outside / "agent-x.jsonl", self.subagents / "hard.jsonl")
        self.check(1)

    def test_symlinked_subagents_dir_is_not_followed(self):
        other = self.transcripts / "session2"
        other.mkdir()
        (other / "subagents").symlink_to(self.outside)
        shutil_target = self.outside / "agent-y.jsonl"
        shutil_target.write_text(json.dumps(assistant("2026-01-01T11:00:00Z", "sneaky", {"input_tokens": 500})) + "\n")
        report = self.check(0)
        self.assertEqual(report["tokens_per_story"]["unattributed"]["input_tokens"], 0)

    @unittest.skipIf(os.geteuid() == 0, "root reads chmod 000 files")
    def test_unreadable_transcript_is_skipped_not_a_traceback(self):
        path = self.write_transcript("locked", [assistant("2026-01-01T11:30:00Z", "locked", {"input_tokens": 50})])
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        self.check(1)

    def test_meta_symlink_and_oversize_give_question_mark_and_count(self):
        target = self.outside / "meta.json"
        target.write_text(json.dumps({"agentType": "DISTINCTIVE-LEAK"}))
        self.write_transcript("m1", [assistant("2026-01-01T11:01:00Z", "k1", {"input_tokens": 10})])
        (self.subagents / "m1.meta.json").symlink_to(target)
        self.write_transcript("m2", [assistant("2026-01-01T11:02:00Z", "k2", {"input_tokens": 20})])
        (self.subagents / "m2.meta.json").write_text(json.dumps({"agentType": "BIG", "pad": "x" * stats.MAX_META}))
        report = self.check(2, 33)
        agents = {row["agent"]: row for row in report["transcripts"]["agents"]}
        self.assertEqual(set(agents), {"executor", "?"})
        self.assertEqual(agents["?"]["runs"], 2)
        self.assertNotIn("DISTINCTIVE-LEAK", json.dumps(report))
        self.assertNotIn("BIG", json.dumps(report))

    def test_meta_missing_or_wrong_type_is_question_mark_and_not_skipped(self):
        self.write_transcript("nometa", [assistant("2026-01-01T11:01:00Z", "k1", {"input_tokens": 10})])
        self.write_transcript("typed", [assistant("2026-01-01T11:02:00Z", "k2", {"input_tokens": 20})], {"agentType": ["x"]})
        report = self.check(0, 33)
        self.assertEqual({row["agent"] for row in report["transcripts"]["agents"]}, {"executor", "?"})


class ReaderRecordsTest(CliBase):
    def setUp(self):
        super().setUp()
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])

    def read(self, raw: bytes) -> dict:
        (self.subagents / "t.jsonl").write_bytes(raw)
        return self.report()

    def line(self, record) -> bytes:
        return json.dumps(record).encode() + b"\n"

    def good(self, name: str = "g1", n: int = 3) -> bytes:
        return self.line(assistant("2026-01-01T11:00:00Z", name, {"input_tokens": n}))

    def test_bad_records_are_counted_and_valid_ones_summed(self):
        raw = (b"not json\n" + self.line({"type": "assistant", "message": {"id": "a", "usage": {"input_tokens": 1}}})
               + self.line({"timestamp": "2026-01-01T11:00:00Z", "type": "assistant", "message": {"id": "b"}})
               + self.line([1, 2]) + self.line(assistant("2026-01-01T11:00:00Z", "c", "string"))
               + self.line(assistant("2026-01-01T11:00:00Z", "d", {"output_tokens": "9"}))
               + self.line(assistant("2026-01-01T11:00:00Z", "e", {"output_tokens": True}))
               + self.line(assistant("2026-01-01T11:00:00Z", "f", {"output_tokens": -1}))
               + self.line(assistant("2026-01-01T11:00:00Z", 7, {"output_tokens": 1}))
               + self.line({"timestamp": "2026-01-01T11:00:00Z", "type": "assistant", "message": "x"})
               + self.line({"timestamp": 5, "type": "assistant"}) + self.good())
        report = self.read(raw)
        self.assertEqual(report["transcripts"]["skipped_records"], 11)
        self.assertEqual(report["transcripts"]["skipped_files"], 0)
        self.assertEqual(report["tokens_per_story"]["per_story"]["A"]["input_tokens"], 3)
        self.assertEqual(report["tokens_per_story"]["per_story"]["A"]["output_tokens"], 0)

    def test_hostile_json_shapes_do_not_crash(self):
        raw = (b'{"timestamp": "2026-01-01T11:00:00Z", "n": ' + b"9" * 5000 + b"}\n" + b"[" * 100000 + b"\n"
               + b'{"a":' * 50000 + b"\n" + self.good())
        report = self.read(raw)
        self.assertEqual(report["transcripts"]["skipped_records"], 3)
        self.assertEqual(report["tokens_per_story"]["per_story"]["A"]["input_tokens"], 3)

    def test_oversize_line_without_newline_is_discarded_fast_then_reading_continues(self):
        started = time.monotonic()
        raw = self.good("g0", 1) + b"x" * (stats.MAX_LINE + 1) + b"\n" + self.good("g1", 2) + b"y" * (2 * stats.MAX_LINE + 5)
        report = self.read(raw)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(report["transcripts"]["skipped_records"], 2)
        self.assertEqual(report["tokens_per_story"]["per_story"]["A"]["input_tokens"], 3)

    def test_oversize_final_line_then_nothing(self):
        report = self.read(self.good() + b"z" * (stats.MAX_LINE + 10))
        self.assertEqual(report["transcripts"]["skipped_records"], 1)
        self.assertEqual(report["tokens_per_story"]["per_story"]["A"]["input_tokens"], 3)

    def test_invalid_utf8_is_replaced_not_fatal(self):
        report = self.read(b"\xff\xfe\n" + self.good())
        self.assertEqual((report["transcripts"]["skipped_records"], report["tokens_per_story"]["per_story"]["A"]["input_tokens"]), (1, 3))

    def test_same_id_twice_uses_the_last_record_in_both_reports(self):
        raw = (self.line(assistant("2026-01-01T11:00:00Z", "s", {"input_tokens": 1, "output_tokens": 5}))
               + self.line(assistant("2026-01-01T11:00:01Z", "s", {"input_tokens": 1, "output_tokens": 9})))
        report = self.read(raw)
        self.assertEqual(report["tokens_per_story"]["per_story"]["A"]["output_tokens"], 9)
        self.assertEqual(report["transcripts"]["agents"][0]["avg_output_tokens"], 9)

    def test_assistant_without_str_id_keeps_old_output_and_peak_and_other_types_are_not_skipped(self):
        raw = (self.line({"timestamp": "2026-01-01T11:00:00Z", "type": "assistant", "message": {"usage": {"input_tokens": 70, "output_tokens": 6}}})
               + self.line(assistant("2026-01-01T11:00:01Z", 7, {"input_tokens": 20, "output_tokens": 4}))
               + self.line({"type": "summary", "summary": "x"}) + self.line({"type": "file-history-snapshot"}))
        report = self.read(raw)
        agent = report["transcripts"]["agents"][0]
        self.assertEqual((agent["avg_peak_context"], agent["avg_output_tokens"]), (70, 10))
        self.assertEqual(report["transcripts"]["skipped_records"], 2)
        self.assertEqual(report["tokens_per_story"]["per_story"]["A"]["output_tokens"], 0)

    def test_duplicate_message_id_counts_once(self):
        report = self.read(self.good("same", 4) + self.good("same", 4))
        self.assertEqual(report["tokens_per_story"]["per_story"]["A"]["input_tokens"], 4)
        self.assertEqual(report["transcripts"]["skipped_records"], 0)


class ReadOnlyTest(CliBase):
    def test_stats_writes_nothing_under_state_or_transcripts(self):
        build_ac1_fixture(self.root, self.transcripts)
        os.mkfifo(self.subagents / "pipe.jsonl")
        before = self.snapshot()
        self.report()
        self.text()
        self.report("--days", "5")
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
