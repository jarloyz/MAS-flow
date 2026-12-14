from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import board  # noqa: E402
import boardview  # noqa: E402
import cardfields  # noqa: E402
import hygiene  # noqa: E402
import intakeapply  # noqa: E402

PHASES = ["now", "next", "later"]
EVIDENCE = "move to done, shipped in abc1234"
RLO = chr(0x202E)


def snapshot(root: Path) -> dict:
    result: dict[str, bytes | None] = {}
    for current, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(current) / name
            rel = str(path.relative_to(root))
            result[rel] = path.read_bytes() if path.is_file() and not path.is_symlink() else None
    return result


def card_text(card_id: str, status: str = "ready", title: str = "T", body: str = "", **fields: str) -> str:
    lines = ["---", f"id: {card_id}", f"title: {title}", f"status: {status}"]
    lines += [f"{key}: {value}" for key, value in fields.items()]
    return "\n".join(lines) + "\n---\n" + body


class Confirm:
    """A stub `confirm` that records what it was asked."""

    def __init__(self, answer: bool = True, hook=None) -> None:
        self.answer = answer
        self.hook = hook
        self.calls: list[tuple[str, str]] = []

    def __call__(self, typed: str, question: str) -> bool:
        self.calls.append((typed, question))
        if self.hook:
            self.hook()
        return self.answer


class WriteCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.cards = self.state / "cards"
        self.cards.mkdir(parents=True)
        (self.cards / "view.json").write_text('{"version": 1, "preamble": ["# Board"], "sections": {}}', encoding="utf-8")
        (self.state / "events.jsonl").write_text("", encoding="utf-8")
        self.path = self.root / "proposal.json"

    def add(self, card_id: str, **kwargs) -> None:
        (self.cards / f"{card_id}.md").write_text(card_text(card_id, **kwargs), encoding="utf-8")

    def propose(self, **sections) -> None:
        self.path.write_text(json.dumps({"version": 1, **sections}), encoding="utf-8")

    def dry(self) -> dict:
        return intakeapply.run(self.state, self.path, PHASES)

    def apply(self, confirm: Confirm | None = None, approve: str | None = None) -> dict:
        digest = approve if approve is not None else self.dry()["data"]["digest"]
        return intakeapply.run(self.state, self.path, PHASES, approve=digest, confirm=confirm)

    def events(self) -> list[dict]:
        text = (self.state / "events.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def seed(self) -> None:
        self.add("A", title="Alpha", body="  - 2026-01-01 first note\n")
        self.add("B", title="Beta")
        self.add("C", title="Gamma", body=f"Work: {EVIDENCE}\n")
        self.add("D", title="Delta")


class ApplyTest(WriteCase):
    def full_proposal(self) -> None:
        self.seed()
        self.propose(cards=[{"id": "A", "phase": "now", "prio": 3}], merges=[{"card": "B", "into": "A"}],
                     closes=[{"card": "C", "evidence": EVIDENCE}])

    def test_apply_writes_fields_notes_closes(self):
        self.full_proposal()
        result = self.apply(Confirm())
        self.assertEqual(result["status"], "success", result["summary"])
        text = (self.cards / "A.md").read_text(encoding="utf-8")
        self.assertIn("phase: now", text)
        self.assertIn("prio: 3", text)
        self.assertIn(f"classified: {date.today().isoformat()}", text)
        self.assertFalse((self.cards / "C.md").exists())
        self.assertIn(f"closed: {EVIDENCE}", (self.cards / "archive" / "C.md").read_text(encoding="utf-8"))
        self.assertEqual(result["data"]["applied"]["closed"], ["B", "C"])

    def test_apply_regenerates_view_and_one_event(self):
        self.full_proposal()
        result = self.apply(Confirm())
        self.assertEqual(result["status"], "success")
        self.assertEqual((self.state / "board.md").read_text(encoding="utf-8"), boardview.expected(self.state))
        raw = (self.state / "events.jsonl").read_text(encoding="utf-8")
        self.assertEqual(len(raw.splitlines()), 1)
        raw.encode("ascii")
        event = self.events()[0]
        self.assertEqual(sorted(event), sorted(["ts", "story", "agent", "mode", "status", "outcome", "digest", "cards",
                                                "fields", "notes", "closed", "message"]))
        self.assertEqual((event["agent"], event["mode"], event["outcome"], event["status"]),
                         ("masflow", "intake_apply", "applied", "success"))
        self.assertEqual(event["digest"], result["data"]["digest"])
        self.assertEqual(event["cards"], ["A", "B", "C"])
        self.assertEqual(event["closed"], ["B", "C"])
        self.assertEqual((event["fields"], event["notes"]), (3, 1))
        self.assertEqual(event["message"], "intake_apply: applied")

    def test_merge_writes_absorbe_note(self):
        self.full_proposal()
        self.apply(Confirm())
        self.assertIn(intakeapply.MERGE_NOTE.format(card="B"), (self.cards / "A.md").read_text(encoding="utf-8"))
        self.assertIn("closed: merged into A", (self.cards / "archive" / "B.md").read_text(encoding="utf-8"))

    def test_no_card_text_lost(self):
        self.full_proposal()
        before = {name: (self.cards / name).read_text(encoding="utf-8").splitlines()
                  for name in ("A.md", "B.md", "C.md")}
        self.apply(Confirm())
        for name, lines in before.items():
            now = [path for path in (self.cards / name, self.cards / "archive" / name) if path.exists()]
            self.assertEqual(len(now), 1, name)
            kept = now[0].read_text(encoding="utf-8")
            for line in lines:
                if line.startswith(("status:", "phase:", "prio:")):
                    continue
                self.assertIn(line, kept, f"{name}: {line}")

    def test_overwrite_appends_old_value_note(self):
        self.add("A", phase="later")
        self.propose(cards=[{"id": "A", "phase": "now"}])
        self.assertEqual(self.apply(Confirm())["status"], "success")
        text = (self.cards / "A.md").read_text(encoding="utf-8")
        self.assertIn("phase: now", text)
        self.assertIn("classified: phase later -> now", text)

    def test_no_board_text_loss_finding(self):
        self.full_proposal()
        before = hygiene.build_snapshot(self.state, boardview.expected(self.state))
        self.apply(Confirm())
        after = hygiene.build_snapshot(self.state, (self.state / "board.md").read_text(encoding="utf-8"))
        self.assertEqual(hygiene.text_loss(before, after), [])

    def test_debt_is_reported_not_written(self):
        self.add("A")
        self.propose(debt=[{"card": "A", "cap": "CAP-CARDS-01", "reason": "later"}])
        before = snapshot(self.cards)
        result = self.apply(Confirm())
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data"]["debt"], [{"card": "A", "cap": "CAP-CARDS-01", "reason": "later"}])
        self.assertEqual(snapshot(self.cards), before)
        self.assertEqual(self.events(), [])


class RefusalWritesNothingTest(WriteCase):
    def assertUntouched(self, before: dict) -> None:
        self.assertEqual(snapshot(self.state), before)
        self.assertFalse((self.cards / ".lock").exists())

    def setUp(self) -> None:
        super().setUp()
        self.seed()
        self.propose(cards=[{"id": "A", "phase": "now"}], closes=[{"card": "C", "evidence": EVIDENCE}])
        self.before = snapshot(self.state)

    def test_no_confirm_writes_nothing(self):
        result = self.apply(None)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("terminal", result["summary"])
        self.assertUntouched(self.before)

    def test_wrong_typed_text_writes_nothing(self):
        stub = Confirm(False)
        result = self.apply(stub)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(stub.calls[0][0], f"APPLY {result['data']['digest']}")
        self.assertUntouched(self.before)

    def test_wrong_digest_writes_nothing(self):
        stub = Confirm()
        result = self.apply(stub, approve="0" * 16)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(stub.calls, [])
        self.assertUntouched(self.before)

    def test_invalid_proposal_never_asks(self):
        self.propose(cards=[{"id": "NOPE"}])
        before = snapshot(self.state)
        stub = Confirm()
        result = intakeapply.run(self.state, self.path, PHASES, approve="x", confirm=stub)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("problems", result["data"])
        self.assertEqual(stub.calls, [])
        self.assertEqual(snapshot(self.state), before)

    def test_confirm_question_shows_every_change(self):
        self.add("M", title="Merge target")
        self.add("N", title="Merge source")
        self.propose(cards=[{"id": "A", "phase": "now", "prio": 2}], merges=[{"card": "N", "into": "M"}],
                     closes=[{"card": "C", "evidence": EVIDENCE}],
                     debt=[{"card": "D", "cap": "CAP-CARDS-01", "reason": "park it"}], order=["A", "B"])
        stub = Confirm(False)
        self.apply(stub)
        typed, question = stub.calls[0]
        plan_text = question.split("\n", 1)[1]
        shown = json.loads(plan_text)
        data = self.dry()["data"]
        self.assertEqual(shown, data)
        for needle in ("phase", "now", "prio", "absorbe N", "evidence", EVIDENCE, "park it", "CAP-CARDS-01",
                       data["digest"], str(self.path.absolute())):
            self.assertIn(needle, question)
        self.assertEqual(typed, f"APPLY {data['digest']}")

    def test_confirm_text_is_ascii_escaped(self):
        self.add("E", title=f"Evil {RLO}title")
        self.add("M", title=f"Target {RLO}end")
        self.add("C", title=f"Gamma {RLO}done " + "z" * 100, body=f"Work: {EVIDENCE}\n")
        self.propose(cards=[{"id": "A", "phase": "now", "group": f"g{RLO}x"}],
                     merges=[{"card": "E", "into": "M"}], closes=[{"card": "C", "evidence": EVIDENCE}])
        stub = Confirm(False)
        result = self.apply(stub)
        self.assertEqual(result["status"], "rejected", result["summary"])
        question = stub.calls[0][1]
        self.assertNotIn(RLO, question)
        question.encode("ascii")
        self.assertIn("Evil \\u202etitle", question)
        self.assertIn("Target \\u202eend", question)
        self.assertIn("Gamma \\u202edone", question)
        self.assertNotIn("z" * 80, question)
        self.assertEqual(result["data"].get("problems"), None)

    def test_retitled_card_during_confirm_writes_nothing(self):
        self.add("C", title="Gamma", body=f"Work: {EVIDENCE}\n")
        self.propose(closes=[{"card": "C", "evidence": EVIDENCE}])
        before_title = "Gamma changed"
        result = self.apply(Confirm(True, hook=lambda: self.add("C", title=before_title, body=f"Work: {EVIDENCE}\n")))
        self.assertEqual(result["status"], "rejected")
        self.assertTrue((self.cards / "C.md").exists())

    def test_view_unreadable_writes_nothing(self):
        before = snapshot(self.state)
        with mock.patch.object(boardview, "expected", side_effect=ValueError("bad view")):
            result = self.apply(Confirm())
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(snapshot(self.state), before)

    def test_stale_classified_value_is_kept_in_a_note(self):
        self.add("Z", phase="later", classified="2020-01-01")
        self.propose(cards=[{"id": "Z", "phase": "now"}])
        self.assertEqual(self.apply(Confirm())["status"], "success")
        text = (self.cards / "Z.md").read_text(encoding="utf-8")
        self.assertIn("classified: classified 2020-01-01 ->", text)

    def test_store_changed_during_confirm_writes_nothing(self):
        def change() -> None:
            self.add("A", title="Alpha changed", phase="later")
        stub = Confirm(True, hook=change)
        result = self.apply(stub)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(len(stub.calls), 1)
        self.assertFalse((self.cards / "archive").exists())
        self.assertEqual(self.events(), [])
        self.assertNotIn("phase: now", (self.cards / "A.md").read_text(encoding="utf-8"))

    def test_replan_with_problems_blocks_the_write(self):
        def change() -> None:
            (self.cards / "C.md").unlink()
        result = self.apply(Confirm(True, hook=change))
        self.assertEqual(result["status"], "rejected")
        self.assertIn("problems", result["data"])
        self.assertNotIn("phase: now", (self.cards / "A.md").read_text(encoding="utf-8"))
        self.assertEqual(self.events(), [])

    def test_proposal_swapped_during_confirm_uses_confirmed_bytes(self):
        def swap() -> None:
            self.propose(cards=[{"id": "D", "phase": "later"}])
        result = self.apply(Confirm(True, hook=swap))
        self.assertEqual(result["status"], "success", result["summary"])
        self.assertIn("phase: now", (self.cards / "A.md").read_text(encoding="utf-8"))
        self.assertNotIn("phase", (self.cards / "D.md").read_text(encoding="utf-8"))

    def test_event_log_symlink_writes_nothing(self):
        log = self.state / "events.jsonl"
        log.unlink()
        os.symlink(self.root / "elsewhere.jsonl", log)
        before = snapshot(self.state)
        result = self.apply(Confirm())
        self.assertEqual(result["status"], "error")
        self.assertEqual(snapshot(self.state), before)
        self.assertFalse((self.cards / "archive").exists())


class MergeCascadeTest(WriteCase):
    def build(self) -> None:
        self.add("A", status="inbox", closes="X")
        self.add("X", status="in_progress")
        self.add("B")

    def test_merge_never_closes_more_than_its_own_card(self):
        self.build()
        self.propose(merges=[{"card": "A", "into": "B"}])
        before = snapshot(self.state)
        result = self.dry()
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(snapshot(self.state), before)
        stub = Confirm()
        applied = intakeapply.run(self.state, self.path, PHASES, approve="0" * 16, confirm=stub)
        self.assertEqual(applied["status"], "rejected")
        self.assertEqual(stub.calls, [])
        self.assertEqual(snapshot(self.state), before)

    def test_closes_added_during_confirm_closes_nothing(self):
        self.add("A", status="inbox")
        self.add("X", status="in_progress")
        self.add("B")
        self.propose(merges=[{"card": "A", "into": "B"}])

        def gain_closes() -> None:
            self.add("A", status="inbox", closes="X")

        result = self.apply(Confirm(hook=gain_closes))
        self.assertEqual(result["status"], "rejected")
        self.assertTrue((self.cards / "X.md").exists())
        self.assertTrue((self.cards / "A.md").exists())
        self.assertFalse((self.cards / "archive").exists())

    def test_guarded_close_refuses_card_with_closes_field(self):
        self.build()
        store = intakeapply.CardStore(self.cards)
        result = intakeapply._guarded_close(store, "A", "2026-01-01", "merged into B")
        self.assertEqual(result["status"], "needs_human")
        self.assertTrue((self.cards / "X.md").exists())
        self.assertTrue((self.cards / "A.md").exists())


class MidwayTest(WriteCase):
    def test_midway_failure_needs_human_partial_event(self):
        self.seed()
        self.propose(cards=[{"id": "A", "phase": "now"}], closes=[{"card": "C", "evidence": EVIDENCE}])
        refused = board.envelope("rejected", "refused for the test")
        with mock.patch.object(board, "close", return_value=refused):
            result = self.apply(Confirm())
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(result["data"]["outcome"], "partial")
        self.assertEqual(result["data"]["pending"], ["close C"])
        self.assertIn("phase: now", (self.cards / "A.md").read_text(encoding="utf-8"))
        self.assertTrue((self.cards / "C.md").exists())
        event = self.events()[0]
        self.assertEqual((event["outcome"], event["status"], event["closed"]), ("partial", "needs_human", []))
        self.assertEqual(event["message"], "intake_apply: partial")

    def test_event_failure_is_warning_not_undo(self):
        self.seed()
        self.propose(cards=[{"id": "A", "phase": "now"}])
        with mock.patch.object(intakeapply.state, "append_ascii_event", side_effect=OSError("disk")):
            result = self.apply(Confirm())
        self.assertEqual(result["status"], "warnings")
        self.assertIn("phase: now", (self.cards / "A.md").read_text(encoding="utf-8"))


class ProbeTest(unittest.TestCase):
    def test_probe_absorbe_note_is_not_closing(self):
        note = intakeapply.MERGE_NOTE.format(card="X")
        self.assertEqual(note, "absorbe X")
        self.assertIsNone(cardfields.closing_word(note))
        self.assertIsNone(cardfields.done_marker(note))


if __name__ == "__main__":
    unittest.main()
