"""`plan-promote` (`planpromote.refusals`, `planpromote.promote_event`, `masflow.cmd_plan_promote`) on temporary
repositories (MASFLOW-PLAN-PROMOTE slice 5; AC13, AC14, AC21-AC24, RC2, RC4, RC5, RC11, RC17, RC19-RC22).

The real command, the real state lock and the real installer run; only the crash, failure and no-git-call tests patch
`planinstall`, `planlane`, `planbase` or `planbuild`.
"""
import argparse
import contextlib
import fcntl
import io
import json
import os
import re
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import planbase  # noqa: E402
import planbuild  # noqa: E402
import planinstall  # noqa: E402
import planlane  # noqa: E402
import planpromote  # noqa: E402
import planseal  # noqa: E402
import state  # noqa: E402
from tests import test_plancheck as checking  # noqa: E402
from tests import test_plansealed as sealed_tests  # noqa: E402
from tests import test_planseal as sealing  # noqa: E402

PLAN = sealing.PLAN
HOSTILE = sealed_tests.HOSTILE
THREE = checking.THREE
TEMPLATE = masflow.TEMPLATES_DIR / "handoff.md"
COMMIT = re.compile(r"[0-9a-f]{40}")


def minutes_ago(minutes: int) -> str:
    return (datetime.now().astimezone() - timedelta(minutes=minutes)).isoformat(timespec="seconds")


class PromoteCase(checking.PlanCheckCase):
    def setUp(self) -> None:
        super().setUp()
        self.reset_live()

    def reset_live(self) -> None:
        """The live state of an idle workspace: the template handoff and no `slices/`."""
        live = self.state / "handoff.md"
        if live.is_symlink() or live.exists():
            live.unlink()
        live.write_bytes(TEMPLATE.read_bytes())
        slices = self.state / "slices"
        if slices.is_symlink():
            slices.unlink()
        elif slices.is_dir():
            for entry in slices.iterdir():
                entry.unlink()
            slices.rmdir()

    def promote(self, plan: str = PLAN) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
            masflow.cmd_plan_promote(self.ws, argparse.Namespace(id=plan))
        self.stdout = out.getvalue()
        return raised.exception.code, json.loads(self.stdout)

    def tree(self) -> dict:
        """Everything under the state directory (symlinks as links), except the lock and the planning worktrees."""
        found: dict[str, tuple] = {}
        for path in sorted(self.state.rglob("*")):
            relative = path.relative_to(self.state)
            if relative.parts[0] in (".lock", ".main"):
                continue
            if path.is_symlink():
                found[str(relative)] = ("link", os.readlink(path))
            elif path.is_dir():
                found[str(relative)] = ("dir",)
            else:
                found[str(relative)] = ("file", path.read_bytes())
        return found

    def ready(self, slices=None, **handoff_args) -> None:
        """A sealed plan with a fresh check."""
        if handoff_args:
            self.make_plan(slices, **handoff_args)
            self.seal()
        else:
            self.sealed_plan(slices)
        self.assertEqual("fresh", self.check()[1]["data"]["result"])

    def refused(self, needle: str, code: int = 3, status: str = "needs_human", plan: str = PLAN,
                staged: bool = False) -> dict:
        """Run the command: it refuses with `needle` in its reasons and writes nothing."""
        before = self.tree()
        got, envelope = self.promote(plan)
        self.assertEqual((code, status), (got, envelope["status"]), self.stdout)
        text = " ".join([envelope["summary"], *envelope["data"].get("problems", [])])
        self.assertIn(needle, text)
        self.assertEqual(before, self.tree())
        if not staged:
            self.assertFalse(os.path.lexists(self.state / ".promote"))
        return envelope

    def promoted(self) -> dict:
        code, envelope = self.promote()
        self.assertEqual((0, "success"), (code, envelope["status"]), self.stdout)
        return envelope

    def promote_events(self) -> list[dict]:
        return [event for event in self.events() if event.get("mode") == "plan_promote"]

    def plant(self, **changes) -> None:
        """Append a copy of the last plan_check event with `changes` (an altered or aged check)."""
        event = dict(plan_check_event(self.events()), **changes)
        planlane.append_event(self.state, event)

    def baseline(self) -> dict:
        self.assertIn(self.check()[1]["data"]["result"], ("fresh", "review"))
        return plan_check_event(self.events())

    def origin_head(self) -> str:
        return sealing.sh(self.repo, "git", "rev-parse", "origin/main")


def plan_check_event(events: list[dict]) -> dict:
    return [event for event in events if event.get("mode") == "plan_check"][-1]


class PromotedTest(PromoteCase):
    def test_fresh_plan_is_promoted_at_phase_4(self) -> None:
        self.make_plan(extra_front="closes: CARD-1\n")
        self.seal()
        self.assertEqual("fresh", self.check()[1]["data"]["result"])
        prepared = {path.name: path.read_bytes() for path in (self.handoff.parent / "slices").iterdir()}
        prepared_tree = {key: value for key, value in self.tree().items() if key.startswith("prepared")}
        envelope = self.promoted()
        data = envelope["data"]
        self.assertEqual((PLAN, 1, "1"), (data["plan"], data["slices"], data["current_slice"]))
        self.assertEqual(sealing.sha256(self.fingerprint_file().read_bytes()), data["fingerprint_sha256"])
        meta, body = state.split_front_matter((self.state / "handoff.md").read_text(encoding="utf-8"))
        self.assertEqual((PLAN, "4", "in_progress", "1"),
                         (meta["story"], str(meta["phase"]), meta["status"], str(meta["current_slice"])))
        self.assertEqual(("T", "CAP-X-01", "full", "CARD-1"),
                         (meta["title"], meta["capability"], meta["track"], meta["closes"]))
        self.assertEqual(prepared, {path.name: path.read_bytes() for path in (self.state / "slices").iterdir()})
        self.assertEqual(prepared_tree, {key: value for key, value in self.tree().items() if key.startswith("prepared")})
        self.assertFalse(os.path.lexists(self.state / ".promote"))
        self.assertEqual(1, len(self.promote_events()))
        self.assertTrue(self.is_check_clean())
        log = argparse.Namespace(agent="orchestrator", status="success", message="next", mode=None, slice=None,
                                 slice_status=None, branch=None, retries=None, set=["phase=5"], plan=None)
        with contextlib.redirect_stdout(io.StringIO()):
            masflow.cmd_log(self.ws, log)
        after = (self.state / "handoff.md").read_text(encoding="utf-8")
        self.assertEqual("CARD-1", state.split_front_matter(after)[0]["closes"])
        self.assertEqual("5", str(state.split_front_matter(after)[0]["phase"]))

    def is_check_clean(self) -> bool:
        """`masflow.py check` on the promoted workspace: its handoff raises no problem."""
        for name in masflow.STATE_TEMPLATES:
            if not (self.state / name).exists():
                (self.state / name).write_text("x\n", encoding="utf-8")
        project = {"name": "app", "path": str(self.repo), "tests": {"full": "true"}}
        workspace = masflow.Workspace(self.root, {**self.config, "projects": [project]})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                masflow.cmd_check(workspace)
            except SystemExit:
                self.fail(out.getvalue())
        return "problems found" not in out.getvalue()

    def test_review_plan_with_recorded_review_is_promoted(self) -> None:
        self.sealed_plan(THREE)
        head = self.change("src/a.py")
        self.assertEqual("review", self.check()[1]["data"]["result"])
        self.assertEqual("warnings", self.check(record=True, by="alice")[1]["status"])
        self.promoted()
        event = self.promote_events()[0]
        self.assertEqual("alice", event["review"]["by"])
        self.assertEqual({"app": head}, event["review"]["bases"])
        self.assertEqual({"app": head}, event["checked_bases"])
        self.assertEqual({"app": self.fingerprint()["bases"]["app"]}, event["bases"])
        self.assertNotEqual(event["bases"], event["checked_bases"])
        self.assertEqual({"app:src/a.py": sealing.sha256(b"moved\n")}, event["review"]["files"])

    def test_exactly_one_ascii_promote_event_with_digest_bases_and_review(self) -> None:
        self.ready()
        checks = [event for event in self.events() if event.get("mode") == "plan_check"]
        self.promoted()
        lines = self.event_lines()
        found = [line for line in lines if '"plan_promote"' in line]
        self.assertEqual(1, len(found))
        self.assertTrue(found[0].isascii())
        self.assertEqual(found[0], lines[-1])
        event = json.loads(found[0])
        self.assertEqual(planinstall.EVENT_KEYS, set(event))
        self.assertEqual(sealing.sha256(self.fingerprint_file().read_bytes()), event["fingerprint_sha256"])
        self.assertEqual(("masflow", "plan_promote", "success", "4", "full", PLAN, PLAN),
                         tuple(event[key] for key in ("agent", "mode", "status", "phase", "track", "story", "plan")))
        origin = self.origin_head()
        self.assertEqual(({"app": origin}, {"app": origin}), (event["bases"], event["checked_bases"]))
        for commit in (*event["bases"].values(), *event["checked_bases"].values()):
            self.assertRegex(commit, COMMIT)
        self.assertIsNone(event["review"])
        self.assertIsNone(planinstall.event_problem(event, PLAN))
        self.assertEqual(checks, [e for e in self.events() if e.get("mode") == "plan_check"])

    def test_second_promote_refuses(self) -> None:
        self.ready()
        self.promoted()
        with self.subTest("at once: the live state is busy"):
            self.refused("holds the story")
        with self.subTest("after the live state is reset to idle: already promoted"):
            self.reset_live()
            self.refused("already promoted")
        self.assertEqual(1, len(self.promote_events()))

    def test_promote_completes_under_the_real_state_lock(self) -> None:
        self.ready()
        held: list[bool] = []
        real = planinstall.install

        def install(*args, **kwargs):
            with (self.state / ".lock").open("w") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(True)
                else:
                    held.append(False)
                    fcntl.flock(handle, fcntl.LOCK_UN)
            return real(*args, **kwargs)

        with mock.patch.object(planinstall, "install", install), \
                mock.patch.object(masflow, "_record", side_effect=AssertionError("record")), \
                mock.patch.object(masflow, "record", side_effect=AssertionError("record")):
            self.promoted()
        self.assertEqual([True], held)
        with (self.state / ".lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


class RefusalTest(PromoteCase):
    def test_busy_live_state_is_refused(self) -> None:
        self.ready()
        live = self.state / "handoff.md"
        idle = TEMPLATE.read_text(encoding="utf-8")
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()

        def story_set() -> None:
            live.write_text(state.update_front_matter(idle, {"story": "OTHER-1", "status": "in_progress"}), encoding="utf-8")

        def awaiting() -> None:
            live.write_text(state.update_front_matter(idle, {"status": "awaiting_human"}), encoding="utf-8")

        def file_in_slices() -> None:
            (self.state / "slices").mkdir()
            (self.state / "slices" / "slice-1.md").write_text("x\n", encoding="utf-8")

        def symlinked_slices() -> None:
            (self.state / "slices").symlink_to(elsewhere)

        def symlinked_handoff() -> None:
            target = self.root / "idle.md"
            target.write_text(idle, encoding="utf-8")
            live.unlink()
            live.symlink_to(target)

        def missing_handoff() -> None:
            live.unlink()

        def duplicated_story() -> None:
            live.write_text(idle.replace("story: null\n", "story: OTHER-1\nstory: null\n", 1), encoding="utf-8")

        cases = (("story set", story_set, "holds the story"), ("status awaiting_human", awaiting, "not idle"),
                 ("a file in live slices", file_in_slices, "not empty"),
                 ("symlinked slices", symlinked_slices, "not a real directory"),
                 ("symlinked live handoff", symlinked_handoff, "not a regular file"),
                 ("missing live handoff", missing_handoff, "missing"),
                 ("duplicated story key, last value null", duplicated_story, "repeats the front matter key"))
        for label, arrange, needle in cases:
            with self.subTest(label):
                self.reset_live()
                arrange()
                self.refused(needle)
        self.reset_live()
        self.promoted()

    def test_stale_changed_and_unreviewed_plans_are_refused(self) -> None:
        with self.subTest("stale: a declared file was deleted at origin"):
            self.sealed_plan(THREE)
            self.remove("src/a.py")
            self.assertEqual("stale", self.check()[1]["data"]["result"])
            self.refused("plan-check result is stale")
            self.plant(result="fresh", status="success")
            self.refused("plan-check result is stale")
            self.change("src/a.py", b"a\n")
        with self.subTest("changed: a plan file differs from the seal"):
            self.sealed_plan(THREE)
            self.assertEqual("fresh", self.check()[1]["data"]["result"])
            spec = self.handoff.parent / "slices" / "slice-1.md"
            spec.write_text(spec.read_text(encoding="utf-8") + "\nedited after the seal\n", encoding="utf-8")
            self.refused("changed after the seal")
        with self.subTest("review without a recorded review"):
            self.sealed_plan(THREE)
            self.change("src/a.py", b"first\n")
            self.assertEqual("review", self.check()[1]["data"]["result"])
            self.refused("no valid recorded review")
        with self.subTest("a recorded review voided by a second change"):
            self.assertEqual("warnings", self.check(record=True, by="alice")[1]["status"])
            self.change("src/a.py", b"second\n")
            self.assertEqual("review", self.check()[1]["data"]["result"])
            self.refused("no valid recorded review")
        with self.subTest("the review of the second change makes it promotable"):
            self.assertEqual("warnings", self.check(record=True, by="alice")[1]["status"])
            self.promoted()

    def test_promote_refuses_after_card_note(self) -> None:
        self.sealed_plan(THREE)
        self.assertEqual("fresh", self.check()[1]["data"]["result"])
        live = (self.state / "handoff.md").read_bytes()
        text = self.board.read_text(encoding="utf-8")
        self.board.write_text(text.replace("the planned story · track: full\n",
                                           "the planned story · track: full\n  - a note after the seal\n"),
                              encoding="utf-8")
        self.refused("plan file card changed after the seal")
        self.assertEqual(live, (self.state / "handoff.md").read_bytes())
        self.assertFalse((self.state / "slices").exists())
        self.assertEqual([], self.promote_events())

    def test_missing_or_outdated_check_is_refused(self) -> None:
        self.sealed_plan()
        with self.subTest("no check at all"):
            self.refused("no plan-check event")
        with self.subTest("origin moved and fetched after the check"):
            self.baseline()
            self.push("src/unrelated.py")
            sealing.sh(self.repo, "git", "fetch", "-q", "origin")
            self.refused("origin moved since the last plan-check")
        with self.subTest("a failed-fetch check after an earlier fresh one"):
            self.baseline()
            with mock.patch.object(planbase, "fetch", return_value=(False, "no network")):
                self.assertEqual("error", self.check()[1]["data"]["result"])
            self.refused("last plan-check result is error")
        with self.subTest("the last check is of another seal digest"):
            self.baseline()
            self.plant(fingerprint_sha256="0" * 64)
            self.refused("another seal")
        with self.subTest("bases is a list"):
            self.baseline()
            self.plant(bases=[self.origin_head()])
            self.refused("origin moved since the last plan-check")
        with self.subTest("bases names another commit"):
            self.baseline()
            self.plant(bases={"app": "1" * 40})
            self.refused("origin moved since the last plan-check")
        with self.subTest("the check is older than the bound"):
            self.baseline()
            self.plant(ts=minutes_ago(planpromote.MAX_CHECK_AGE_MINUTES + 1))
            self.refused("older than 60 minutes")
        with self.subTest("the check is dated in the future"):
            self.baseline()
            self.plant(ts=minutes_ago(-5))
            self.refused("dated in the future")
        with self.subTest("the check date is naive"):
            self.baseline()
            self.plant(ts="2026-01-01T00:00:00")
            self.refused("no usable date")
        with self.subTest("a check by another agent does not count"):
            self.baseline()
            self.plant(agent="human", ts=minutes_ago(120))
            self.promoted()

    def test_invalid_sealed_plan_is_refused(self) -> None:
        self.ready()
        with self.subTest("fingerprint version"):
            self.rewrite_fingerprint(sealed_tests.edit(lambda data: data.update(version=3)))
            self.refused("version must be 2", code=1, status="error")
        with self.subTest("fingerprint version 1"):
            self.rewrite_fingerprint(sealed_tests.edit(lambda data: (data.update(version=1), data.pop("card"))))
            self.refused("version 1 was sealed before card digests", code=1, status="error")
        with self.subTest("no seal event of the fingerprint"):
            self.rewrite_fingerprint(lambda text: text + " ", with_event=False)
            self.refused("differs from the last plan_seal event", code=1, status="error")
        with self.subTest("a plan that was never prepared"):
            self.refused("no prepared handoff", code=1, status="error", plan="NOPE-1")
        with self.subTest("a symlink under prepared"):
            spec = self.handoff.parent / "slices" / "slice-1.md"
            elsewhere = self.root / "elsewhere.md"
            elsewhere.write_bytes(spec.read_bytes())
            spec.unlink()
            spec.symlink_to(elsewhere)
            self.refused("unsafe path", code=1, status="error")

    def test_invalid_id_or_main_is_error_with_nothing_written(self) -> None:
        self.ready()
        for plan in ("../x", "-x", "a b", "", "a\nb"):
            with self.subTest(plan=plan), mock.patch.object(planbase, "git", side_effect=AssertionError("git")):
                self.refused("invalid plan id", code=1, status="error", plan=plan)
        for main in ("-x", "a..b", "main:main", "", "/main"):
            with self.subTest(main=main), mock.patch.object(planbase, "git", side_effect=AssertionError("git")):
                self.ws.config["git"] = {"main_branch": main}
                self.refused("invalid main branch", code=1, status="error")
        self.ws.config.pop("git")
        self.promoted()

    def test_seal_refusals_are_rerun_on_the_promoted_bytes(self) -> None:
        self.ready()
        kept = [line for line in self.event_lines() if '"threat_model"' not in line]
        (self.state / "events.jsonl").write_text("\n".join(kept) + "\n", encoding="utf-8")
        self.refused("security:threat_model: no event for the logged verdict")


class InstallTest(PromoteCase):
    def test_live_problem_stops_before_any_write(self) -> None:
        self.ready()
        real = planbuild.build_handoff

        def duplicating(*args, **kwargs) -> str:
            return real(*args, **kwargs).replace(f"story: {PLAN}\n", f"story: {PLAN}\nstory: {PLAN}\n", 1)

        with mock.patch.object(planbuild, "build_handoff", duplicating), \
                mock.patch.object(planinstall, "install", side_effect=AssertionError("install")):
            self.refused("duplicated")

    def test_install_failure_is_error_and_restores(self) -> None:
        self.ready()
        with mock.patch.object(planinstall.os, "replace", side_effect=OSError("disk full")):
            envelope = self.refused("install failed", code=1, status="error")
        self.assertNotIn("problems", envelope["data"])
        self.assertEqual([], self.promote_events())
        self.promoted()

    def crash(self, patched_call: tuple) -> None:
        """A promote that dies half way: its staging stays behind (nothing restores it)."""
        owner, name = patched_call
        with mock.patch.object(planinstall, "_restore"), mock.patch.object(owner, name, side_effect=OSError("crash")):
            self.assertEqual("error", self.promote()[1]["status"])
        self.assertTrue(os.path.lexists(self.state / ".promote"))

    def test_leftover_staging_is_recovered_or_stops_for_the_human(self) -> None:
        self.ready()
        with self.subTest("crash before the handoff is replaced: rolled back, then promoted"):
            self.crash((planinstall.os, "replace"))
            self.assertEqual("idle", state.split_front_matter((self.state / "handoff.md").read_text(encoding="utf-8"))[0]["status"])
            self.promoted()
            self.assertFalse(os.path.lexists(self.state / ".promote"))
            self.assertEqual(1, len(self.promote_events()))
        with self.subTest("crash before the event: rolled forward, then busy"):
            self.reset_live()
            self.drop_promote_events()
            self.crash((planlane, "append_event"))
            self.assertEqual([], self.promote_events())
            code, envelope = self.promote()
            self.assertEqual((3, "needs_human"), (code, envelope["status"]))
            self.assertIn("holds the story", " ".join(envelope["data"]["problems"]))
            self.assertEqual("rolled forward", envelope["data"]["recovered"])
            self.assertFalse(os.path.lexists(self.state / ".promote"))
            self.assertEqual(1, len(self.promote_events()))
            self.assertEqual(PLAN, state.split_front_matter((self.state / "handoff.md").read_text(encoding="utf-8"))[0]["story"])
        for label, arrange in (("an unreadable journal", self.plant_bad_journal),
                               ("a hostile entry name", self.plant_hostile_name),
                               ("a hostile journal field", self.plant_hostile_journal)):
            with self.subTest(label):
                self.reset_live()
                self.drop_promote_events()
                self.remove_staging()
                arrange()
                before = self.tree()
                code, envelope = self.promote()
                self.assertEqual((3, "needs_human"), (code, envelope["status"]))
                self.assertEqual(before, self.tree())
                self.assertAscii(self.stdout)

    def drop_promote_events(self) -> None:
        kept = [line for line in self.event_lines() if '"plan_promote"' not in line]
        (self.state / "events.jsonl").write_text("\n".join(kept) + "\n", encoding="utf-8")

    def remove_staging(self) -> None:
        staging = self.state / ".promote"
        if os.path.lexists(staging):
            for entry in staging.rglob("*"):
                if entry.is_file():
                    entry.unlink()
            for entry in sorted(staging.rglob("*"), reverse=True):
                entry.rmdir()
            staging.rmdir()

    def plant_bad_journal(self) -> None:
        (self.state / ".promote").mkdir()
        (self.state / ".promote" / "journal.json").write_text('{"plan": "x"}', encoding="utf-8")

    def plant_hostile_name(self) -> None:
        self.plant_bad_journal()
        (self.state / ".promote" / HOSTILE).write_text("x", encoding="utf-8")

    def plant_hostile_journal(self) -> None:
        (self.state / ".promote").mkdir()
        journal = {"version": 1, "plan": HOSTILE, "before_sha256": "a" * 64, "handoff_sha256": "b" * 64,
                   "specs": {HOSTILE: "c" * 64}, "event": {HOSTILE: HOSTILE}}
        (self.state / ".promote" / "journal.json").write_text(json.dumps(journal), encoding="utf-8")

    def assertAscii(self, text: str) -> None:
        self.assertNotIn(chr(27), text)
        self.assertNotIn("X" * 81, text)
        self.assertTrue(all(char == "\n" or 0x20 <= ord(char) < 0x7F for char in text), text)


class HostileTextTest(PromoteCase):
    def test_hostile_text_is_echoed_short_and_ascii(self) -> None:
        self.ready()
        with self.subTest("the CLI ID"):
            envelope = self.refused("invalid plan id", code=1, status="error", plan=HOSTILE)
            self.assertAscii(self.stdout)
            self.assertLessEqual(len(envelope["data"]["plan"]), 80)
        with self.subTest("the fingerprint plan"):
            self.rewrite_fingerprint(sealed_tests.edit(lambda data: data.update(plan=HOSTILE)))
            envelope = self.refused("fingerprint plan is", code=1, status="error")
            self.assertAscii(self.stdout)
            for problem in envelope["data"]["problems"]:
                self.assertLessEqual(len(problem), 140)

    def assertAscii(self, text: str) -> None:
        self.assertNotIn(chr(27), text)
        self.assertNotIn("X" * 81, text)
        self.assertNotIn("é", text)
        self.assertTrue(all(char == "\n" or 0x20 <= ord(char) < 0x7F for char in text), text)


class PromoteEventTest(PromoteCase):
    def test_promote_event_has_exactly_the_installer_shape(self) -> None:
        self.ready()
        with planseal.take_snapshot(self.state, PLAN) as snap:
            sealed = sealed_tests.plansealed.load(self.state, PLAN, self.projects, self.events(), snap)
        classification = {"bases": {"app": self.origin_head()}}
        event = planpromote.promote_event(sealed, classification, None, state.now())
        self.assertEqual(planinstall.EVENT_KEYS, set(event))
        self.assertIsNone(planinstall.event_problem(event, PLAN))
        self.assertEqual("full", event["track"])


if __name__ == "__main__":
    unittest.main()
