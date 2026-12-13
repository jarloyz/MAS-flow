"""Planning lane, slice 1: prepared store, `log --plan`, `planning` config (AC1, AC2, AC18, RC1, RC4, RC6, RC7, RC15)."""
import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import planlane  # noqa: E402
import state  # noqa: E402

PLAN = "STORY-1"


def make_workspace(tmp: str) -> masflow.Workspace:
    config = json.loads((masflow.TEMPLATES_DIR / masflow.CONFIG_NAME).read_text(encoding="utf-8"))
    ws = masflow.Workspace(Path(tmp), config)
    ws.state_dir.mkdir(parents=True)
    handoff = (masflow.TEMPLATES_DIR / "handoff.md").read_text(encoding="utf-8")
    ws.state("handoff.md").write_text(state.update_front_matter(handoff, {"story": "LIVE-1", "status": "in_progress"}),
                                      encoding="utf-8")
    return ws


def log_args(**overrides) -> argparse.Namespace:
    values = {"agent": "architect", "status": "success", "message": "did it", "mode": None, "slice": None,
              "slice_status": None, "branch": None, "retries": None, "set": [], "plan": None}
    values.update(overrides)
    return argparse.Namespace(**values)


def run_log(ws, **overrides) -> None:
    with contextlib.redirect_stdout(io.StringIO()):
        masflow.cmd_log(ws, log_args(**overrides))


def events(ws) -> list[dict]:
    path = ws.state("events.jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class PlanCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = make_workspace(self._tmp.name)

    def prepared(self, name: str = "handoff.md") -> Path:
        return planlane.prepared_dir(self.ws.state_dir, PLAN) / name

    def spec(self, name: str, text: str) -> None:
        path = planlane.prepared_slices(self.ws.state_dir, PLAN) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def edit_prepared(self, old: str, new: str) -> None:
        text = self.prepared().read_text(encoding="utf-8")
        self.assertIn(old, text)
        self.prepared().write_text(text.replace(old, new, 1), encoding="utf-8")


class LogPlanTest(PlanCase):
    def test_log_plan_writes_prepared_handoff_and_leaves_live_untouched(self):
        before = self.ws.state("handoff.md").read_bytes()
        run_log(self.ws, plan=PLAN, message="planned it")
        self.assertEqual(self.ws.state("handoff.md").read_bytes(), before)
        meta, _ = state.split_front_matter(self.prepared().read_text(encoding="utf-8"))
        self.assertEqual((meta["status"], meta["story"]), ("planned", PLAN))
        self.assertIn("planned it", self.prepared().read_text(encoding="utf-8"))
        self.assertEqual(events(self.ws)[-1]["plan"], PLAN)
        self.assertEqual(events(self.ws)[-1]["story"], PLAN)

    def test_log_plan_event_goes_through_state_writer(self):
        path = self.ws.state("events.jsonl")
        before = path.read_bytes() if path.exists() else b""
        with mock.patch.object(state, "append_ascii_event", wraps=state.append_ascii_event) as writer:
            run_log(self.ws, plan=PLAN, message="café")
        writer.assert_called_once()
        event = writer.call_args.args[1]
        added = path.read_bytes()[len(before):]
        self.assertEqual(added, (json.dumps(event, ensure_ascii=True) + "\n").encode("ascii"))
        self.assertTrue(all(byte < 0x80 for byte in added))

    def test_log_plan_takes_the_state_lock(self):
        entered = []
        real = state.locked

        @contextlib.contextmanager
        def watch(state_dir):
            self.assertFalse(planlane.prepared_root(state_dir).exists())
            entered.append(1)
            with real(state_dir):
                yield

        with mock.patch.object(state, "locked", watch):
            run_log(self.ws, plan=PLAN)
        self.assertEqual(len(entered), 1)
        self.assertTrue(self.prepared().is_file())

    def test_log_without_plan_behaves_as_before(self):
        run_log(self.ws, message="live result", mode="plan_review")
        self.assertIn("live result", self.ws.state("handoff.md").read_text(encoding="utf-8"))
        self.assertFalse(planlane.prepared_root(self.ws.state_dir).exists())
        event = events(self.ws)[-1]
        self.assertNotIn("plan", event)
        self.assertNotIn("digests", event)
        self.assertEqual(event["story"], "LIVE-1")

    def test_log_plan_rejects_invalid_id(self):
        before = self.ws.state("handoff.md").read_bytes()
        for bad in ("../x", "a/b", ".", "..", "", "-x", "X\n"):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    masflow.cmd_log(self.ws, log_args(plan=bad))
        self.assertFalse(planlane.prepared_root(self.ws.state_dir).exists())
        self.assertFalse(self.ws.state("events.jsonl").exists())
        self.assertEqual(self.ws.state("handoff.md").read_bytes(), before)

    def test_log_plan_refuses_symlinked_prepared_dir(self):
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        (outside / "handoff.md").write_text("target\n", encoding="utf-8")
        root = planlane.prepared_root(self.ws.state_dir)
        cases = {
            "prepared": lambda: root.symlink_to(outside),
            "id": lambda: (root.mkdir(), (root / PLAN).symlink_to(outside)),
            "handoff": lambda: ((root / PLAN).mkdir(parents=True), (root / PLAN / "handoff.md").symlink_to(outside / "handoff.md")),
        }
        for name, build in cases.items():
            with self.subTest(case=name):
                build()
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        masflow.cmd_log(self.ws, log_args(plan=PLAN))
                self.assertEqual((outside / "handoff.md").read_text(encoding="utf-8"), "target\n")
                if root.is_symlink():
                    root.unlink()
                else:
                    import shutil
                    shutil.rmtree(root)

    def test_verdict_event_carries_plan_digests(self):
        run_log(self.ws, plan=PLAN)
        self.spec("slice-1.md", "spec one\n")
        for mode in ("plan_review", "threat_model"):
            run_log(self.ws, plan=PLAN, mode=mode, agent="guard")
            digests = events(self.ws)[-1]["digests"]
            self.assertEqual(set(digests), {"handoff#1", "handoff#3", "slices/slice-1.md", "base.json", "handoff#meta"})
            self.assertEqual(digests["base.json"], "absent")
        run_log(self.ws, plan=PLAN, mode="code_audit")
        self.assertNotIn("digests", events(self.ws)[-1])

        def current() -> dict:
            return planlane.plan_digests(self.ws.state_dir, PLAN)

        base = current()
        run_log(self.ws, plan=PLAN, set=["next_agent=guard"], message="volatile")
        self.assertEqual(current(), base)
        self.edit_prepared("_Written by `planner` (Phase 1.5)._", "changed story")
        self.assertNotEqual(current()["handoff#1"], base["handoff#1"])
        self.edit_prepared("changed story", "_Written by `planner` (Phase 1.5)._")
        self.edit_prepared("_Persisted by the orchestrator from `researcher` results (Phase 2): path, lines, one-line why._", "pointer")
        self.assertEqual(current(), base)  # §2 is not bound
        self.spec("slice-1.md", "spec changed\n")
        self.assertNotEqual(current()["slices/slice-1.md"], base["slices/slice-1.md"])
        self.spec("slice-1.md", "spec one\n")
        self.edit_prepared("_Written by `architect` (Phase 3)", "plan changed (Phase 3)")
        self.assertNotEqual(current()["handoff#3"], base["handoff#3"])
        for key, value in (("track", "full"), ("capability", "CAP-X-01")):
            with self.subTest(key=key):
                before = current()["handoff#meta"]
                run_log(self.ws, plan=PLAN, set=[f"{key}={value}"])
                self.assertNotEqual(current()["handoff#meta"], before)
        before = current()["handoff#meta"]
        self.edit_prepared("track: full\n", "track: full\ncloses: X\n")
        self.assertNotEqual(current()["handoff#meta"], before)

    def test_log_plan_refuses_set_status(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                masflow.cmd_log(self.ws, log_args(plan=PLAN, set=["status=in_progress"]))
        self.assertFalse(planlane.prepared_root(self.ws.state_dir).exists())

    def test_log_plan_updates_the_prepared_slice_table(self):
        run_log(self.ws, plan=PLAN)
        self.edit_prepared("## 3. Technical Plan\n", "## 3. Technical Plan\n\n| # | Status | Branch | Retries |\n|---|---|---|---|\n| 1 | pending | - | 0 |\n")
        before = self.ws.state("handoff.md").read_bytes()
        run_log(self.ws, plan=PLAN, slice="1", slice_status="in_progress", branch="b1")
        row = [l for l in self.prepared().read_text(encoding="utf-8").splitlines() if l.startswith("| 1 ")][0]
        self.assertIn("in_progress", row)
        self.assertIn("b1", row)
        self.assertEqual(self.ws.state("handoff.md").read_bytes(), before)


class AppendEventTest(unittest.TestCase):
    def test_append_event_writes_one_ascii_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            planlane.append_event(Path(tmp), {"message": "café"})
            lines = (Path(tmp) / "events.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertTrue(lines[0].isascii())
            self.assertEqual(json.loads(lines[0])["message"], "café")


class CheckTest(PlanCase):
    def problems(self) -> list[str]:
        return planlane.problems(self.ws.state_dir, self.ws.config, masflow.HANDOFF_KEYS, self.ws.root)

    def test_check_validates_planning_keys(self):
        self.assertEqual(planlane.config_problems({}), [])
        self.assertEqual(planlane.settings({}), {"ahead": 3, "max_age_days": 5})
        self.assertEqual(planlane.config_problems({"planning": {"ahead": 3, "max_age_days": 5}}), [])
        for bad in ({"ahead": 0}, {"ahead": "3"}, {"ahead": True}, {"max_age_days": -1}, {"bogus": 1}, [], "x"):
            with self.subTest(bad=bad):
                self.assertEqual(len(planlane.config_problems({"planning": bad})), 1)
        self.assertEqual(planlane.config_problems(self.ws.config), [])

    def test_check_reports_duplicate_front_matter_key(self):
        run_log(self.ws, plan=PLAN)
        self.edit_prepared("status: planned\n", "status: planned\nstatus: planned\n")
        self.assertTrue(any("'status' is duplicated" in p for p in self.problems()))

    def test_check_reports_duplicate_numbered_heading(self):
        run_log(self.ws, plan=PLAN)
        self.prepared().write_text(self.prepared().read_text(encoding="utf-8") + "\n## 3. Again\n", encoding="utf-8")
        self.assertTrue(any("'## 3.' is duplicated" in p for p in self.problems()))

    def test_check_reports_unknown_key_and_bad_track(self):
        run_log(self.ws, plan=PLAN)
        self.assertEqual(self.problems(), [])
        self.edit_prepared("track: null\n", "track: turbo\nextra: 1\ncloses: X\n")
        found = self.problems()
        self.assertTrue(any("'extra' is not allowed" in p for p in found))
        self.assertTrue(any("track must be" in p for p in found))
        self.assertFalse(any("closes" in p for p in found))
        self.edit_prepared("track: turbo\nextra: 1\n", "track: full\n")
        self.assertEqual(self.problems(), [])

    def test_check_reports_a_broken_prepared_handoff(self):
        run_log(self.ws, plan=PLAN)
        self.edit_prepared(f"story: {PLAN}", "story: OTHER")
        self.assertTrue(any(p.startswith(f"prepared/{PLAN}: story is 'OTHER'") for p in self.problems()))
        self.edit_prepared("story: OTHER", f"story: {PLAN}")
        self.edit_prepared("_Written by `planner` (Phase 1.5)._", "x" * 7000)
        self.assertTrue(any("handoff §1 User Story" in p for p in self.problems()))
        self.edit_prepared("x" * 7000, "ok")
        outside = Path(self._tmp.name) / "real.md"
        outside.write_text("spec\n", encoding="utf-8")
        (planlane.prepared_slices(self.ws.state_dir, PLAN)).mkdir()
        (planlane.prepared_slices(self.ws.state_dir, PLAN) / "slice-1.md").symlink_to(outside)
        self.assertTrue(any("unsafe path" in p for p in self.problems()))

    def test_valid_id_rule(self):
        for good in ("A", "HU-1", "a.b_c+d", "9x"):
            self.assertTrue(planlane.valid_id(good), good)
        for bad in ("", "-x", ".", "..", "a/b", "X\n", "a b"):
            self.assertFalse(planlane.valid_id(bad), repr(bad))


if __name__ == "__main__":
    unittest.main()
