"""`plan-check` (`plancheck.classify`, `masflow.cmd_plan_check`) on temporary repositories
(MASFLOW-PLAN-PROMOTE slice 2; AC8-AC12, AC20-AC22, RC2, RC8, RC17, RC18, RC20, RC21).

The real command runs; only the failing-fetch and no-git-call tests patch `planbase`.
"""
import argparse
import contextlib
import fcntl
import io
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import planbase  # noqa: E402
import plancheck  # noqa: E402
import planlane  # noqa: E402
import planseal  # noqa: E402
import state  # noqa: E402
from tests import test_plansealed as sealed_tests  # noqa: E402
from tests import test_planseal as sealing  # noqa: E402

PLAN = sealing.PLAN
HOSTILE = sealed_tests.HOSTILE
THREE = [("1", ["src/a.py"], []), ("2", ["docs/read.md"], []), ("3", ["src/new.py"], [])]
FOUR = THREE + [("4", ["src/b.py"], [])]
TWO = THREE[:2]


class PlanCheckCase(sealed_tests.SealedPlanCase):
    def check(self, plan: str = PLAN, record: bool = False, by: str | None = None) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
            masflow.cmd_plan_check(self.ws, argparse.Namespace(id=plan, record_review=record, by=by))
        self.stdout = out.getvalue()
        return raised.exception.code, json.loads(self.stdout)

    def event_lines(self) -> list[str]:
        path = self.state / "events.jsonl"
        return path.read_text(encoding="utf-8").splitlines()

    def last_event(self) -> dict:
        return json.loads(self.event_lines()[-1])

    def sealed_plan(self, slices=None) -> None:
        if slices is not None:
            self.make_plan(slices)
        self.seal()

    def change(self, name: str, data: bytes = b"moved\n") -> str:
        sha = self.push(name, data)
        return sha

    def remove(self, name: str) -> None:
        sealing.sh(self.pusher, "git", "rm", "-q", name)
        sealing.sh(self.pusher, "git", "commit", "-q", "-m", f"remove {name}")
        sealing.sh(self.pusher, "git", "push", "-q", "origin", "main")

    def state_files(self) -> dict[str, bytes]:
        return {str(path): path.read_bytes() for path in self.state.rglob("*")
                if path.is_file() and path.name not in ("events.jsonl", ".lock")}

    def assertOneAsciiEvent(self, before: int) -> dict:
        lines = self.event_lines()
        self.assertEqual(before + 1, len(lines))
        self.assertTrue(lines[-1].isascii(), lines[-1])
        return json.loads(lines[-1])


class FreshnessTest(PlanCheckCase):
    def test_unchanged_origin_is_fresh(self) -> None:
        self.sealed_plan()
        code, envelope = self.check()
        self.assertEqual((0, "success"), (code, envelope["status"]))
        self.assertEqual("fresh", envelope["data"]["result"])
        self.assertEqual({}, envelope["data"]["changed_files"])
        new_head = self.push("src/unrelated.py")
        code, envelope = self.check()
        self.assertEqual((0, "success", "fresh"), (code, envelope["status"], envelope["data"]["result"]))
        self.assertEqual({"app": new_head}, envelope["data"]["bases"])
        self.assertEqual(self.fingerprint_digest(), envelope["data"]["fingerprint_sha256"])

    def fingerprint_digest(self) -> str:
        return sealing.sha256(self.fingerprint_file().read_bytes())

    def test_changed_declared_file_is_review_and_names_exactly_its_slices(self) -> None:
        self.sealed_plan(THREE)
        self.change("src/a.py")
        code, envelope = self.check()
        data = envelope["data"]
        self.assertEqual((3, "needs_human", "review"), (code, envelope["status"], data["result"]))
        self.assertEqual(["1"], data["slices"])
        self.assertEqual({"app:src/a.py": sealing.sha256(b"moved\n")}, data["changed_files"])
        self.assertFalse(data["review_valid"])
        self.change("docs/read.md", b"edited\n")
        self.change("src/a.py", b"a\n")
        _, envelope = self.check()
        self.assertEqual(["2"], envelope["data"]["slices"])
        self.assertEqual(["app:docs/read.md"], list(envelope["data"]["changed_files"]))

    def test_deleted_declared_file_is_stale(self) -> None:
        self.sealed_plan(THREE)
        self.remove("src/a.py")
        _, envelope = self.check()
        self.assertEqual("stale", envelope["data"]["result"])
        self.assertEqual({"app:src/a.py": "absent"}, envelope["data"]["changed_files"])
        self.assertEqual(["1"], envelope["data"]["slices"])
        self.assertIn("deleted", envelope["data"]["message"])
        self.assertEqual("needs_human", envelope["status"])

    def test_create_target_that_now_exists_is_stale(self) -> None:
        self.sealed_plan(THREE)
        self.change("src/new.py")
        _, envelope = self.check()
        self.assertEqual("stale", envelope["data"]["result"])
        self.assertEqual(["3"], envelope["data"]["slices"])
        self.assertIn("now exists", envelope["data"]["message"])

    def test_more_than_half_of_the_slices_is_stale(self) -> None:
        with self.subTest("2 of 3 slices"):
            self.sealed_plan(THREE)
            self.change("src/a.py")
            self.change("docs/read.md", b"edited\n")
            _, envelope = self.check()
            self.assertEqual("stale", envelope["data"]["result"])
            self.assertEqual(["1", "2"], envelope["data"]["slices"])
        with self.subTest("1 of 2 slices"):
            self.sealed_plan(TWO)
            self.change("src/a.py", b"third\n")
            _, envelope = self.check()
            self.assertEqual("review", envelope["data"]["result"])
            self.assertEqual(["1"], envelope["data"]["slices"])

    def test_seal_older_than_max_age_days_is_stale(self) -> None:
        self.sealed_plan()
        now = datetime.now(timezone.utc)
        cases = (("fresh at 4 days", now - timedelta(days=4), "fresh"),
                 ("stale at 6 days, no file change", now - timedelta(days=6), "stale"),
                 ("sealed in the future", now + timedelta(days=2), "stale"))
        for label, sealed_at, expected in cases:
            with self.subTest(label):
                self.rewrite_fingerprint(sealed_tests.edit(lambda d, at=sealed_at: d.update(sealed_at=at.isoformat())))
                _, envelope = self.check()
                self.assertEqual(expected, envelope["data"]["result"])
                self.assertEqual({}, envelope["data"]["changed_files"])

    def test_plan_file_changed_after_seal_is_changed(self) -> None:
        self.sealed_plan()
        self.handoff.write_bytes(self.handoff.read_bytes().replace(b"## 1. User Story\nstory\n",
                                                                   b"## 1. User Story\nedited\n"))
        self.change("src/a.py")
        code, envelope = self.check()
        self.assertEqual((3, "needs_human", "changed"), (code, envelope["status"], envelope["data"]["result"]))
        self.assertIn("handoff#1", envelope["data"]["message"])
        self.assertEqual({}, envelope["data"]["changed_files"])


class EventsTest(PlanCheckCase):
    def test_every_run_appends_exactly_one_ascii_event(self) -> None:
        self.sealed_plan(THREE)

        def run(label: str, expected: str, **kwargs) -> None:
            with self.subTest(label):
                before = len(self.event_lines())
                _, envelope = self.check(**kwargs)
                event = self.assertOneAsciiEvent(before)
                self.assertEqual(expected, event["result"])
                self.assertEqual(event["status"], envelope["status"])
                self.assertEqual("masflow", event["agent"])
                self.assertEqual("plan_check", event["mode"])
                self.assertLessEqual(len(event["message"]), 300)

        run("fresh", "fresh")
        self.rewrite_handoff(title="T\u00eftle \u00e9\u202e")
        run("changed, non-ASCII title", "changed")
        self.rewrite_handoff(title="T")
        run("invalid id", "error", plan="../x")
        run("hostile id", "error", plan=HOSTILE)
        run("bad --by", "error", record=True, by="a b")
        self.change("src/a.py")
        run("review", "review")
        self.change("docs/read.md", b"edited\n")
        run("stale", "stale")

    def test_fetch_runs_outside_the_state_lock(self) -> None:
        self.sealed_plan()
        real, seen = planbase.fetch, []

        def wrapped(repo: Path, main: str):
            with (self.state / ".lock").open("w") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(handle, fcntl.LOCK_UN)
                    seen.append(True)
                except BlockingIOError:
                    seen.append(False)
            return real(repo, main)

        with mock.patch.object(planbase, "fetch", wrapped):
            code, _ = self.check()
        self.assertEqual(0, code)
        self.assertEqual([True], seen)

    def test_failed_fetch_is_error_and_writes_only_the_event(self) -> None:
        self.sealed_plan()
        files, before = self.state_files(), len(self.event_lines())
        with mock.patch.object(planbase, "fetch", return_value=(False, "boom")):
            code, envelope = self.check()
        self.assertEqual((1, "error", "error"), (code, envelope["status"], envelope["data"]["result"]))
        event = self.assertOneAsciiEvent(before)
        self.assertEqual(PLAN, event["plan"])
        self.assertEqual(PLAN, event["story"])
        self.assertIsNone(event["fingerprint_sha256"])
        self.assertIn("boom", event["message"])
        self.assertEqual(files, self.state_files())
        self.assertEqual(PLAN, plancheck.last_check(self.events(), PLAN)["plan"])

    def test_invalid_main_is_error_without_any_git_call(self) -> None:
        self.sealed_plan()
        for main in ("-x", "a..b", "main:main"):
            with self.subTest(main):
                self.ws.config["git"] = {"main_branch": main}
                before = len(self.event_lines())
                with mock.patch.object(planbase, "git", side_effect=AssertionError("git called")), \
                        mock.patch.object(planbase, "fetch", side_effect=AssertionError("fetch called")):
                    code, envelope = self.check()
                self.assertEqual((1, "error"), (code, envelope["status"]))
                self.assertEqual(PLAN, self.assertOneAsciiEvent(before)["plan"])

    def test_hostile_text_is_echoed_short_and_ascii(self) -> None:
        self.sealed_plan()

        def hostile_title() -> None:
            self.rewrite_handoff(title=HOSTILE)

        def hostile_fingerprint_plan() -> None:
            self.rewrite_fingerprint(sealed_tests.edit(lambda d: d.update(plan=HOSTILE)))

        cases = (("cli id", {"plan": HOSTILE}, None, "error"), ("by", {"record": True, "by": HOSTILE}, None, "error"),
                 ("front matter title", {}, hostile_title, None),
                 ("fingerprint plan", {}, hostile_fingerprint_plan, "error"))
        for label, kwargs, prepare, expected in cases:
            with self.subTest(label):
                if prepare:
                    prepare()
                before = len(self.event_lines())
                _, envelope = self.check(**kwargs)
                event = self.assertOneAsciiEvent(before)
                for text in (self.stdout, json.dumps(event)):
                    self.assertTrue(text.isascii())
                    self.assertNotIn("X" * 81, text)
                self.assertNotIn("\x1b", self.event_lines()[-1])
                if expected:
                    self.assertEqual(expected, event["result"])
                if label == "cli id":
                    self.assertIsNone(event["plan"])
                    self.assertIsNone(envelope["data"]["plan"])


class InvalidPlanTest(PlanCheckCase):
    def test_invalid_sealed_plan_is_error(self) -> None:
        with self.subTest("no seal"):
            code, envelope = self.check()
            self.assertEqual((1, "error"), (code, envelope["status"]))
            self.assertEqual(PLAN, self.last_event()["plan"])
        self.seal()
        good = self.sealed_text
        with self.subTest("edited fingerprint, no new seal event"):
            self.rewrite_fingerprint(sealed_tests.edit(lambda d: d.update(sealed_at="2030-01-01T00:00:00+00:00")),
                                     with_event=False)
            self.assertEqual("error", self.check()[1]["status"])
            self.rewrite_fingerprint(lambda _text: good, with_event=False)
        spec = self.handoff.parent / "slices" / "slice-1.md"
        elsewhere = self.root / "elsewhere.md"
        with self.subTest("symlinked spec"):
            elsewhere.write_bytes(spec.read_bytes())
            original = spec.read_bytes()
            spec.unlink()
            spec.symlink_to(elsewhere)
            self.assertEqual("error", self.check()[1]["status"])
            spec.unlink()
            spec.write_bytes(original)
        self.assertEqual("success", self.check()[1]["status"])
        for label, value in (("string max_age_days", "5"), ("bool max_age_days", True)):
            with self.subTest(label):
                self.ws.config["planning"] = {"max_age_days": value}
                code, envelope = self.check()
                self.assertEqual((1, "error"), (code, envelope["status"]))
                self.assertIn("max_age_days", envelope["data"]["message"])
        self.ws.config.pop("planning")

    def test_classify_errors_on_a_missing_origin_sha_and_a_hash_failure(self) -> None:
        self.sealed_plan()
        sealed = self.load()
        with self.subTest("missing origin sha"):
            with mock.patch.object(planbase, "origin_sha", return_value=None):
                result = plancheck.classify(sealed, self.projects, "main", state.now(), 5)
            self.assertEqual("error", result["result"])
        with self.subTest("blob_sha256 ValueError"):
            with mock.patch.object(planseal, "blob_sha256", side_effect=ValueError("not a regular file")):
                result = plancheck.classify(sealed, self.projects, "main", state.now(), 5)
            self.assertEqual("error", result["result"])
        with self.subTest("project missing from the configured projects"):
            self.assertEqual("error", plancheck.classify(sealed, {}, "main", state.now(), 5)["result"])
        self.assertEqual("fresh", plancheck.classify(sealed, self.projects, "main", state.now(), 5)["result"])


class ReviewTest(PlanCheckCase):
    def reviewed(self) -> dict:
        """Check, then record the review of the changes just shown; returns the recording event data."""
        self.assertEqual("review", self.check()[1]["data"]["result"])
        _, envelope = self.check(record=True, by="alice")
        return envelope

    def test_record_review_stores_hashes_of_changed_files(self) -> None:
        self.sealed_plan(FOUR)
        head = self.change("src/a.py")
        self.assertEqual("review", self.check()[1]["data"]["result"])
        code, envelope = self.check(record=True, by="alice")
        data = envelope["data"]
        self.assertEqual((0, "warnings"), (code, envelope["status"]))
        self.assertEqual({"by": "alice", "bases": {"app": head}, "files": {"app:src/a.py": sealing.sha256(b"moved\n")}},
                         data["review"])
        self.assertTrue(data["review_valid"])
        code, envelope = self.check()
        self.assertEqual((0, "warnings", True), (code, envelope["status"], envelope["data"]["review_valid"]))
        self.assertNotIn("review", envelope["data"])
        self.assertEqual("review", envelope["data"]["result"])

    def test_review_is_void_when_a_reviewed_file_changes_again(self) -> None:
        self.sealed_plan(FOUR)
        self.change("src/a.py")
        self.reviewed()
        self.change("src/a.py", b"moved again\n")
        with self.subTest("the reviewed file changed again"):
            code, envelope = self.check()
            self.assertEqual((3, "needs_human", False), (code, envelope["status"], envelope["data"]["review_valid"]))
        self.reviewed()
        self.assertTrue(self.check()[1]["data"]["review_valid"])
        self.change("docs/read.md", b"edited\n")
        with self.subTest("another declared file changed"):
            code, envelope = self.check()
            self.assertEqual((3, "needs_human", "review", False), (code, envelope["status"], envelope["data"]["result"],
                                                                    envelope["data"]["review_valid"]))
        self.assertEqual({"app:src/a.py", "app:docs/read.md"}, set(envelope["data"]["changed_files"]))

    def test_record_review_refuses_changes_not_shown_by_the_previous_check(self) -> None:
        self.sealed_plan(FOUR)
        self.change("src/a.py")
        with self.subTest("first run"):
            self.assertRefused(self.check(record=True, by="alice"))
        self.assertEqual("review", self.check()[1]["data"]["result"])
        self.change("src/a.py", b"newer\n")
        with self.subTest("origin moved between check and record"):
            self.assertRefused(self.check(record=True, by="alice"))
        self.assertEqual("review", self.check()[1]["data"]["result"])
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        self.rewrite_fingerprint(sealed_tests.edit(lambda d: d.update(sealed_at=yesterday)))
        with self.subTest("previous check of another digest"):
            self.assertRefused(self.check(record=True, by="alice"))
        self.assertIsNone(plancheck.recorded_review(self.events(), PLAN, self.fingerprint_sha()))

    def fingerprint_sha(self) -> str:
        return sealing.sha256(self.fingerprint_file().read_bytes())

    def assertRefused(self, outcome: tuple[int, dict]) -> None:
        code, envelope = outcome
        self.assertEqual((3, "needs_human", "review", False), (code, envelope["status"], envelope["data"]["result"],
                                                                envelope["data"]["review_valid"]))
        self.assertNotIn("review", envelope["data"])
        self.assertNotIn("review", self.last_event())

    def test_record_review_on_a_non_review_result_records_nothing(self) -> None:
        self.sealed_plan(FOUR)
        with self.subTest("fresh"):
            self.check()
            code, envelope = self.check(record=True, by="alice")
            self.assertEqual((0, "success", "fresh", False), (code, envelope["status"], envelope["data"]["result"],
                                                               envelope["data"]["review_valid"]))
            self.assertNotIn("review", envelope["data"])
        self.change("src/a.py")
        self.change("docs/read.md", b"edited\n")
        self.change("src/b.py")
        with self.subTest("stale"):
            self.check()
            _, envelope = self.check(record=True, by="alice")
            self.assertEqual("stale", envelope["data"]["result"])
            self.assertNotIn("review", envelope["data"])
            self.assertFalse(envelope["data"]["review_valid"])
        self.assertTrue(all("review" not in event for event in self.events()))

    def test_by_is_validated(self) -> None:
        self.sealed_plan(FOUR)
        self.change("src/a.py")
        self.check()
        cases = (("empty", {"record": True, "by": ""}), ("65 characters", {"record": True, "by": "a" * 65}),
                 ("a space", {"record": True, "by": "a b"}), ("leading dash", {"record": True, "by": "-a"}),
                 ("trailing newline", {"record": True, "by": "alice\n"}),
                 ("--by alone", {"by": "alice"}), ("--record-review without --by", {"record": True}))
        for label, kwargs in cases:
            with self.subTest(label):
                before = len(self.event_lines())
                code, envelope = self.check(**kwargs)
                self.assertEqual((1, "error"), (code, envelope["status"]))
                event = self.assertOneAsciiEvent(before)
                self.assertEqual(PLAN, event["plan"])
                self.assertNotIn("review", event)
        self.assertTrue(plancheck.valid_reviewer("a" * 64))
        self.assertFalse(plancheck.valid_reviewer(None))
        self.check()
        self.assertEqual(0, self.check(record=True, by="alice")[0])


class EventReadersTest(unittest.TestCase):
    def event(self, **fields) -> dict:
        return {"agent": "masflow", "mode": "plan_check", "plan": "P", "fingerprint_sha256": "d", **fields}

    def test_last_check_and_recorded_review_filter_on_agent_mode_plan_and_digest(self) -> None:
        review = {"by": "a", "bases": {}, "files": {"k": "1"}}
        events = [self.event(review=review, n=1), self.event(n=2, agent="other", review={"files": {}}),
                  self.event(n=3, mode="plan_seal", review={"files": {}}), self.event(n=4, plan="Q", review={"files": {}}),
                  self.event(n=5, fingerprint_sha256="e", review={"files": {}}), "junk", self.event(n=6, review="x")]
        self.assertEqual(review, plancheck.recorded_review(events, "P", "d"))
        self.assertIsNone(plancheck.recorded_review(events, "P", None))
        self.assertEqual(6, plancheck.last_check(events, "P")["n"])
        self.assertIsNone(plancheck.last_check(events[1:4], "P"))
        self.assertTrue(plancheck.review_valid(review, {"k": "1"}))
        self.assertFalse(plancheck.review_valid(review, {"k": "2"}))
        self.assertFalse(plancheck.review_valid(review, {}))
        self.assertFalse(plancheck.review_valid(None, {"k": "1"}))


if __name__ == "__main__":
    unittest.main()
