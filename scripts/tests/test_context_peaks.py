"""Tests for the peak context of the main session per story and of each agent role in `masflow.py stats`."""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import contextpeaks  # noqa: E402
import stats  # noqa: E402
from tests.test_stats_story import PRE_STORY_JSON, PRE_STORY_TEXT, CliBase, assistant, build_ac1_fixture, event  # noqa: E402


def usage(context: int, **extra) -> dict:
    """Usage whose context (input + cache creation + cache read) is `context`; output tokens must never count."""
    return {"input_tokens": context - context // 2, "cache_read_input_tokens": context // 2, "output_tokens": 99999, **extra}


def archive(ts: str, story: str) -> dict:
    return event(ts, story, "masflow", mode="archive_story")


def timed(seconds: int, call):
    def timeout(signum, frame):
        raise TimeoutError("stats did not finish in time")

    previous = signal.signal(signal.SIGALRM, timeout)
    signal.alarm(seconds)
    try:
        return call()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


class PeaksBase(CliBase):
    def write_main(self, name: str, lines: list) -> Path:
        path = self.transcripts / f"{name}.jsonl"
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        return path

    def peaks(self, *args: str) -> dict:
        return self.report(*args)["context_peaks"]

    def story(self, report: dict, name: str) -> dict:
        return next(row for row in report["main"]["per_story"] if row["story"] == name)

    def role(self, report: dict, name: str) -> dict:
        return next(row for row in report["agents"] if row["agent"] == name)


class LayoutProbeTest(PeaksBase):
    def test_probe_main_layout_sibling_of_subagents(self):
        self.write_main("session", [assistant("2026-01-01T10:00:00Z", "main-1", usage(500))])
        self.write_transcript("agent-1", [assistant("2026-01-01T10:00:00Z", "sub-1", usage(70))], {"agentType": "executor"})
        self.assertTrue((self.transcripts / "session.jsonl").is_file())
        self.assertTrue((self.transcripts / "session" / "subagents").is_dir())
        main = contextpeaks.read_main_sessions(self.transcripts)
        agents = stats.read_transcripts(self.transcripts)
        self.assertEqual([[row[1] for row in t.usage] for t in main.files], [["main-1"]])
        self.assertEqual([[row[1] for row in t.usage] for t in agents.files], [["sub-1"]])
        self.assertEqual((main.skipped_files, agents.skipped_files), (0, 0))


class PeaksTest(PeaksBase):
    def test_main_peak_per_story_with_sessions(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner"), archive("2026-01-01T12:00:00Z", "A"),
                           event("2026-01-01T11:00:00Z", "B", "planner")])
        self.write_main("one", [assistant("2026-01-01T09:00:00Z", "u1", usage(50)), assistant("2026-01-01T10:30:00Z", "a1", usage(1000)),
                                assistant("2026-01-01T11:30:00Z", "b1", usage(5000))])
        self.write_main("two", [assistant("2026-01-01T11:40:00Z", "b2", usage(3000)), assistant("2026-01-01T13:00:00Z", "b3", usage(700))])
        report = self.peaks()
        self.assertEqual(self.story(report, "A"), {"story": "A", "peak": 1000, "sessions": 1, "open": False})
        self.assertEqual(self.story(report, "B"), {"story": "B", "peak": 5000, "sessions": 2, "open": True})
        self.assertEqual(report["main"]["unattributed"], {"peak": 50, "sessions": 1})
        self.assertEqual((report["main"]["skipped_files"], report["main"]["skipped_records"], report["main"]["partial"]), (0, 0, False))

    def test_peak_per_role_with_measured_runs(self):
        self.write_transcript("e1", [assistant("2026-01-01T10:00:00Z", "r1", usage(100)), assistant("2026-01-01T10:01:00Z", "r2", usage(300))],
                              {"agentType": "executor"})
        self.write_transcript("e2", [assistant("2026-01-01T10:00:00Z", "r3", usage(900))], {"agentType": "executor"})
        self.write_transcript("e3", [{"timestamp": "2026-01-01T10:00:00Z", "type": "user", "message": {"content": "x"}}],
                              {"agentType": "executor"})
        self.write_transcript("g1", [assistant("2026-01-01T10:00:00Z", "r4", usage(40))], {"agentType": "guard"})
        self.write_transcript("n1", [assistant("2026-01-01T10:00:00Z", "r5", usage(8))])
        report = self.peaks()
        self.assertEqual(self.role(report, "executor"), {"agent": "executor", "runs": 3, "measured": 2, "peak": 900})
        self.assertEqual(self.role(report, "guard"), {"agent": "guard", "runs": 1, "measured": 1, "peak": 40})
        self.assertEqual(self.role(report, "?"), {"agent": "?", "runs": 1, "measured": 1, "peak": 8})

    def test_runs_without_days_include_files_without_timestamp(self):
        self.write_transcript("t1", [{"type": "user", "message": {"content": "x"}}], {"agentType": "guard"})
        self.write_transcript("t2", [assistant("2026-01-01T10:00:00Z", "q1", usage(5))], {"agentType": "guard"})
        self.assertEqual(self.role(self.peaks(), "guard")["runs"], 2)
        self.assertEqual(self.role(self.peaks("--days", "36500"), "guard")["runs"], 1)

    def test_days_applies_to_main_and_agents(self):
        now = datetime.now(timezone.utc)
        old = now.replace(year=now.year - 1).isoformat()
        self.write_events([event(now.isoformat(), "A", "planner")])
        self.write_main("old", [assistant(old, "o1", usage(9000))])
        self.write_main("new", [assistant(now.isoformat(), "n1", usage(40))])
        self.write_transcript("a-old", [assistant(old, "o2", usage(800))], {"agentType": "guard"})
        report = self.peaks("--days", "7")
        self.assertEqual((self.story(report, "A")["peak"], self.story(report, "A")["sessions"]), (40, 1))
        self.assertEqual(report["main"]["unattributed"], {"peak": None, "sessions": 0})
        self.assertEqual(report["agents"], [])

    def test_text_and_json_agree(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner"), archive("2026-01-01T12:00:00Z", "A")])
        self.write_main("one", [assistant("2026-01-01T10:30:00Z", "a1", usage(1234)), assistant("2026-01-01T15:00:00Z", "u1", usage(77))])
        self.write_transcript("e1", [assistant("2026-01-01T10:00:00Z", "r1", usage(321))], {"agentType": "executor"})
        self.write_transcript("n1", [assistant("2026-01-01T10:00:00Z", "r2", usage(11))])
        report = self.peaks()
        output = self.text()
        self.assertIn("Peak context of the main session per story", output)
        self.assertIn("includes every main session active in the story window", output)
        self.assertIn("Peak context per agent role", output)
        lines = [line.split() for line in output.splitlines()]
        self.assertIn(["A", "1234", "1", "closed"], lines)
        self.assertIn(["(unattributed)", "77", "1", "-"], lines)
        self.assertIn(["executor", "1", "1", "321"], lines)
        self.assertIn(["(unattributed)", "1", "1", "11"], lines)
        self.assertEqual((self.story(report, "A")["peak"], report["main"]["unattributed"]["peak"]), (1234, 77))
        self.assertEqual(self.role(report, "executor")["peak"], 321)
        self.assertEqual(self.role(report, "?")["peak"], 11)
        self.assertEqual(output[output.index("Peak context of the main session"):],
                         contextpeaks.render(report) + "\n")

    def test_unmeasured_is_null_never_zero(self):
        code, output = self.run_cli("stats", "--json", "--transcripts", str(self.root / "none"))
        self.assertEqual((code, json.loads(output)["context_peaks"]), (0, None))
        self.assertIn("Peak context: no Claude Code transcripts", self.run_cli("stats", "--transcripts", str(self.root / "none"))[1])
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])
        empty = self.peaks()
        self.assertEqual((self.story(empty, "A")["peak"], self.story(empty, "A")["sessions"], empty["main"]["unattributed"],
                          empty["agents"]), (None, 0, {"peak": None, "sessions": 0}, []))
        self.assertIn("unavailable", self.text())
        bad = [assistant("2026-01-01T11:00:00Z", "z", {"input_tokens": 0}), assistant("2026-01-01T11:00:01Z", "n", {"input_tokens": -5}),
               assistant("2026-01-01T11:00:02Z", "b", {"input_tokens": True}), assistant("2026-01-01T11:00:03Z", "h", {"input_tokens": 10**9}),
               assistant("2026-01-01T11:00:04Z", "o", {"output_tokens": 900}),
               assistant("2026-01-01T11:00:05Z", "g", {"input_tokens": 60_000_000, "cache_read_input_tokens": 60_000_000})]
        path = self.write_main("bad", bad)
        with path.open("a", encoding="utf-8") as handle:
            handle.write("{not json\n")
        self.write_transcript("bad", bad, {"agentType": "executor"})
        report = self.peaks()
        self.assertEqual((self.story(report, "A")["peak"], self.story(report, "A")["sessions"]), (None, 0))
        self.assertEqual(report["main"]["unattributed"], {"peak": None, "sessions": 0})
        self.assertEqual(self.role(report, "executor"), {"agent": "executor", "runs": 1, "measured": 0, "peak": None})
        self.assertTrue(report["main"]["partial"])
        self.assertNotIn(": 0,", json.dumps(report["main"]["per_story"]).replace('"sessions": 0', ""))

    def test_unattributed_is_reported(self):
        self.write_main("one", [assistant("2026-01-01T09:00:00Z", "m1", usage(10)), assistant("2026-01-01T09:05:00Z", "m2", usage(30))])
        report = self.peaks()
        self.assertEqual((report["main"]["per_story"], report["main"]["unattributed"]), ([], {"peak": 30, "sessions": 1}))
        self.assertIn(["(unattributed)", "30", "1", "-"], [line.split() for line in self.text().splitlines()])

    def test_message_id_counts_once_across_files(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])
        self.write_main("one", [assistant("2026-01-01T10:30:00Z", "dup", usage(100)), assistant("2026-01-01T10:40:00Z", "own", usage(50))])
        self.write_main("two", [assistant("2026-01-01T10:20:00Z", "dup", usage(700))])
        row = self.story(self.peaks(), "A")
        self.assertEqual((row["peak"], row["sessions"]), (700, 2))
        self.write_main("two", [assistant("2026-01-01T10:35:00Z", "dup", usage(700))])
        row = self.story(self.peaks(), "A")
        self.assertEqual((row["peak"], row["sessions"]), (100, 1))

    def test_sidechain_records_do_not_raise_the_main_peak(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])
        self.write_main("one", [assistant("2026-01-01T10:30:00Z", "m1", usage(100)),
                                assistant("2026-01-01T10:31:00Z", "side", usage(9000), isSidechain=True)])
        self.write_main("side-only", [assistant("2026-01-01T10:32:00Z", "side2", usage(8000), isSidechain=True)])
        row = self.story(self.peaks(), "A")
        self.assertEqual((row["peak"], row["sessions"]), (100, 1))
        path = str(self.transcripts / "one.jsonl")
        self.assertEqual(max(r[2] + r[4] + r[5] for r in stats._read_transcript(path, "x").usage), 9000)
        self.assertEqual(max(r[2] + r[4] + r[5] for r in stats._read_transcript(path, "x", skip_sidechain=True).usage), 100)
        self.assertEqual(stats._read_transcript(str(self.transcripts / "side-only.jsonl"), "x", skip_sidechain=True).first, None)

    def test_window_of_picks_the_window_that_started_last(self):
        t = lambda hour: datetime(2026, 1, 1, hour, tzinfo=timezone.utc)  # noqa: E731
        ordered = [{"story": "B", "start": t(10), "end": t(12)}, {"story": "A", "start": t(8), "end": None}]
        self.assertEqual(stats.window_of(ordered, t(11))["story"], "B")
        self.assertEqual(stats.window_of(ordered, t(13))["story"], "A")
        self.assertIsNone(stats.window_of(ordered, t(7)))
        self.assertIsNone(stats.window_of([], t(7)))


class NamesAndSafetyTest(PeaksBase):
    def test_role_and_story_names_are_bounded(self):
        good = "r" * 64
        self.write_transcript("a1", [assistant("2026-01-01T10:00:00Z", "q1", usage(10))], {"agentType": "bad\nname"})
        self.write_transcript("a2", [assistant("2026-01-01T10:00:00Z", "q2", usage(30))], {"agentType": "r" * 65})
        self.write_transcript("a3", [assistant("2026-01-01T10:00:00Z", "q3", usage(20))], {"agentType": good})
        self.write_transcript("a4", [assistant("2026-01-01T10:00:00Z", "q4", usage(5))], {"agentType": "has space"})
        self.write_transcript("a5", [assistant("2026-01-01T10:00:00Z", "q5", usage(5))], {"agentType": "ok\n"})
        self.write_transcript("a6", [assistant("2026-01-01T10:00:00Z", "q6", usage(5))], {"agentType": "ok.role:1-x_y"})
        long_story, hostile = "S" * 100, "H\x1b[31m\nFAKE"
        self.write_events([event("2026-01-01T10:00:00Z", long_story, "planner"), event("2026-01-02T10:00:00Z", hostile, "planner")])
        report = self.peaks()
        self.assertEqual({row["agent"]: (row["runs"], row["peak"]) for row in report["agents"]},
                         {"?": (4, 30), good: (1, 20), "ok.role:1-x_y": (1, 5)})
        self.assertEqual([row["story"] for row in report["main"]["per_story"]], ["S" * 64, "H?[31m?FAKE"])
        output = self.text()
        self.assertTrue(output.isascii())
        self.assertTrue(all(not line.lstrip().startswith("FAKE") for line in output.splitlines()))
        self.assertNotIn("S" * 65, output[output.index("Peak context of the main session"):])
        self.assertEqual(contextpeaks._role(None), "?")
        self.assertEqual(contextpeaks._role(["x"]), "?")

    def test_unsafe_main_files_are_skipped(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])
        self.write_main("good", [assistant("2026-01-01T10:30:00Z", "ok", usage(10))])
        outside = self.root / "outside"
        outside.mkdir()
        secret = outside / "secret.jsonl"
        secret.write_text(json.dumps(assistant("2026-01-01T10:31:00Z", "secret", usage(777000))) + "\n", encoding="utf-8")
        linked = outside / "linked.jsonl"
        linked.write_bytes(secret.read_bytes())
        (self.transcripts / "link.jsonl").symlink_to(linked)
        os.link(secret, self.transcripts / "hard.jsonl")
        os.mkfifo(self.transcripts / "pipe.jsonl")
        (self.transcripts / "dir.jsonl").mkdir()
        report = timed(10, self.peaks)
        self.assertEqual(report["main"]["skipped_files"], 4)
        self.assertTrue(report["main"]["partial"])
        row = self.story(report, "A")
        self.assertEqual((row["peak"], row["sessions"]), (10, 1))
        self.assertIn("Lower bound: 4 files and 0 records could not be read.", self.text())

    def test_stats_writes_nothing(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])
        self.write_main("one", [assistant("2026-01-01T10:30:00Z", "m1", usage(10))])
        self.write_transcript("e1", [assistant("2026-01-01T10:30:00Z", "m2", usage(10))], {"agentType": "executor"})
        before = self.snapshot()
        self.assertEqual(self.run_cli("stats", "--json", "--transcripts", str(self.transcripts))[0], 0)
        self.assertEqual(self.run_cli("stats", "--transcripts", str(self.transcripts))[0], 0)
        self.assertEqual(self.snapshot(), before)

    def test_no_transcript_text_is_printed(self):
        sentinel = "SENTINEL-leak"
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])
        path = self.write_main("main-SENTINEL-file", [
            {"timestamp": "2026-01-01T10:10:00Z", "type": "user", "message": {"content": sentinel}},
            assistant("2026-01-01T10:20:00Z", f"{sentinel}-id", usage(10), model=f"{sentinel}-model"),
            assistant(f"{sentinel}-ts", "bad-ts", usage(10))])
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{{{sentinel} malformed\n")
        self.write_transcript("agent-SENTINEL-file", [assistant("2026-01-01T10:30:00Z", "x1", usage(20))],
                              {"agentType": f"{sentinel} role!"})
        report_text = self.text()
        report_json = self.run_cli("stats", "--json", "--transcripts", str(self.transcripts))[1]
        new_text = report_text[report_text.index("Peak context of the main session"):]
        new_json = json.dumps(json.loads(report_json)["context_peaks"])
        for output in (new_text, new_json):
            self.assertNotIn("SENTINEL", output)
        self.assertIn("(unattributed)", report_text)

    def test_hostile_main_file_is_bounded(self):
        self.write_events([event("2026-01-01T10:00:00Z", "A", "planner")])
        valid = json.dumps(assistant("2026-01-01T10:30:00Z", "ok", usage(10))).encode() + b"\n"
        with (self.transcripts / "hostile.jsonl").open("wb") as handle:
            handle.write(b"x" * (stats.MAX_LINE + 1024) + b"\n")
            handle.write(b"{}\n" * 300_000)
            handle.write(b"[" * 1_000_000 + b"\n")
            handle.write(b"".join(json.dumps(assistant("2026-01-01T10:31:00Z", f"id{i}", usage(5))).encode() + b"\n" for i in range(50_000)))
            handle.write(valid)
        started = time.monotonic()
        report = timed(20, self.peaks)
        self.assertLess(time.monotonic() - started, 20)
        row = self.story(report, "A")
        self.assertEqual((row["peak"], row["sessions"]), (10, 1))
        self.assertEqual(report["main"]["skipped_records"], 2)
        self.assertTrue(report["main"]["partial"])


class UnchangedTest(PeaksBase):
    def test_existing_stats_are_unchanged(self):
        build_ac1_fixture(self.root, self.transcripts)
        without = self.report()
        for key, value in PRE_STORY_JSON.items():
            self.assertEqual(without[key], value, key)
        self.write_main("session", [assistant("2026-01-01T10:30:00Z", "mm", usage(4242))])
        with_main = self.report()
        self.assertEqual({k: v for k, v in with_main.items() if k != "context_peaks"}, {k: v for k, v in without.items() if k != "context_peaks"})
        self.assertEqual(with_main["context_peaks"]["main"]["per_story"][0], {"story": "HU-1", "peak": 4242, "sessions": 1, "open": True})
        output = self.text()
        self.assertTrue(output.startswith(PRE_STORY_TEXT), output)
        self.assertTrue(output.isascii())
        self.assertIn("Human waits", output)
        self.assertLess(output.index("Tokens per story"), output.index("Peak context of the main session"))


if __name__ == "__main__":
    unittest.main()
