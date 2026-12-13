from __future__ import annotations

import argparse
import io
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import board  # noqa: E402
import boardcli  # noqa: E402
import cardindex  # noqa: E402
import cardstore  # noqa: E402
import hygiene  # noqa: E402
import state  # noqa: E402
from tests.test_pipeline import CliCase  # noqa: E402


class BoardCliTest(CliCase):
    @property
    def state(self) -> Path:
        return self.root / ".masflow"

    def tree(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.state)): p.read_bytes() if p.is_file() else b""
                for p in sorted(self.state.rglob("*"))}

    def envelope(self, *args: str, expect: int = 0) -> dict:
        code, output = self.run_cli("board", *args)
        self.assertEqual(code, expect, output)
        return json.loads(output)

    def test_add_then_query(self):
        result = self.envelope("add", "C-1", "--title", "First card", "--cap", "CAP-X-01", "--track", "fast")
        self.assertEqual(result["status"], "success")
        self.envelope("add", "C-2", "--title", "Other", "--cap", "CAP-Y-01")
        found = self.envelope("query", "--cap", "CAP-X-01", "--fields", "id,track,,")
        self.assertEqual(found["data"]["cards"], [{"id": "C-1", "track": "fast"}])

    def test_refusal_exit_code_and_no_write(self):
        self.envelope("add", "C-1", "--title", "First")
        before = self.tree()
        result = self.envelope("add", "C-1", "--title", "Again", expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.tree(), before)

    def test_note_set_move_close_round_trip(self):
        self.envelope("add", "C-1", "--title", "First")
        self.envelope("note", "C-1", "a remark")
        self.envelope("set", "C-1", "owner=ana")
        self.envelope("move", "C-1", "ready")
        shown = self.envelope("query", "--notes", "--fields", "id,status,owner")["data"]["cards"][0]
        self.assertEqual((shown["status"], shown["owner"]), ("ready", "ana"))
        self.assertTrue(any("a remark" in line for line in shown["notes"]))
        self.envelope("close", "C-1")
        self.assertEqual(self.envelope("query")["data"]["cards"], [])
        self.assertEqual(len(self.envelope("query", "--status", "all")["data"]["cards"]), 1)

    def test_render_prints_view(self):
        self.envelope("add", "C-1", "--title", "First card", "--status", "ready")
        code, output = self.run_cli("board", "render")
        self.assertEqual(code, 0)
        self.assertIn("## Ready", output)
        self.assertIn("- [C-1] First card", output)

    def test_render_refuses_live_board_md(self):
        live = self.state / "board.md"
        before = live.read_bytes()
        result = self.envelope("render", "--out", str(live), expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(live.read_bytes(), before)

    def test_render_out_refuses_existing_file(self):
        existing = self.root / "view.md"
        existing.write_text("mine\n", encoding="utf-8")
        result = self.envelope("render", "--out", str(existing), expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(existing.read_text(encoding="utf-8"), "mine\n")
        fresh = self.root / "fresh.md"
        self.assertEqual(self.envelope("render", "--out", str(fresh))["status"], "success")
        self.assertTrue(fresh.is_file())

    def test_render_dir_creates_nothing(self):
        self.assertFalse((self.state / "cards").exists())
        before = self.tree()
        code, output = self.run_cli("board", "render")
        self.assertEqual(code, 0, output)
        self.envelope("query")
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.state / "cards").exists())

    def test_migrate_check_only_on_init_board(self):
        before = self.tree()
        result = self.envelope("migrate")
        self.assertEqual(result["status"], "success")
        self.assertEqual((result["data"]["uncontained"], result["data"]["text_loss"]), ([], []))
        self.assertEqual(self.tree(), before)

    def test_migrate_target_then_render_dir(self):
        target = self.root / "cards-out"
        result = self.envelope("migrate", "--target", str(target))
        self.assertEqual(result["status"], "success")
        code, output = self.run_cli("board", "render", "--dir", str(target))
        self.assertEqual(code, 0, output)
        board_text = (self.state / "board.md").read_text(encoding="utf-8")
        earlier = {"cards": hygiene.board_texts(board_text), "archive": hygiene.archive_units(self.state)}
        current = {"cards": hygiene.board_texts(output), "archive": {}}
        self.assertEqual(hygiene.text_loss(earlier, current), [])
        self.assertFalse((self.state / "cards").exists())

    # ------------------------------------------------------------------ slice 4: closes, evidence, followup

    def events_bytes(self) -> bytes:
        path = self.state / "events.jsonl"
        return path.read_bytes() if path.exists() else b""

    def test_add_with_closes_cli(self):
        self.envelope("add", "X", "--title", "Old")
        self.envelope("add", "S", "--title", "T", "--closes", "X")
        cards = self.envelope("query", "--fields", "id,closes")["data"]["cards"]
        self.assertIn({"id": "S", "closes": "X"}, cards)

    def test_closes_set_then_render(self):
        self.envelope("add", "X", "--title", "Old")
        self.envelope("add", "S", "--title", "T")
        self.envelope("set", "S", "closes=X")
        code, output = self.run_cli("board", "render")
        self.assertEqual(code, 0, output)
        line = next(item for item in output.splitlines() if "[S]" in item)
        self.assertIn("· closes: X", line)

    def test_set_unknown_closes_refused_cli(self):
        self.envelope("add", "S", "--title", "T")
        before = self.tree()
        result = self.envelope("set", "S", "closes=NOPE", expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.tree(), before)

    def test_closes_survives_migrate_target(self):
        with (self.state / "board.md").open("a", encoding="utf-8") as handle:
            handle.write("- [S2] T · track: fast · closes: C-9\n")
        out = self.root / "out"
        self.assertEqual(self.envelope("migrate", "--target", str(out))["status"], "success")
        code, output = self.run_cli("board", "render", "--dir", str(out))
        self.assertEqual(code, 0, output)
        self.assertIn("closes: C-9", output)

    def test_close_evidence_round_trip(self):
        self.envelope("add", "X", "--title", "Old")
        self.envelope("add", "S", "--title", "T", "--closes", "X")
        self.assertEqual(self.envelope("close", "S", expect=2)["status"], "rejected")
        self.assertEqual(self.envelope("close", "S", "--evidence", "tests green")["status"], "success")
        done = {card["id"] for card in self.envelope("query", "--status", "done")["data"]["cards"]}
        self.assertEqual(done, {"S", "X"})

    def test_followup_twice_one_card(self):
        self.envelope("followup", "ST-1", "first", "--sev", "med", "--cap", "CAP-A-01")
        self.envelope("followup", "ST-1", "second", "--sev", "med", "--cap", "CAP-A-01")
        cards = self.envelope("query", "--fields", "id,cap", "--notes")["data"]["cards"]
        self.assertEqual([card["id"] for card in cards], ["ST-1-FOLLOWUPS"])
        text = json.dumps(cards)
        self.assertIn("first", text)
        self.assertIn("second", text)

    def test_add_bad_sev_writes_nothing_and_no_event(self):
        before, events = self.tree(), self.events_bytes()
        result = self.envelope("add", "C-1", "--title", "T", "--sev", "nope", expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.events_bytes(), events)
        self.envelope("add", "C-1", "--title", "T", "--sev", "high")
        cards = self.envelope("query", "--fields", "id,sev")["data"]["cards"]
        self.assertEqual(cards, [{"id": "C-1", "sev": "high"}])

    def test_followup_sev_flag(self):
        before, events = self.tree(), self.events_bytes()
        for extra in ((), ("--sev", "low")):
            result = self.envelope("followup", "ST-1", "later", *extra, expect=2)
            self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.events_bytes(), events)
        self.envelope("followup", "ST-1", "later", "--sev", "high")
        cards = self.envelope("query", "--notes")["data"]["cards"]
        self.assertIn("sev: high", json.dumps(cards))

    def test_phases_reach_board_from_args(self):
        self.envelope("add", "C-1", "--title", "T")
        parser = argparse.ArgumentParser()
        boardcli.register(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["board", "set", "C-1", "phase=cut"])
        args.phases = ["cut"]
        self.assertEqual(boardcli.run(self.state, args)["status"], "success")
        args.phases = None
        self.assertEqual(boardcli.run(self.state, args)["status"], "rejected")

    def test_render_and_migrate_refuse_claude(self):
        before, listing = self.tree(), sorted(p.name for p in self.root.iterdir())
        result = self.envelope("render", "--out", str(self.root / ".claude" / "v.md"), expect=2)
        self.assertEqual(result["status"], "rejected")
        result = self.envelope("migrate", "--target", str(self.root / "x" / ".claude" / "c"), expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.tree(), before)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), listing)

    def test_each_write_appends_one_ascii_event(self):
        base = {"ts", "story", "agent", "mode", "status", "cards", "message"}
        steps = [
            (("add", "X", "--title", "Old"), "board_add", set(), ["X"]),
            (("add", "S", "--title", "T", "--closes", "X"), "board_add", set(), ["S"]),
            (("note", "S", "caf\u00e9 remark"), "board_note", set(), ["S"]),
            (("set", "S", "owner=ana"), "board_set", {"field", "value"}, ["S"]),
            (("set", "S", "closes="), "board_set", {"field", "value"}, ["S"]),
            (("move", "S", "ready"), "board_move", set(), ["S"]),
            (("set", "S", "closes=X"), "board_set", {"field", "value"}, ["S"]),
            (("close", "S", "--evidence", "ok"), "board_close", {"closed", "already_closed"}, ["S", "X"]),
            (("followup", "ST-1", "later", "--sev", "med"), "board_followup", set(), ["ST-1-FOLLOWUPS"]),
        ]
        for args, mode, extra, cards in steps:
            before = self.events_bytes()
            self.envelope(*args)
            added = self.events_bytes()[len(before):]
            self.assertTrue(added.endswith(b"\n"), args)
            self.assertEqual(added.count(b"\n"), 1, args)
            self.assertTrue(all(byte < 0x80 for byte in added), args)
            event = json.loads(added)
            self.assertEqual(set(event), base | extra, args)
            self.assertEqual((event["mode"], event["cards"], event["agent"], event["story"]), (mode, cards, "masflow", None))
            self.assertLessEqual(len(event["message"]), 300)

    def test_event_is_ascii_for_non_ascii_id(self):
        store = cardstore.CardStore(self.state / "cards")
        store.create("\u00d1-1", cardstore.format_card("\u00d1-1", "T", "inbox", {}))
        before = self.events_bytes()
        self.envelope("note", "\u00d1-1", "x")
        added = self.events_bytes()[len(before):]
        self.assertTrue(all(byte < 0x80 for byte in added))
        self.assertEqual(json.loads(added)["cards"], ["\u00d1-1"])

    def test_reads_and_refusals_append_no_event(self):
        self.envelope("add", "C-1", "--title", "First")
        before = self.events_bytes()
        self.envelope("query")
        self.run_cli("board", "render")
        self.envelope("migrate")
        self.envelope("add", "C-1", "--title", "Again", expect=2)
        self.envelope("add", "S", "--title", "T")
        before = self.events_bytes()
        self.envelope("close", "NOPE", expect=2)
        self.envelope("set", "S", "closes=NOPE", expect=2)
        self.assertEqual(self.events_bytes(), before)

    def test_missing_root_reads_and_refusals_create_nothing(self):
        before, events = self.tree(), self.events_bytes()
        self.assertFalse((self.state / "cards").exists())
        self.envelope("query")
        self.run_cli("board", "render")
        self.envelope("note", "NOPE", "x", expect=2)
        self.run_cli("board", "followup", "-bad", "t")
        self.envelope("close", "NOPE", expect=2)
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.state / "cards").exists())
        self.assertEqual(self.events_bytes(), events)

    def _run_in_process(self) -> dict:
        args = argparse.Namespace(board_command="add", id="W-1", title="T", status="inbox",
                                  **{option: None for option in boardcli._FIELD_OPTIONS})
        return boardcli.run(self.state, args)

    def test_audit_failure_is_warnings(self):
        with mock.patch.object(state, "append_ascii_event", side_effect=OSError("disk full")):
            result = self._run_in_process()
        self.assertEqual(result["status"], "warnings")
        self.assertIn("audit event not recorded", result["summary"])
        self.assertIsNotNone(cardstore.CardStore(self.state / "cards").find("W-1"))

        args = argparse.Namespace(board_command="add", id="W-2", title="T", status="inbox",
                                  **{option: None for option in boardcli._FIELD_OPTIONS})
        real_locked = state.locked

        def locked(state_dir):
            if Path(state_dir) == self.state:  # only the audit lock; the card store locks its own directory
                raise OSError("lock busy")
            return real_locked(state_dir)

        with mock.patch.object(state, "locked", locked):
            result = boardcli.run(self.state, args)
        self.assertEqual(result["status"], "warnings")
        self.assertIn("audit event not recorded", result["summary"])
        self.assertIsNotNone(cardstore.CardStore(self.state / "cards").find("W-2"))

    def test_audit_event_build_failure_is_warnings(self):
        events = self.events_bytes()
        with mock.patch.object(boardcli, "_clip", side_effect=TypeError("bad")):
            result = self._run_in_process()
        self.assertEqual(result["status"], "warnings")
        self.assertIn("audit event not recorded", result["summary"])
        self.assertEqual(self.events_bytes(), events)
        self.assertIsNotNone(cardstore.CardStore(self.state / "cards").find("W-1"))

        args = argparse.Namespace(board_command="add", id="W-2", title="T", status="inbox",
                                  **{option: None for option in boardcli._FIELD_OPTIONS})
        with mock.patch.object(boardcli.board, "add", return_value=board.envelope("success", "ok", {})):
            result = boardcli.run(self.state, args)
        self.assertEqual(result["status"], "warnings")
        self.assertIn("audit event not recorded", result["summary"])
        self.assertEqual(self.events_bytes(), events)

    def test_audit_writes_through_state_writer(self):
        with mock.patch.object(state, "append_ascii_event", wraps=state.append_ascii_event) as writer:
            result = self._run_in_process()
        self.assertEqual(result["status"], "success")
        self.assertEqual(writer.call_count, 1)
        self.assertEqual(writer.call_args.args[1]["mode"], "board_add")

    def test_close_post_write_check_failure_is_envelope(self):
        self.envelope("add", "C-1", "--title", "T")
        tree, events = self.tree(), self.events_bytes()
        flag = {"set": False}
        real_write, real_check = cardstore.CardStore.write, cardstore.CardStore._check_tree

        def write(self_, path, text):
            real_write(self_, path, text)
            flag["set"] = True

        def check(self_):
            if flag["set"]:
                raise cardstore.CardError("tree check failed")
            real_check(self_)

        args = argparse.Namespace(board_command="close", id="C-1", evidence=None)
        with mock.patch.object(cardstore.CardStore, "write", write), \
                mock.patch.object(cardstore.CardStore, "_check_tree", check):
            result = boardcli.run(self.state, args)
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(self.tree(), tree)
        self.assertEqual(self.events_bytes(), events)

    # ------------------------------------------------------------------ CARDS-2 slice 4: migrate --apply, audit log

    def test_card_write_refused_when_events_is_symlink(self):
        outside = self.root / "outside.jsonl"
        outside.write_text("keep\n", encoding="utf-8")
        events = self.state / "events.jsonl"
        if events.exists():
            events.unlink()
        events.symlink_to(outside)
        before = self.tree()
        code, output = self.run_cli("board", "add", "C-1", "--title", "First")
        self.assertEqual(code, 1, output)
        result = json.JSONDecoder().raw_decode(output)[0]
        self.assertEqual(result["status"], "error")
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.state / "cards").exists())
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep\n")
        code, output = self.run_cli("board", "migrate", "--apply")
        self.assertEqual(code, 1, output)
        self.assertEqual(json.JSONDecoder().raw_decode(output)[0]["status"], "error")
        self.assertFalse((self.state / "cards").exists())

    def test_migrate_apply_and_target_exclusive(self):
        before = self.tree()
        result = self.envelope("migrate", "--apply", "--target", str(self.root / "out"), expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("exclusive", result["summary"])
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.root / "out").exists())

    def test_migrate_apply_abbreviation_refused(self):
        before = self.tree()
        code, _ = self.run_cli("board", "migrate", "--appl")
        self.assertEqual(code, 2)
        self.assertEqual(self.tree(), before)

    def test_migrate_apply_without_confirm_is_rejected(self):
        before = self.tree()
        result = self.envelope("migrate", "--apply", expect=2)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.tree(), before)
        args = argparse.Namespace(board_command="migrate", apply=True, target=None)
        result = boardcli.run(self.state, args)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("needs a terminal", result["summary"])
        self.assertEqual(self.tree(), before)

    def test_migrate_apply_event_carries_handoff_story(self):
        handoff = self.state / "handoff.md"
        handoff.write_text(state.update_front_matter(handoff.read_text(encoding="utf-8"), {"story": "HU-9"}),
                           encoding="utf-8")
        args = argparse.Namespace(board_command="migrate", apply=True, target=None, confirm=lambda e, q: True)
        result = boardcli.run(self.state, args)
        self.assertIn(result["status"], ("success", "warnings"), result)
        events = [e for e in state.read_events(self.state) if e.get("mode") == "board_migrate"]
        self.assertEqual([e["story"] for e in events], ["HU-9"])
        self.assertTrue((self.state / "cards" / "view.json").is_file())


class BoardIndexCliTest(CliCase):
    """`board index` and `board candidates` through masflow.main() (cards migrated by a `{}` view.json)."""

    TITLE = "Quarterly invoice export pipeline"

    @property
    def state(self) -> Path:
        return self.root / ".masflow"

    def migrate(self) -> None:
        for card_id, title in (("C-1", self.TITLE), ("C-2", "Unrelated gardening notes")):
            code, output = self.run_cli("board", "add", card_id, "--title", title, "--cap", "CAP-X-01")
            self.assertEqual(code, 0, output)
        (self.state / "cards" / "view.json").write_text("{}", encoding="utf-8")

    def stdin_cli(self, data: bytes, *args: str) -> tuple[int, str]:
        fake = types.SimpleNamespace(buffer=io.BytesIO(data))
        with mock.patch("sys.stdin", fake):
            return self.run_cli("board", "candidates", "--stdin", *args)

    def test_board_index_prints_counts(self):
        self.migrate()
        code, output = self.run_cli("board", "index")
        self.assertEqual(code, 0, output)
        self.assertEqual(list(json.loads(output)["data"]["counts"]), list(cardindex.COUNT_TABLES))

    def test_board_index_candidates_unmigrated(self):
        self.assertEqual(self.run_cli("board", "index")[0], 3)
        self.assertEqual(self.run_cli("board", "candidates", "C-1")[0], 3)
        self.assertFalse((self.state / "index.sqlite").exists())

    def test_board_index_refuses_symlink(self):
        self.migrate()
        target = self.root / "elsewhere.bin"
        target.write_bytes(b"keep")
        (self.state / "index.sqlite").symlink_to(target)
        code, _ = self.run_cli("board", "index")
        self.assertNotEqual(code, 0)
        self.assertEqual(target.read_bytes(), b"keep")

    def test_board_candidates_exit_codes(self):
        self.migrate()
        code, output = self.run_cli("board", "candidates", "C-2")
        self.assertEqual(code, 0, output)
        data = json.loads(output)["data"]
        self.assertEqual((data["mode"], data["id"]), ("card", "C-2"))
        self.assertEqual([c["id"] for c in data["candidates"]], ["C-1"])
        self.assertEqual(self.run_cli("board", "candidates", "   ")[0], 2)
        self.assertEqual(self.stdin_cli(b"   ")[0], 2)
        self.assertEqual(self.stdin_cli(b"invoice", "C-1")[0], 2)
        self.assertEqual(self.run_cli("board", "candidates")[0], 2)
        self.assertEqual(self.run_cli("board", "candidates", "C-1", "--limit", "0")[0], 2)
        self.assertEqual(self.run_cli("board", "candidates", "C-1", "--limit", "101")[0], 2)

    def test_board_candidates_stdin_literal(self):
        self.migrate()
        text = f"$(touch PWNED) `touch PWNED2` \"quoted\" 'single' {self.TITLE}".encode("utf-8")
        code, output = self.stdin_cli(text)
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads(output)["data"]["candidates"][0]["id"], "C-1")
        for folder in (self.root, self.state, Path.cwd()):
            self.assertEqual(list(folder.glob("PWNED*")), [])
        self.assertEqual(self.stdin_cli(b"a" * 65537)[0], 2)
        self.assertEqual(self.stdin_cli(b"\xff\xfe invoice")[0], 2)

    def test_board_candidates_output_ascii(self):
        self.migrate()
        self.assertEqual(self.run_cli("board", "set", "C-1", "title=Invoice \u202e export")[0], 0)
        code, output = self.stdin_cli(b"invoice export")
        self.assertEqual(code, 0, output)
        self.assertNotIn("\u202e", output)
        self.assertIn("\\u202e", output)

    def test_index_and_candidates_write_no_event_or_view(self):
        self.migrate()
        events = (self.state / "events.jsonl").read_bytes() if (self.state / "events.jsonl").exists() else None
        view = (self.state / "board.md").read_bytes()
        self.assertEqual(self.run_cli("board", "index")[0], 0)
        self.assertEqual(self.run_cli("board", "candidates", "C-1")[0], 0)
        after = (self.state / "events.jsonl").read_bytes() if (self.state / "events.jsonl").exists() else None
        self.assertEqual(after, events)
        self.assertEqual((self.state / "board.md").read_bytes(), view)


if __name__ == "__main__":
    unittest.main()
