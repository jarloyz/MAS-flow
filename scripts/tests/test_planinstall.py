"""Planning lane, slice 4: the all-or-nothing installer (AC23, RC11, RC19, RC24)."""
import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import planinstall  # noqa: E402
import planlane  # noqa: E402
import planseal  # noqa: E402
import state  # noqa: E402

PLAN = "STORY-1"
TEMPLATE = Path(__file__).resolve().parents[2] / "templates" / "handoff.md"
SPECS = {"slice-1.md": "# one\n", "slice-2.md": "# dos ñ\n"}
SHA = "a" * 64
COMMIT = "b" * 40


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_event(plan: str = PLAN) -> dict:
    return {"ts": "2026-12-12T10:00:00+00:00", "story": plan, "plan": plan, "agent": "masflow",
            "mode": "plan_promote", "status": "success", "phase": "4", "track": "full",
            "fingerprint_sha256": SHA, "bases": {"mudrais": COMMIT}, "checked_bases": {"mudrais": COMMIT},
            "review": None, "message": "promoted"}


def promoted_handoff(story: str = PLAN) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    return state.update_front_matter(template, {"story": story, "status": "in_progress", "phase": 4})


class InstallCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.idle = TEMPLATE.read_bytes()
        (self.state / "handoff.md").write_bytes(self.idle)
        self.old_events = b'{"mode": "log"}\n'
        (self.state / "events.jsonl").write_bytes(self.old_events)

    def live_bytes(self) -> tuple[bytes, list[tuple[str, bytes]]]:
        slices = self.state / "slices"
        files = [(path.name, path.read_bytes()) for path in sorted(slices.iterdir())] if slices.is_dir() else []
        return (self.state / "handoff.md").read_bytes(), files

    def events_bytes(self) -> bytes | None:
        path = self.state / "events.jsonl"
        return path.read_bytes() if path.exists() else None

    def events(self) -> list[dict]:
        raw = self.events_bytes() or b""
        return [json.loads(line) for line in raw.decode("utf-8").splitlines()]

    def staging_tree(self) -> list[str]:
        root = self.state / ".promote"
        if not os.path.lexists(root):
            return []
        return sorted(str(path.relative_to(root)) for path in root.rglob("*"))

    def assert_untouched(self, live, events) -> None:
        self.assertEqual(live, self.live_bytes())
        self.assertEqual(events, self.events_bytes())

    def promoted_count(self) -> int:
        return sum(1 for item in self.events() if item.get("mode") == "plan_promote")

    # -- hand-written crash states (independent of planinstall's own writers)

    def plant(self, handoff_text: str | None = None, specs: dict | None = None, journal: dict | None = None,
              rename: bool = False, replace: bool = False) -> dict:
        handoff_text = promoted_handoff() if handoff_text is None else handoff_text
        specs = SPECS if specs is None else specs
        staging = self.state / ".promote"
        staging.mkdir()
        (staging / "slices").mkdir()
        (staging / "handoff.md").write_bytes(handoff_text.encode("utf-8"))
        for name, text in specs.items():
            (staging / "slices" / name).write_bytes(text.encode("utf-8"))
        record = {"version": 1, "plan": PLAN, "before_sha256": sha(self.idle),
                  "handoff_sha256": sha(handoff_text.encode("utf-8")),
                  "specs": {name: sha(text.encode("utf-8")) for name, text in specs.items()},
                  "event": make_event()}
        record.update(journal or {})
        (staging / "journal.json").write_text(json.dumps(record), encoding="utf-8")
        if rename:
            os.rename(staging / "slices", self.state / "slices")
        if replace:
            os.replace(staging / "handoff.md", self.state / "handoff.md")
        return record


class InstallTest(InstallCase):
    def test_install_writes_the_handoff_the_slices_and_one_event(self) -> None:
        text = promoted_handoff()
        planinstall.install(self.state, PLAN, text, SPECS, make_event())
        handoff, files = self.live_bytes()
        self.assertEqual(text.encode("utf-8"), handoff)
        self.assertEqual(sorted((name, body.encode("utf-8")) for name, body in SPECS.items()), files)
        self.assertEqual(self.old_events + (json.dumps(make_event(), ensure_ascii=True) + "\n").encode("ascii"),
                         self.events_bytes())
        self.assertEqual([], self.staging_tree())
        self.assertEqual(1, self.promoted_count())

    def test_install_onto_an_existing_empty_slices_directory(self) -> None:
        (self.state / "slices").mkdir()
        planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
        self.assertEqual(sorted(SPECS), [name for name, _ in self.live_bytes()[1]])

    def test_invalid_event_or_spec_name_is_refused_before_staging(self) -> None:
        def with_(**changes) -> dict:
            event = make_event()
            event.update(changes)
            return event

        missing = make_event()
        del missing["review"]
        extra = with_(surprise=1)
        events = {
            "missing key": missing, "extra key": extra, "other mode": with_(mode="log"),
            "other plan": with_(plan="OTHER-1"), "other story": with_(story="OTHER-1"),
            "other agent": with_(agent="guard"), "other status": with_(status="error"),
            "phase 5": with_(phase="5"), "phase int": with_(phase=4),
            "message too long": with_(message="x" * 301), "message not str": with_(message=["x"]),
            "naive ts": with_(ts="2026-12-12T10:00:00"), "ts not str": with_(ts=5), "bad ts": with_(ts="today"),
            "short fingerprint": with_(fingerprint_sha256="abc"), "upper fingerprint": with_(fingerprint_sha256="A" * 64),
            "bases not dict": with_(bases=[COMMIT]), "short base": with_(bases={"mudrais": "abc"}),
            "checked_bases not dict": with_(checked_bases="x"), "short checked base": with_(checked_bases={"m": "abc"}),
            "review str": with_(review="ok"), "unknown track": with_(track="turbo"),
        }
        before = (self.live_bytes(), self.events_bytes())
        for label, event in events.items():
            with self.subTest(event=label):
                with self.assertRaises(ValueError):
                    planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, event)
                self.assert_untouched(*before)
                self.assertEqual([], self.staging_tree())
        for label, specs in {"separator": {"slice-a/b.md": "x"}, "traversal": {"slice-../x.md": "x"},
                             "not slice": {"notes.md": "x"}, "no extension": {"slice-1": "x"},
                             "newline": {"slice-1\n.md": "x"}, "empty": {}}.items():
            with self.subTest(specs=label):
                with self.assertRaises(ValueError):
                    planinstall.install(self.state, PLAN, promoted_handoff(), specs, make_event())
                self.assert_untouched(*before)
                self.assertEqual([], self.staging_tree())
        with self.subTest(handoff="of another story"):
            with self.assertRaises(ValueError):
                planinstall.install(self.state, PLAN, promoted_handoff("OTHER-1"), SPECS, make_event())
            self.assert_untouched(*before)
        with self.subTest(live="a file in live slices"):
            (self.state / "slices").mkdir()
            (self.state / "slices" / "slice-9.md").write_text("busy", encoding="utf-8")
            before = (self.live_bytes(), self.events_bytes())
            with self.assertRaises(ValueError):
                planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
            self.assert_untouched(*before)
            self.assertEqual([], self.staging_tree())
        with self.subTest(live="symlinked live slices"):
            (self.state / "slices" / "slice-9.md").unlink()
            (self.state / "slices").rmdir()
            (self.root / "elsewhere").mkdir()
            (self.state / "slices").symlink_to(self.root / "elsewhere")
            with self.assertRaises(ValueError):
                planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
            self.assertEqual([], list((self.root / "elsewhere").iterdir()))
            (self.state / "slices").unlink()
        with self.subTest(live="symlinked live handoff"):
            target = self.root / "real-handoff.md"
            target.write_bytes(self.idle)
            (self.state / "handoff.md").unlink()
            (self.state / "handoff.md").symlink_to(target)
            with self.assertRaises(ValueError):
                planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
            self.assertEqual(self.idle, target.read_bytes())
            self.assertEqual([], self.staging_tree())

    def test_failure_at_each_step_restores_handoff_and_slices(self) -> None:
        writes = planinstall._write_bytes
        calls = {"count": 0}

        def failing_write(nth: int):
            calls["count"] = 0

            def write(path, data):
                calls["count"] += 1
                if calls["count"] == nth:
                    raise OSError("disk full")
                writes(path, data)
            return write

        def half_line(state_dir, event):
            with (state_dir / "events.jsonl").open("a", encoding="utf-8") as handle:
                handle.write('{"mode": "plan_pro')
            raise OSError("disk full")

        removals = {"count": 0}
        real_remove = planinstall._remove_staging

        def remove_once_failing(*args):
            removals["count"] += 1
            if removals["count"] == 1:
                raise OSError("busy")
            real_remove(*args)

        real_read = planseal.read_regular

        def staged_read(outcome):
            def read(path):
                if ".promote" not in Path(path).parts:
                    return real_read(path)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            return read

        steps = {
            "first staged write": lambda: mock.patch.object(planinstall, "_write_bytes", failing_write(1)),
            "staged slice write": lambda: mock.patch.object(planinstall, "_write_bytes", failing_write(3)),
            "journal write": lambda: mock.patch.object(planinstall, "_write_bytes", failing_write(4)),
            "re-read": lambda: mock.patch.object(planseal, "read_regular", staged_read(OSError("gone"))),
            "re-read mismatch": lambda: mock.patch.object(planseal, "read_regular", staged_read(b"other")),
            "os.rename": lambda: mock.patch.object(os, "rename", side_effect=OSError("denied")),
            "os.replace": lambda: mock.patch.object(os, "replace", side_effect=OSError("denied")),
            "append_event": lambda: mock.patch.object(planlane, "append_event", side_effect=OSError("denied")),
            "append_event half line": lambda: mock.patch.object(planlane, "append_event", half_line),
            "staging removal": lambda: mock.patch.object(planinstall, "_remove_staging", remove_once_failing),
        }
        for slices_state in ("absent", "empty"):
            for events_state in ("with events", "no events"):
                for label, patcher in steps.items():
                    with self.subTest(step=label, slices=slices_state, events=events_state):
                        removals["count"] = 0
                        slices = self.state / "slices"
                        if slices_state == "empty":
                            slices.mkdir(exist_ok=True)
                        events = self.state / "events.jsonl"
                        if events_state == "no events":
                            events.unlink(missing_ok=True)
                        else:
                            events.write_bytes(self.old_events)
                        before = (self.live_bytes(), self.events_bytes())
                        with patcher(), self.assertRaises((OSError, RuntimeError)):
                            planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
                        self.assert_untouched(*before)
                        self.assertEqual([], self.staging_tree())
                        self.assertFalse((self.state / "handoff.md.restore").exists())
                        self.assertTrue(slices.is_dir() == (slices_state == "empty"))

    def test_failure_leaves_no_temporary_restore_file_and_a_later_install_works(self) -> None:
        with mock.patch.object(planlane, "append_event", side_effect=OSError("denied")):
            with self.assertRaises(OSError):
                planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
        planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
        self.assertEqual(1, self.promoted_count())


class RecoverTest(InstallCase):
    def test_no_staging_is_nothing_to_recover(self) -> None:
        self.assertIsNone(planinstall.recover(self.state, []))

    def test_leftover_journal_rolls_back_or_forward(self) -> None:
        new = promoted_handoff().encode("utf-8")
        with self.subTest(crash="after staging"):
            self.plant()
            before = self.live_bytes()
            self.assertEqual("rolled back", planinstall.recover(self.state, self.events()))
            self.assertEqual(before, self.live_bytes())
            self.assertEqual((self.idle, []), self.live_bytes())
            self.assertEqual([], self.staging_tree())
            self.assertEqual(self.old_events, self.events_bytes())
            self.assertIsNone(planinstall.recover(self.state, self.events()))
        with self.subTest(crash="after the slices rename"):
            self.plant(rename=True)
            self.assertEqual("rolled back", planinstall.recover(self.state, self.events()))
            self.assertEqual((self.idle, []), self.live_bytes())
            self.assertEqual([], self.staging_tree())
            self.assertEqual(self.old_events, self.events_bytes())
        with self.subTest(crash="after the handoff replace"):
            self.plant(rename=True, replace=True)
            self.assertEqual("rolled forward", planinstall.recover(self.state, self.events()))
            handoff, files = self.live_bytes()
            self.assertEqual(new, handoff)
            self.assertEqual(sorted((n, b.encode("utf-8")) for n, b in SPECS.items()), files)
            self.assertEqual([], self.staging_tree())
            self.assertEqual(1, self.promoted_count())
            self.assertIsNone(planinstall.recover(self.state, self.events()))
            self.assertEqual(1, self.promoted_count())
        with self.subTest(crash="after the event append"):
            staging = self.state / ".promote"
            staging.mkdir()
            record = {"version": 1, "plan": PLAN, "before_sha256": sha(self.idle), "handoff_sha256": sha(new),
                      "specs": {n: sha(b.encode("utf-8")) for n, b in SPECS.items()}, "event": make_event()}
            (staging / "journal.json").write_text(json.dumps(record), encoding="utf-8")
            before = (self.live_bytes(), self.events_bytes())
            self.assertEqual("rolled forward", planinstall.recover(self.state, self.events()))
            self.assert_untouched(*before)
            self.assertEqual(1, self.promoted_count())
            self.assertEqual([], self.staging_tree())

    def test_roll_forward_cuts_back_a_failed_append(self) -> None:
        self.plant(rename=True, replace=True)

        def half_line(state_dir, event):
            with (state_dir / "events.jsonl").open("a", encoding="utf-8") as handle:
                handle.write('{"mode"')
            raise OSError("disk full")

        with mock.patch.object(planlane, "append_event", half_line), self.assertRaises(OSError):
            planinstall.recover(self.state, self.events())
        self.assertEqual(self.old_events, self.events_bytes())
        self.assertEqual("rolled forward", planinstall.recover(self.state, self.events()))

    def test_planted_journal_cannot_remove_foreign_slices_or_append_a_foreign_event(self) -> None:
        def event_with(**changes):
            event = make_event()
            event.update(changes)
            return event

        extra_event = make_event()
        extra_event["surprise"] = 1
        missing_event = make_event()
        del missing_event["message"]
        specs_ok = {name: sha(text.encode("utf-8")) for name, text in SPECS.items()}
        cases = {
            "an event of another plan": {"journal": {"event": event_with(plan="OTHER-1")}, "rename": True},
            "an event of another story": {"journal": {"event": event_with(story="OTHER-1")}, "rename": True},
            "an event with an extra key": {"journal": {"event": extra_event}, "rename": True},
            "an event with a missing key": {"journal": {"event": missing_event}, "rename": True},
            "an event with another mode": {"journal": {"event": event_with(mode="log")}, "rename": True},
            "an event with phase 5": {"journal": {"event": event_with(phase="5")}, "rename": True},
            "an event with a long message": {"journal": {"event": event_with(message="x" * 301)}, "rename": True},
            "an event with a naive ts": {"journal": {"event": event_with(ts="2026-12-12T10:00:00")},
                                         "rename": True},
            "an event with short bases": {"journal": {"event": event_with(bases={"a": "abc"})}, "rename": True},
            "an event with short checked bases": {"journal": {"event": event_with(checked_bases={"a": "abc"})},
                                                  "rename": True},
            "an event with a str review": {"journal": {"event": event_with(review="ok")}, "rename": True},
            "an event with a bad fingerprint": {"journal": {"event": event_with(fingerprint_sha256="x")},
                                                "rename": True},
            "a journal with an extra key": {"journal": {"extra": 1}, "rename": True},
            "a journal with a bad version": {"journal": {"version": 2}, "rename": True},
            "a journal with a bad sha": {"journal": {"before_sha256": "zz"}, "rename": True},
            "a journal with a bad handoff sha": {"journal": {"handoff_sha256": "A" * 64}, "rename": True},
            "a journal with an invalid plan": {"journal": {"plan": "../x"}, "rename": True},
            "a journal with a spec name holding a separator": {"journal": {"specs": {"slice-a/b.md": SHA}},
                                                              "rename": True},
            "a journal with a traversal spec name": {"journal": {"specs": {"slice-../../x.md": SHA}},
                                                    "rename": True},
            "a journal with no specs": {"journal": {"specs": {}}, "rename": True},
            "one spec sha differs": {"journal": {"specs": {**specs_ok, "slice-1.md": SHA}}, "rename": True},
            "a busy live story whose slices equal the planted specs": {"busy": True},
            "roll forward on a handoff of another story": {"handoff_text": promoted_handoff("OTHER-1"),
                                                           "rename": True, "replace": True},
            "roll forward with the staged slices still there": {"replace": True},
            "a journal that is a list": {"raw_journal": "[]"},
            "a journal that is not JSON": {"raw_journal": "{"},
            "a journal that is not UTF-8": {"raw_journal": b"\xff\xfe"},
        }
        for label, options in cases.items():
            with self.subTest(case=label):
                self.setUp()
                options = dict(options)
                busy = options.pop("busy", False)
                raw = options.pop("raw_journal", None)
                self.plant(rename=options.pop("rename", False) or busy, **options)
                if busy:
                    (self.state / "handoff.md").write_text(promoted_handoff("LIVE-1"), encoding="utf-8")
                if raw is not None:
                    data = raw if isinstance(raw, bytes) else raw.encode("utf-8")
                    (self.state / ".promote" / "journal.json").write_bytes(data)
                before = (self.live_bytes(), self.events_bytes(), self.staging_tree())
                with self.assertRaises(ValueError) as caught:
                    planinstall.recover(self.state, [])
                self.assertIn(".promote", str(caught.exception))
                self.assertEqual(before, (self.live_bytes(), self.events_bytes(), self.staging_tree()))

        with self.subTest(case="a foreign file in live slices"):
            self.setUp()
            self.plant(rename=True)
            (self.state / "slices" / "slice-9.md").write_text("mine", encoding="utf-8")
            before = (self.live_bytes(), self.events_bytes(), self.staging_tree())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assertEqual(before, (self.live_bytes(), self.events_bytes(), self.staging_tree()))
        with self.subTest(case="a symlinked live slices directory"):
            self.setUp()
            self.plant()
            foreign = self.root / "foreign"
            foreign.mkdir()
            for name, text in SPECS.items():
                (foreign / name).write_text(text, encoding="utf-8")
            os.rename(self.state / ".promote" / "slices", self.root / "moved")
            (self.state / "slices").symlink_to(foreign)
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assertEqual(sorted(SPECS), sorted(path.name for path in foreign.iterdir()))
        with self.subTest(case="a live handoff that is neither before nor after"):
            self.setUp()
            self.plant(rename=True)
            (self.state / "handoff.md").write_text(promoted_handoff() + "\nlog\n", encoding="utf-8")
            before = (self.live_bytes(), self.staging_tree())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assertEqual(before, (self.live_bytes(), self.staging_tree()))
        with self.subTest(case="a before handoff that is not idle"):
            self.setUp()
            busy = promoted_handoff("LIVE-1").encode("utf-8")
            self.plant(rename=True, journal={"before_sha256": sha(busy)})
            (self.state / "handoff.md").write_bytes(busy)
            before = (self.live_bytes(), self.staging_tree())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assertEqual(before, (self.live_bytes(), self.staging_tree()))
        with self.subTest(case="a before handoff with no story but a busy status"):
            self.setUp()
            busy = self.idle.replace(b"status: idle", b"status: awaiting_human", 1)
            self.assertNotEqual(busy, self.idle)
            self.plant(rename=True, journal={"before_sha256": sha(busy)})
            (self.state / "handoff.md").write_bytes(busy)
            before = (self.live_bytes(), self.staging_tree())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assertEqual(before, (self.live_bytes(), self.staging_tree()))
        with self.subTest(case="an idle handoff with a duplicated story key"):
            self.setUp()
            duplicated = self.idle.replace(b"story: null\n", b"story: null\nstory: X\n", 1)
            self.plant(rename=True, journal={"before_sha256": sha(duplicated)})
            (self.state / "handoff.md").write_bytes(duplicated)
            before = (self.live_bytes(), self.staging_tree())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assertEqual(before, (self.live_bytes(), self.staging_tree()))

    def test_symlinked_or_existing_staging_is_refused(self) -> None:
        with self.subTest(case="install on an existing directory"):
            (self.state / ".promote").mkdir()
            before = (self.live_bytes(), self.events_bytes())
            with self.assertRaises(ValueError):
                planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
            self.assert_untouched(*before)
            self.assertEqual([], self.staging_tree())
            (self.state / ".promote").rmdir()
        with self.subTest(case="install on a symlink"):
            target = self.root / "target"
            target.mkdir()
            (self.state / ".promote").symlink_to(target)
            with self.assertRaises(ValueError):
                planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
            self.assertEqual([], list(target.iterdir()))
            self.assertTrue((self.state / ".promote").is_symlink())
            (self.state / ".promote").unlink()
        with self.subTest(case="install on a dangling symlink"):
            (self.state / ".promote").symlink_to(self.root / "nowhere")
            with self.assertRaises(ValueError):
                planinstall.install(self.state, PLAN, promoted_handoff(), SPECS, make_event())
            self.assertFalse((self.root / "nowhere").exists())
            (self.state / ".promote").unlink()
        with self.subTest(case="recover on a symlinked directory"):
            self.setUp()
            self.plant()
            os.rename(self.state / ".promote", self.root / "real-staging")
            (self.state / ".promote").symlink_to(self.root / "real-staging")
            before = (self.live_bytes(), self.events_bytes())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assert_untouched(*before)
            self.assertTrue((self.root / "real-staging" / "journal.json").is_file())
        with self.subTest(case="recover on a symlinked journal"):
            self.setUp()
            self.plant()
            journal = self.state / ".promote" / "journal.json"
            os.rename(journal, self.root / "journal.json")
            journal.symlink_to(self.root / "journal.json")
            before = (self.live_bytes(), self.events_bytes())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assert_untouched(*before)
            self.assertTrue(journal.is_symlink())
        with self.subTest(case="recover on a symlinked staged handoff"):
            self.setUp()
            self.plant()
            staged = self.state / ".promote" / "handoff.md"
            os.rename(staged, self.root / "handoff.md")
            staged.symlink_to(self.root / "handoff.md")
            before = (self.live_bytes(), self.events_bytes())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assert_untouched(*before)
            self.assertTrue(staged.is_symlink())
        with self.subTest(case="recover on a symlinked staged spec"):
            self.setUp()
            self.plant()
            staged = self.state / ".promote" / "slices" / "slice-1.md"
            os.rename(staged, self.root / "slice-1.md")
            staged.symlink_to(self.root / "slice-1.md")
            before = (self.live_bytes(), self.events_bytes())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assert_untouched(*before)
        with self.subTest(case="recover on an unknown entry"):
            self.setUp()
            self.plant()
            (self.state / ".promote" / "notes.txt").write_text("x", encoding="utf-8")
            before = (self.live_bytes(), self.events_bytes(), self.staging_tree())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assertEqual(before, (self.live_bytes(), self.events_bytes(), self.staging_tree()))
        with self.subTest(case="recover on a staging that is a file"):
            self.setUp()
            (self.state / ".promote").write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assertEqual("x", (self.state / ".promote").read_text(encoding="utf-8"))
        with self.subTest(case="staged spec that differs from the journal"):
            self.setUp()
            self.plant()
            (self.state / ".promote" / "slices" / "slice-1.md").write_text("tampered", encoding="utf-8")
            before = (self.live_bytes(), self.events_bytes(), self.staging_tree())
            with self.assertRaises(ValueError):
                planinstall.recover(self.state, [])
            self.assertEqual(before, (self.live_bytes(), self.events_bytes(), self.staging_tree()))


class EventProblemTest(unittest.TestCase):
    def test_the_exact_event_passes_and_a_non_dict_does_not(self) -> None:
        self.assertIsNone(planinstall.event_problem(make_event(), PLAN))
        self.assertIsNotNone(planinstall.event_problem([make_event()], PLAN))
        self.assertIsNotNone(planinstall.event_problem(make_event("../x"), "../x"))
        event = copy.deepcopy(make_event())
        event["review"] = {"verdict": "ok"}
        self.assertIsNone(planinstall.event_problem(event, PLAN))
        self.assertEqual(frozenset(make_event()), planinstall.EVENT_KEYS)


if __name__ == "__main__":
    unittest.main()
