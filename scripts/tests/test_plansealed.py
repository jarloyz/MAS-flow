"""Shared sealed-plan reader (`plansealed.load`, `plansealed.echo`) and `seal_problems(content_only=True)`
(MASFLOW-PLAN-PROMOTE slice 1; AC11, AC22, RC3, RC7, RC15, RC16, RC21).

Every mutated fingerprint gets a matching `plan_seal` event, so only the guard under test refuses it.
"""
import hashlib
import json
import os
import sys
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cardstore  # noqa: E402
import masflow  # noqa: E402
import plancheck  # noqa: E402
import planlane  # noqa: E402
import planseal  # noqa: E402
import plansealed  # noqa: E402
import state  # noqa: E402
from tests import test_planseal as sealing  # noqa: E402

PLAN = sealing.PLAN
HOSTILE = "\x1b[31mevil\né‮" + "X" * 200


def edit(change: Callable[[dict], None]) -> Callable[[str], str]:
    """A `rewrite_fingerprint` mutation that edits the parsed fingerprint."""
    def mutate(text: str) -> str:
        data = json.loads(text)
        change(data)
        return planseal.fingerprint_text(data)
    return mutate


class SealedPlanCase(sealing.SealCase):
    sealed_text = ""

    def seal(self) -> dict:
        fingerprint = self.assertSealed()
        self.sealed_text = self.fingerprint_file().read_text(encoding="utf-8")
        return fingerprint

    def fingerprint(self) -> dict:
        return json.loads(self.fingerprint_file().read_text(encoding="utf-8"))

    def rewrite_fingerprint(self, mutate: Callable[[str], str | bytes], with_event: bool = True) -> str:
        """Replace fingerprint.json by `mutate(<the sealed text>)`; record a seal event with its digest."""
        out = mutate(self.sealed_text)
        data = out if isinstance(out, bytes) else out.encode("utf-8")
        self.fingerprint_file().write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        if with_event:
            planlane.append_event(self.state, {"ts": state.now(), "story": None, "agent": "masflow",
                                               "mode": "plan_seal", "status": "success", "plan": PLAN,
                                               "fingerprint_sha256": digest})
        return digest

    def load(self, plan_id: str = PLAN, events: list[dict] | None = None) -> plansealed.Sealed:
        with planseal.take_snapshot(self.state, PLAN) as snap:
            return plansealed.load(self.state, plan_id, self.projects, self.events() if events is None else events, snap)

    def assertInvalid(self, needle: str, sealed: plansealed.Sealed) -> None:
        self.assertTrue(any(needle in reason for reason in sealed.invalid), f"{needle!r} not in {sealed.invalid}")

    def drop_events(self, mode: str) -> list[dict]:
        return [event for event in self.events() if event.get("mode") != mode]


class SealedPlanLoadTest(SealedPlanCase):
    def test_sealed_plan_loads_clean(self) -> None:
        self.seal()
        sealed = self.load()
        self.assertEqual([], sealed.invalid)
        self.assertEqual([], sealed.changed)
        self.assertEqual(PLAN, sealed.plan_id)
        self.assertEqual(self.fingerprint(), sealed.fingerprint)
        self.assertEqual(hashlib.sha256(self.fingerprint_file().read_bytes()).hexdigest(), sealed.digest)
        self.assertEqual("plan_seal", sealed.seal_event["mode"])
        self.assertEqual(self.events()[-1], sealed.seal_event)
        self.assertEqual(PLAN, sealed.base["plan"])

    def test_fingerprint_must_be_a_utf8_json_object(self) -> None:
        self.seal()
        for label, data in (("invalid utf-8", b"\xff\xfe{}"), ("a list", b"[]\n"), ("not json", b"{")):
            with self.subTest(label):
                self.rewrite_fingerprint(lambda _text, data=data: data)
                sealed = self.load()
                self.assertInvalid("fingerprint.json is not", sealed)
                self.assertEqual({}, sealed.fingerprint)
                self.assertIsNone(sealed.seal_event)

    def test_unreadable_or_unsafe_plan_is_refused_before_the_fingerprint_is_read(self) -> None:
        self.seal()
        spec = self.handoff.parent / "slices" / "slice-1.md"
        good_spec = spec.read_bytes()
        good_handoff = self.handoff.read_bytes()
        with mock.patch.object(planseal, "read_regular", side_effect=AssertionError("fingerprint read")):
            spec.write_bytes(b"\xff\xfe not utf-8")
            with self.subTest("unreadable plan file (snap.unreadable)"):
                sealed = self.load()
                self.assertInvalid("plan file unreadable", sealed)
                self.assertEqual({}, sealed.fingerprint)
            spec.write_bytes(good_spec)
            self.handoff.unlink()
            with self.subTest("missing handoff"):
                self.assertInvalid("no prepared handoff", self.load())
            self.handoff.write_bytes(good_handoff)
            with self.subTest("invalid plan id"):
                self.assertInvalid("invalid plan id", self.load(plan_id="../x"))
        self.assertEqual([], self.load().invalid)

    def test_fingerprint_schema_and_sha_shapes_are_refused(self) -> None:
        self.seal()
        sha = "a" * 40

        def slice_one(data: dict) -> dict:
            return data["slices"]["1"]

        cases: list[tuple[str, Callable[[dict], None], str]] = [
            ("bool version", lambda d: d.update(version=True), "version must be 2"),
            ("version 3", lambda d: d.update(version=3), "version must be 2"),
            ("card not a sha", lambda d: d.update(card="abc"), "card is not a sha256"),
            ("card uppercase", lambda d: d.update(card="A" * 64), "card is not a sha256"),
            ("card missing word", lambda d: d.update(card="missing"), "card is not a sha256"),
            ("card not a string", lambda d: d.update(card=5), "card is not a sha256"),
            ("other plan", lambda d: d.update(plan="OTHER"), "fingerprint plan is"),
            ("naive sealed_at", lambda d: d.update(sealed_at="2026-01-01T00:00:00"), "sealed_at"),
            ("extra key", lambda d: d.update(extra=1), "keys must be exactly"),
            ("missing key", lambda d: d.pop("files"), "keys must be exactly"),
            ("unconfigured project", lambda d: d.update(bases={"zzz": sha}, planning_bases={"zzz": sha}),
             "unconfigured project"),
            ("short base sha", lambda d: d["bases"].update(app="abc"), "not a 40 hex sha"),
            ("uppercase base sha", lambda d: d["planning_bases"].update(app=d["planning_bases"]["app"].upper()),
             "not a 40 hex sha"),
            ("different project sets", lambda d: d.update(planning_bases={}), "different projects"),
            ("uppercase file sha", lambda d: d["files"].update({"app:src/a.py": d["files"]["app:src/a.py"].upper()}),
             "neither 'absent' nor a sha256"),
            ("non-sha file value", lambda d: d["files"].update({"app:src/a.py": "abc"}), "neither 'absent'"),
            ("dotdot file key", lambda d: d["files"].update({"app:../x": "absent"}), "path "),
            ("file key of unknown project", lambda d: d["files"].update({"zzz:src/a.py": "absent"}),
             "no project of bases"),
            ("bad slice id", lambda d: d["slices"].update({"a b": d["slices"].pop("1")}), "invalid slice id"),
            ("slice with extra key", lambda d: slice_one(d).update(extra=[]), "keys must be exactly project"),
            ("slice project not in bases", lambda d: slice_one(d).update(project="zzz"), "is not in bases"),
            ("slice writes not a list", lambda d: slice_one(d).update(writes="app:src/a.py"), "writes is not a list"),
            ("slice writes bad path", lambda d: slice_one(d).update(writes=["app:/etc/x"]), "writes key"),
            ("plan_files key missing", lambda d: d["plan_files"].pop("handoff#1"), "plan_files keys differ"),
            ("plan_files extra key", lambda d: d["plan_files"].update({"slices/slice-9.md": "0" * 64}),
             "plan_files keys differ"),
            ("uppercase plan_files sha", lambda d: d["plan_files"].update({"base.json": "A" * 64}), "wrong shape"),
            ("meta not a string", lambda d: d["plan_files"].update({"handoff#meta": 5}), "wrong shape"),
            ("plan_files not an object", lambda d: d.update(plan_files=[]), "plan_files is not an object"),
        ]
        for label, change, needle in cases:
            with self.subTest(label):
                self.rewrite_fingerprint(edit(change))
                sealed = self.load()
                self.assertInvalid(needle, sealed)

    def test_version_1_fingerprint_fails_closed_with_reason(self) -> None:
        self.seal()
        self.rewrite_fingerprint(edit(lambda d: (d.update(version=1), d.pop("card"))))
        sealed = self.load()
        self.assertEqual(["fingerprint version 1 was sealed before card digests: the card was never checked; "
                          "re-seal with plan-seal"], sealed.invalid)
        self.assertEqual([], sealed.changed)
        self.assertEqual("error", plancheck.classify(sealed, self.projects, "main", state.now(), 14)["result"])
        self.rewrite_fingerprint(edit(lambda d: d.update(version=1)))
        self.assertEqual(1, len(self.load().invalid))
        self.rewrite_fingerprint(edit(lambda d: d.update(version=True)))
        self.assertNotIn("version 1 was sealed", " ".join(self.load().invalid))

    def test_bad_card_value_is_schema_problem(self) -> None:
        self.seal()
        for value in ("", "g" * 64, "a" * 63, None, ["a" * 64]):
            with self.subTest(repr(value)):
                self.rewrite_fingerprint(edit(lambda d, value=value: d.update(card=value)))
                self.assertInvalid("card is not a sha256", self.load())

    def test_file_keys_must_equal_reads_and_writes(self) -> None:
        self.seal()
        cases = (("a key is missing", lambda d: d["files"].pop("app:docs/read.md")),
                 ("an undeclared key", lambda d: d["files"].update({"app:src/extra.py": "absent"})))
        for label, change in cases:
            with self.subTest(label):
                self.rewrite_fingerprint(edit(change))
                self.assertInvalid("files keys differ", self.load())

    def test_fingerprint_digest_must_equal_the_last_seal_event(self) -> None:
        self.seal()
        first = self.fingerprint_file().read_bytes()
        with self.subTest("edited file, no new event"):
            self.rewrite_fingerprint(edit(lambda d: d.update(sealed_at="2030-01-01T00:00:00+00:00")), with_event=False)
            self.assertInvalid("differs from the last plan_seal event", self.load())
        with self.subTest("no plan_seal event"):
            self.assertInvalid("no plan_seal event", self.load(events=self.drop_events("plan_seal")))
        with self.subTest("a seal event of another agent or status does not count"):
            events = [dict(event, status="rejected") if event.get("mode") == "plan_seal" else event
                      for event in self.events()]
            self.assertInvalid("no plan_seal event", self.load(events=events))
        with self.subTest("sealed twice: only the last event counts"):
            self.rewrite_fingerprint(edit(lambda d: d.update(sealed_at="2031-01-01T00:00:00+00:00")))
            self.assertEqual([], self.load().invalid)
            self.fingerprint_file().write_bytes(first)
            self.assertInvalid("differs from the last plan_seal event", self.load())

    def test_base_json_must_equal_the_last_plan_base_event(self) -> None:
        self.seal()
        with self.subTest("no plan_base event names the plan"):
            self.assertInvalid("no plan_base event", self.load(events=self.drop_events("plan_base")))
        with self.subTest("the last plan_base event has other shas"):
            planlane.append_event(self.state, {"ts": state.now(), "story": None, "agent": "masflow",
                                               "mode": "plan_base", "status": "success", "plans": [PLAN],
                                               "bases": {"app": "b" * 40}})
            sealed = self.load()
            self.assertInvalid("differ from the last plan_base event", sealed)
            self.assertIsNone(sealed.base)

    def test_planning_bases_must_equal_the_base_record(self) -> None:
        self.seal()
        self.rewrite_fingerprint(edit(lambda d: d.update(planning_bases={"app": "c" * 40})))
        self.assertInvalid("planning_bases differ", self.load())

    def test_fingerprint_slices_must_equal_the_loaded_specs(self) -> None:
        self.seal()

        def move_read(data: dict) -> None:
            data["slices"]["1"]["reads"] = []
            data["slices"]["1"]["writes"].append("app:docs/read.md")

        self.rewrite_fingerprint(edit(move_read))
        self.assertInvalid("slices differ from the slice specs", self.load())

    def test_symlink_under_prepared_is_refused_before_any_read(self) -> None:
        self.seal()
        spec = self.handoff.parent / "slices" / "slice-1.md"
        elsewhere = self.root / "elsewhere.md"
        elsewhere.write_bytes(spec.read_bytes())
        spec.unlink()
        spec.symlink_to(elsewhere)
        with mock.patch.object(planseal, "read_regular", side_effect=AssertionError("read")), \
                mock.patch.object(planseal, "_read_regular", side_effect=AssertionError("read")):
            sealed = self.load()
        self.assertInvalid("unsafe path", sealed)
        self.assertEqual({}, sealed.fingerprint)

    def test_plan_file_changed_after_the_seal_is_named(self) -> None:
        self.seal()
        spec = self.handoff.parent / "slices" / "slice-1.md"
        base = planlane.base_path(self.state, PLAN)
        originals = {path: path.read_bytes() for path in (self.handoff, spec, base)}
        edits = (("handoff#1", self.handoff, lambda b: b.replace(b"## 1. User Story\nstory\n",
                                                                 b"## 1. User Story\nstory edited\n")),
                 ("slices/slice-1.md", spec, lambda b: b + b"\nnote\n"),
                 ("base.json", base, lambda b: b + b" "))
        for key, path, change in edits:
            with self.subTest(key):
                path.write_bytes(change(originals[path]))
                sealed = self.load()
                self.assertEqual([key], sealed.changed)
                self.assertEqual([], sealed.invalid)
                path.write_bytes(originals[path])
        self.assertEqual([], self.load().changed)

    def test_handoff_meta_mismatch_is_named(self) -> None:
        self.seal()
        original = self.handoff.read_bytes()
        for field, value in (("track", "standard"), ("capability", "CAP-Y-02"), ("closes", "[CARD-1]"),
                             ("title", "Another title")):
            with self.subTest(field):
                self.rewrite_handoff(**{field: value})
                sealed = self.load()
                self.assertEqual(["handoff#meta"], sealed.changed)
                self.assertEqual([], sealed.invalid)
                self.handoff.write_bytes(original)
        self.assertEqual([], self.load().changed)

    def test_each_plan_file_is_read_once(self) -> None:
        self.seal()
        opened: list[str] = []
        real_open = os.open

        def recording(path, *args, **kwargs):
            opened.append(str(path))
            return real_open(path, *args, **kwargs)

        events = self.events()
        with planseal.take_snapshot(self.state, PLAN) as snap, mock.patch.object(planseal.os, "open", recording):
            sealed = plansealed.load(self.state, PLAN, self.projects, events, snap)
        self.assertEqual([], sealed.invalid)
        self.assertEqual([str(planlane.fingerprint_path(self.state, PLAN)), str(self.board)], opened)

    def test_hostile_text_is_echoed_short_and_ascii(self) -> None:
        self.seal()
        shown = plansealed.echo(HOSTILE)
        self.assertEqual(80, len(shown))
        self.assertTrue(all(0x20 <= ord(char) < 0x7F for char in shown))
        self.assertEqual(80, len(plansealed.echo(b"\xff" * 500)))
        self.assertEqual("ok", plansealed.echo("ok"))
        hostile_project = {"bases": {HOSTILE: "a" * 40}, "planning_bases": {HOSTILE: "a" * 40}}
        cases = {
            "fingerprint plan": lambda: (self.rewrite_fingerprint(edit(lambda d: d.update(plan=HOSTILE))), self.load())[1],
            "project name": lambda: (self.rewrite_fingerprint(edit(lambda d: d.update(hostile_project))), self.load())[1],
            "plan_id": lambda: self.load(plan_id=HOSTILE),
        }
        for label, run in cases.items():
            with self.subTest(label):
                sealed = run()
                self.assertTrue(sealed.invalid)
                for reason in sealed.invalid:
                    self.assertTrue(all(0x20 <= ord(char) < 0x7F for char in reason), reason)
                    self.assertNotIn(HOSTILE, reason)
                self.assertTrue(all(0x20 <= ord(char) < 0x7F for char in sealed.plan_id))
                self.assertTrue(any(shown in reason for reason in sealed.invalid), sealed.invalid)


class CardChangeTest(SealedPlanCase):
    def note_on_board_md(self) -> None:
        text = self.board.read_text(encoding="utf-8")
        self.board.write_text(text.replace("the planned story · track: full\n",
                                           "the planned story · track: full\n  - a note after the seal\n"),
                              encoding="utf-8")

    def assertCardChanged(self) -> plansealed.Sealed:
        sealed = self.load()
        self.assertEqual([], sealed.invalid)
        self.assertEqual(["card"], sealed.changed)
        verdict = plancheck.classify(sealed, self.projects, "main", state.now(), 14)
        self.assertEqual("changed", verdict["result"])
        self.assertEqual(["plan file card changed after the seal"], verdict["reasons"])
        return sealed

    def test_unchanged_card_stays_fresh(self) -> None:
        self.seal()
        sealed = self.load()
        self.assertEqual(([], []), (sealed.invalid, sealed.changed))
        self.assertEqual("fresh", plancheck.classify(sealed, self.projects, "main", state.now(), 14)["result"])

    def test_card_note_after_seal_is_changed(self) -> None:
        store = sealing.migrate(self)
        self.seal()
        self.assertEqual(([], []), (self.load().invalid, self.load().changed))
        store.update(PLAN, lambda text: cardstore.append_note(text, "noted after the seal", "2026-01-02"))
        self.assertCardChanged()

    def test_migrated_unchanged_card_stays_fresh(self) -> None:
        sealing.migrate(self)
        self.seal()
        sealed = self.load()
        self.assertEqual(([], []), (sealed.invalid, sealed.changed))

    def test_board_md_note_after_seal_is_changed(self) -> None:
        self.seal()
        self.note_on_board_md()
        self.assertCardChanged()

    def test_board_md_unchanged_stays_fresh(self) -> None:
        self.seal()
        self.board.write_text(self.board.read_text(encoding="utf-8").replace("another card", "another one"),
                              encoding="utf-8")
        sealed = self.load()
        self.assertEqual(([], []), (sealed.invalid, sealed.changed))

    def test_card_archived_or_removed_after_seal_is_changed(self) -> None:
        store = sealing.migrate(self)
        self.seal()
        store.archive(PLAN, lambda text: cardstore.set_field(text, "status", "done"))
        self.assertCardChanged()
        store.archive_path(PLAN).unlink()
        self.assertCardChanged()

    def test_board_md_card_removed_after_seal_is_changed(self) -> None:
        self.seal()
        self.board.write_text(self.board.read_text(encoding="utf-8").replace(f"[{PLAN}]", "[ELSE-1]"),
                              encoding="utf-8")
        self.assertCardChanged()

    def test_migration_after_seal_is_changed(self) -> None:
        self.seal()
        sealing.migrate(self)
        self.assertCardChanged()

    def test_malformed_board_md_after_seal_reports_card_changed(self) -> None:
        self.seal()
        self.board.write_text("# Board\n\n## Notes\n- [PLAN-1] x\n", encoding="utf-8")
        self.assertCardChanged()


class ContentOnlySealProblemsTest(SealedPlanCase):
    def test_content_only_seal_problems_skip_git_state_and_keep_plan_refusals(self) -> None:
        self.assertEqual([], self.problems())
        self.push("src/a.py", b"moved\n")
        sealing.sh(self.repo, "git", "fetch", "-q", "origin")
        default = self.problems()
        self.assertTrue(any("run plan-base" in problem for problem in default), default)
        self.assertEqual([], self.problems(content_only=True))
        without_verdict = self.drop_events("threat_model")
        refused = planseal.seal_problems(self.state, PLAN, self.projects, "main", masflow.HANDOFF_KEYS, self.config,
                                         without_verdict, content_only=True)
        self.assertTrue(any("security:threat_model: no event for the logged verdict" in problem for problem in refused),
                        refused)


if __name__ == "__main__":
    unittest.main()
