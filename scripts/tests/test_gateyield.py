"""Tests for gate yield: classification, escapes parser, safe lessons reader and the `stats` command wiring."""
from __future__ import annotations

import json
import os
import signal
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gateyield  # noqa: E402
import lessonsrotate  # noqa: E402
import state  # noqa: E402
from tests.test_pipeline import CliCase  # noqa: E402

NOW = datetime.now(timezone.utc)


def ev(agent: str, mode: str | None, status: str, message: str | None = None, ts: datetime | None = None, **extra) -> dict:
    event = {"ts": (ts or NOW).isoformat(), "story": "HU-1", "agent": agent, "status": status, **extra}
    if mode is not None:
        event["mode"] = mode
    if message is not None:
        event["message"] = message
    return event


class ClassifyTest(unittest.TestCase):
    def test_sev_med_and_high_warnings_are_returns(self):
        for text in ("sev: med x", "sev: high x", "SEV:MED x", "sev: low x; sev: med y", "sev: info a; sev: high b"):
            self.assertEqual(gateyield.classify(ev("guard", "code_audit", "warnings", text)), "return", text)

    def test_low_info_only_is_neither_and_no_sev_is_unclassified(self):
        self.assertEqual(gateyield.classify(ev("guard", "code_audit", "warnings", "sev: low a; sev: info b")), "neither")
        self.assertEqual(gateyield.classify(ev("guard", "code_audit", "warnings", "all fine")), "unclassified")
        self.assertEqual(gateyield.classify(ev("guard", "code_audit", "warnings", 42)), "unclassified")
        self.assertEqual(gateyield.classify(ev("guard", "code_audit", "warnings")), "unclassified")

    def test_rejected_is_never_a_return_and_other_statuses_are_neither(self):
        self.assertEqual(gateyield.classify(ev("guard", "code_audit", "rejected", "sev: med x")), "rejected")
        self.assertEqual(gateyield.classify(ev("guard", "code_audit", "success", "sev: med x")), "neither")

    def test_invalid_events_are_none(self):
        self.assertIsNone(gateyield.classify([1]))
        self.assertIsNone(gateyield.classify({"agent": 1, "status": "success"}))
        self.assertIsNone(gateyield.classify({"agent": "guard", "status": ["x"]}))
        self.assertIsNone(gateyield.classify({"agent": "guard", "mode": 5, "status": "success"}))
        self.assertIsNone(gateyield.classify(ev("planner", None, "success")))


class GateYieldTest(unittest.TestCase):
    def test_exact_rows_for_every_gate(self):
        events = [
            ev("guard", "plan_review", "success"), ev("guard", "plan_review", "rejected"),
            ev("guard", "code_audit", "warnings", "sev: med a"), ev("guard", "code_audit", "warnings", "sev: low a"),
            ev("guard", "code_audit", "warnings", "nothing"), ev("guard", "code_audit", "success"),
            ev("guard", "story_audit", "rejected"),
            ev("security", "threat_model", "success"),
            ev("security", "story_audit", "warnings", "sev: high a"), ev("security", "story_audit", "rejected"),
            ev("security", "story_audit", "success"),
            ev("tester", "story", "success"), ev("tester", "story", "warnings", "sev: med"), ev("tester", "story", "rejected"),
            ev("masflow", "commit_slice", "success"), ev("orchestrator", None, "success"),
        ]
        rows = {r["gate"]: r for r in gateyield.gate_yield(events)}
        self.assertEqual(list(r["gate"] for r in gateyield.gate_yield(events)), sorted(rows))
        self.assertEqual(set(rows), {"guard plan_review", "guard code_audit", "guard story_audit", "security threat_model",
                                     "security story_audit", "tester story"})
        self.assertEqual(rows["guard plan_review"], {"gate": "guard plan_review", "runs": 2, "rejected": 1, "returns": 0,
                                                     "unclassified": 0, "changed": 1, "changed_pct": 50, "escapes": 0})
        self.assertEqual(rows["guard code_audit"], {"gate": "guard code_audit", "runs": 4, "rejected": 0, "returns": 1,
                                                    "unclassified": 1, "changed": 1, "changed_pct": 25, "escapes": 0})
        self.assertEqual((rows["guard story_audit"]["changed"], rows["guard story_audit"]["changed_pct"]), (1, 100))
        self.assertEqual((rows["security threat_model"]["runs"], rows["security threat_model"]["changed_pct"]), (1, 0))
        self.assertEqual((rows["security story_audit"]["runs"], rows["security story_audit"]["changed"],
                          rows["security story_audit"]["changed_pct"]), (3, 2, 67))
        self.assertEqual((rows["tester story"]["runs"], rows["tester story"]["changed"], rows["tester story"]["changed_pct"]),
                         (3, 2, 67))

    def test_tester_without_mode_is_row_tester_like_gate_stats(self):
        import stats
        events = [ev("tester", None, "rejected"), ev("tester", None, "success")]
        self.assertEqual([r["gate"] for r in gateyield.gate_yield(events)], ["tester"])
        self.assertEqual([g["gate"] for g in stats.gate_stats(events)], ["tester"])
        self.assertEqual(gateyield.gate_yield(events)[0]["changed_pct"], 50)

    def test_masflow_only_checks_and_verify_and_non_dict_skipped(self):
        events = [ev("masflow", "checks", "rejected"), ev("masflow", "verify", "success"), ev("masflow", "log", "rejected"),
                  [1], "x", None]
        self.assertEqual([r["gate"] for r in gateyield.gate_yield(events)], ["masflow checks", "masflow verify"])

    def test_escapes_are_attached_by_gate(self):
        rows = gateyield.gate_yield([ev("guard", "code_audit", "success")], {"guard code_audit": 3, "other": 1})
        self.assertEqual(rows[0]["escapes"], 3)

    def test_evidence_table_keeps_four_columns(self):
        rows = gateyield.gate_yield([ev("tester", "story", "rejected")])
        self.assertEqual(gateyield.evidence_table(rows), [{"gate": "tester story", "runs": 1, "changed": 1, "changed_pct": 100}])


class EscapesTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_lessons_and_archive_attributed_duplicate_and_unattributed(self):
        entry = "- 2026-01-01 bug A — story X — missed by: guard code_audit; why"
        (self.dir / "lessons.md").write_text(
            "# L\n\n## Escapes\n_format_\n\n" + entry + "\n\n- bug B (x) — missed by: tester story; because\n"
            "- bug C no attribution\n- bug D missed by: executor self-check (tier 1) — z\n\n## Retired\n- missed by: guard x\n",
            encoding="utf-8")
        (self.dir / lessonsrotate.ARCHIVE_NAME).write_text(
            "# Archive\n\n## Escapes (rotated 2026-02-01)\n\n" + entry.replace("bug A", "bug  A").replace("; why", ";   why")
            + "\n\n- bug E — missed by: Guard Code_Audit · follow-up\n\n## Log (rotated 2026-02-01)\n\n- missed by: guard y\n",
            encoding="utf-8")
        result = gateyield.read_escapes(self.dir)
        self.assertEqual(result["sources"], ["lessons.md", "lessons_archive.md"])
        self.assertEqual(result["by_gate"], {"guard code_audit": 2, "tester story": 1, "executor self-check (tier 1": 1})
        self.assertEqual(result["unattributed"], 1)

    def test_attribute_maps_longest_row_prefix(self):
        mapped, others = gateyield.attribute({"by_gate": {"guard code_audit x": 2, "guard": 1, "zzz": 4}},
                                             ["guard", "guard code_audit"])
        self.assertEqual(mapped, {"guard code_audit": 2, "guard": 1})
        self.assertEqual(others, {"zzz": 4})

    def test_no_archive_and_no_section_still_succeed(self):
        (self.dir / "lessons.md").write_text("# L\n\n## Retired\n- x\n", encoding="utf-8")
        self.assertEqual(gateyield.read_escapes(self.dir), {"sources": ["lessons.md"], "by_gate": {}, "unattributed": 0})
        self.assertEqual(gateyield.read_escapes(self.dir / "nothing"), {"sources": [], "by_gate": {}, "unattributed": 0})

    def test_label_is_ascii_and_capped(self):
        (self.dir / "lessons.md").write_text(
            "## Escapes\n- a missed by: " + "G" * 10000 + "\n- b missed by: gu\x1b[31mard é x\n", encoding="utf-8")
        labels = list(gateyield.read_escapes(self.dir)["by_gate"])
        self.assertEqual(len(labels[0]), 80)
        self.assertEqual(labels[1], "gu?[31mard ? x")
        self.assertTrue(all(label.isascii() and len(label) <= 80 for label in labels))


class StatsCliTest(CliCase):
    def write_events(self, events: list, raw: str | None = None) -> None:
        text = raw if raw is not None else "".join(json.dumps(e) + "\n" for e in events)
        (self.root / ".masflow" / "events.jsonl").write_text(text, encoding="utf-8")

    def stats(self, *args: str) -> tuple[int, str]:
        return self.run_cli("stats", "--transcripts", str(self.root / "none"), *args)

    def snapshot(self) -> dict:
        state_dir = self.root / ".masflow"
        files = {}
        for path in sorted(state_dir.rglob("*")):
            info = path.lstat()
            files[str(path)] = (info.st_mtime_ns, info.st_size, path.read_bytes() if path.is_file() else None)
        return files

    def test_json_has_evidence_table_and_text_prints_both_tables(self):
        self.write_events([ev("guard", "code_audit", "rejected"), ev("guard", "code_audit", "success")])
        (self.root / ".masflow" / "lessons.md").write_text("## Escapes\n- x — missed by: guard code_audit — y\n", encoding="utf-8")
        code, output = self.stats("--json")
        self.assertEqual(code, 0, output)
        report = json.loads(output)
        self.assertEqual(report["evidence_table"], [{"gate": "guard code_audit", "runs": 2, "changed": 1, "changed_pct": 50}])
        self.assertEqual(report["gate_yield"][0]["escapes"], 1)
        self.assertEqual(report["escapes"]["sources"], ["lessons.md"])
        self.assertIn("gates", report)
        code, output = self.stats()
        self.assertEqual(code, 0, output)
        self.assertIn("Gate yield", output)
        self.assertIn("Evidence table", output)
        self.assertIn("Escapes read from: lessons.md", output)
        self.assertTrue(output.isascii())

    def test_stats_writes_nothing_and_days_filters_gate_yield(self):
        old = NOW - timedelta(days=30)
        self.write_events([ev("guard", "code_audit", "rejected", ts=old), ev("guard", "code_audit", "success")])
        (self.root / ".masflow" / "lessons.md").write_text("## Escapes\n- x — missed by: guard code_audit\n", encoding="utf-8")
        before = self.snapshot()
        code, output = self.stats("--json")
        self.assertEqual((code, json.loads(output)["gate_yield"][0]["runs"]), (0, 2))
        self.assertEqual(self.snapshot(), before)
        code, output = self.stats("--json", "--days", "7")
        report = json.loads(output)
        self.assertEqual((code, report["gate_yield"][0]["runs"], report["gate_yield"][0]["rejected"]), (0, 1, 0))
        self.assertEqual(report["gate_yield"][0]["escapes"], 1)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.stats()[0], 0)
        self.assertEqual(self.snapshot(), before)

    def test_control_and_non_ascii_never_reach_stdout_raw(self):
        weird = "\x1b[31mred‮é"
        self.write_events([ev("guard", weird, "rejected", story=weird), ev("tester", None, "success", story=weird)])
        (self.root / ".masflow" / "lessons.md").write_text("## Escapes\n- x — missed by: " + weird + "\n", encoding="utf-8")
        for args in ((), ("--json",)):
            code, output = self.stats(*args)
            self.assertEqual(code, 0, output)
            self.assertTrue(output.isascii(), output)
            self.assertNotIn("\x1b", output)
            self.assertNotIn("‮", output)
        self.assertIn("?[31mred", self.stats()[1])

    def test_malformed_events_do_not_crash(self):
        lines = ['[1]', '"x"', "42", "not json",
                 json.dumps({"agent": "guard", "mode": "code_audit", "status": "warnings", "message": 42}),
                 json.dumps({"story": [1], "agent": "guard", "mode": "code_audit", "status": "rejected"}),
                 json.dumps({"agent": "guard", "mode": "code_audit", "status": ["x"], "ts": 5}),
                 json.dumps({"agent": "guard", "mode": ["m"], "status": "success"})]
        self.write_events([], raw="\n".join(lines) + "\n")
        for args in ((), ("--json",), ("--json", "--days", "5"), ("--days", "5")):
            code, output = self.stats(*args)
            self.assertEqual(code, 0, output)
        report = json.loads(self.stats("--json")[1])
        self.assertEqual(report["gate_yield"], [{"gate": "guard code_audit", "runs": 1, "rejected": 0, "returns": 0,
                                                 "unclassified": 1, "changed": 0, "changed_pct": 0, "escapes": 0}])

    def test_workspace_without_events_or_lessons_runs(self):
        for name in ("events.jsonl", "lessons.md", "lessons_archive.md"):
            (self.root / ".masflow" / name).unlink(missing_ok=True)
        code, output = self.stats("--json")
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads(output)["gate_yield"], [])
        self.assertEqual(json.loads(output)["escapes"]["sources"], [])
        self.assertIn("no gate events", self.stats()[1])


class StatsRefusalTest(CliCase):
    def setUp(self):
        super().setUp()
        self.state = self.root / ".masflow"
        self.target = self.root / "target.md"
        self.target.write_text("## Escapes\n", encoding="utf-8")

    def make(self, name: str, kind: str) -> None:
        path = self.state / name
        path.unlink(missing_ok=True)
        if kind == "symlink":
            path.symlink_to(self.target)
        elif kind == "fifo":
            os.mkfifo(path)
        elif kind == "directory":
            path.mkdir()
        elif kind == "hardlink":
            path.write_text("## Escapes\n", encoding="utf-8")
            os.link(path, self.root / "other-link")
        elif kind == "huge":
            path.write_bytes(b"a" * (lessonsrotate.MAX_BYTES + 1))
        elif kind == "badutf8":
            path.write_bytes(b"## Escapes\n- \xff\xfe\n")

    def refused(self, name: str, kind: str) -> None:
        self.make(name, kind)

        def timeout(signum, frame):
            raise TimeoutError(f"stats hung on {name} as {kind}")

        previous = signal.signal(signal.SIGALRM, timeout)
        signal.alarm(10)
        try:
            for args in (("--json",), ()):
                code, output = self.run_cli("stats", "--transcripts", str(self.root / "none"), *args)
                self.assertNotEqual(code, 0, f"{name} {kind}: {output}")
                self.assertIn(name, output)
                self.assertTrue(output.isascii(), output)
                self.assertNotIn("Traceback", output)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

    def test_lessons_files_refused(self):
        for name in ("lessons.md", "lessons_archive.md"):
            for kind in ("symlink", "fifo", "directory"):
                with self.subTest(name=name, kind=kind):
                    self.refused(name, kind)
                    path = self.state / name
                    path.rmdir() if path.is_dir() and not path.is_symlink() else path.unlink()

    def test_lessons_hardlink_huge_and_invalid_utf8_refused(self):
        for kind in ("hardlink", "huge", "badutf8"):
            with self.subTest(kind=kind):
                self.refused("lessons.md", kind)
                (self.state / "lessons.md").unlink()
                (self.root / "other-link").unlink(missing_ok=True)

    def test_events_log_refused(self):
        for kind in ("symlink", "fifo", "directory", "badutf8"):
            with self.subTest(kind=kind):
                self.refused("events.jsonl", kind)
                path = self.state / "events.jsonl"
                path.rmdir() if path.is_dir() and not path.is_symlink() else path.unlink()


class ReaderTest(unittest.TestCase):
    def test_unsafe_error_names_the_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lessons.md").write_bytes(b"\xff")
            with self.assertRaises(state.UnsafeFileError) as caught:
                gateyield.read_escapes(Path(tmp))
            self.assertIn("lessons.md", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
