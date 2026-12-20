import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import boardview  # noqa: E402
import cardstore  # noqa: E402
import releaseconfig  # noqa: E402
import releasepace  # noqa: E402
import releasestatus  # noqa: E402
import statebudget  # noqa: E402

NOW = datetime(2026, 6, 30, 12, 0, tzinfo=timezone.utc)
TODAY = date(2026, 6, 30)
FRIDAY_3 = "2026-07-03"
FRIDAY_31 = "2026-07-31"
BOARD_HEAD = "# Board\n\n## Inbox\n\n## Ready\n{ready}\n## In Progress\n{progress}\n## Blocked\n\n## Done\n{done}\n"


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def project(commit, nxt=FRIDAY_3, weekday="friday", **extra) -> dict:
    block = {"cadence": "weekly", "weekday": weekday, "next": nxt, "goal": "ship it", "commit": list(commit)}
    block.update(extra)
    return {"name": "p", "release": block}


def closed_stories(count: int = 4, track: str = "full") -> list[dict]:
    """`count` stories of `track` closed inside the pace window, 10 hours each."""
    rows = []
    for index in range(count):
        start = NOW - timedelta(days=5 + index)
        rows.append({"ts": iso(start), "story": f"H{index}", "track": track, "agent": "planner", "mode": "plan", "status": "success"})
        rows.append({"ts": iso(start + timedelta(hours=10)), "story": f"H{index}", "track": track, "agent": "masflow",
                     "mode": "archive_story", "status": "success"})
    return rows


def snapshot(root: Path) -> dict:
    found = {}
    for current, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(current) / name
            info = os.lstat(path)
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if stat.S_ISREG(info.st_mode) else None
            found[str(path.relative_to(root))] = (stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns, digest)
    return found


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "state"
        self.state.mkdir()

    def migrate(self) -> Path:
        cards = self.state / "cards"
        (cards / "archive").mkdir(parents=True, exist_ok=True)
        (cards / "view.json").write_text("{}", encoding="utf-8")
        return cards

    def card(self, card_id: str, status: str = "ready", track: str | None = "full") -> Path:
        cards = self.migrate()
        folder = cards / "archive" if status == "done" else cards
        path = folder / cardstore.file_name(card_id)
        lines = ["---", f"id: {card_id}", "title: T", f"status: {status}"]
        if track is not None:
            lines.append(f"track: {track}")
        path.write_text("\n".join(lines) + "\n---\n", encoding="utf-8")
        return path

    def board(self, ready=(), progress=(), done=()) -> Path:
        def render(entries):
            return "".join(f"- [{entry}] t · track: full\n" for entry in entries)
        path = self.state / "board.md"
        path.write_text(BOARD_HEAD.format(ready=render(ready), progress=render(progress), done=render(done)), encoding="utf-8")
        return path

    def events(self, rows: list[dict]) -> None:
        (self.state / "events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def run_status(self, projects: list, today: date = TODAY) -> dict:
        return releasestatus.run(self.state, projects, today=today, now=NOW)

    def release(self, projects: list, today: date = TODAY) -> dict:
        result = self.run_status(projects, today)
        self.assertEqual(result["status"], "success", result)
        return result["data"]["projects"][0]["release"]


class ProbeTest(Base):
    def test_probe_card_reads_create_nothing(self):
        self.card("A", "ready")
        self.card("B", "done")
        before = snapshot(self.state)
        self.assertTrue(boardview.is_active(self.state))
        found = cardstore.CardStore(self.state / "cards").cards(include_archive=True)
        self.assertEqual(sorted(card.id for _path, card in found), ["A", "B"])
        self.assertEqual(snapshot(self.state), before)
        self.assertFalse(list(self.state.rglob(".lock")))


class StatusTest(Base):
    def test_days_left_before_on_after(self):
        self.card("A")
        self.events([])
        cases = [(FRIDAY_3, "friday", 3, "3 days left"), ("2026-06-30", "tuesday", 0, "0 days left"),
                 ("2026-06-23", "tuesday", -7, "overdue by 7 days")]
        for nxt, weekday, days, text in cases:
            with self.subTest(next=nxt):
                result = self.run_status([project(["A"], nxt, weekday)])
                self.assertEqual(result["data"]["projects"][0]["release"]["days_left"], days)
                rendered = releasestatus.render_text(result)
                self.assertIn(text, rendered)
                self.assertNotIn("-7 days", rendered)

    def test_states_and_unknown_from_card_store(self):
        self.card("A", "done")
        self.card("B", "in_progress")
        self.card("C", "ready")
        self.card("D", "blocked", track=None)
        self.events([])
        release = self.release([project(["A", "B", "C", "D", "Z"])])
        self.assertEqual(release["counts"], {"done": 1, "in_progress": 1, "not_started": 3})
        self.assertEqual(release["ids"], {"done": ["A"], "in_progress": ["B"], "not_started": ["C", "D", "Z"]})
        self.assertEqual(release["unknown"], ["Z"])
        self.assertIn("unknown: Z", releasestatus.render_text(self.run_status([project(["A", "B", "C", "D", "Z"])])))
        self.assertIs(release["tracks"][releasepace.NO_TRACK]["pace"], False)

    def test_states_and_unknown_from_board_md(self):
        self.board(ready=["C", "D"], progress=["B", "D"], done=["A + F", "C", "D"])
        self.events([])
        commit = ["A", "F", "B", "C", "D", "Z"]
        release = self.release([project(commit)])
        self.assertEqual(release["ids"], {"done": ["A", "F"], "in_progress": ["B", "D"], "not_started": ["C", "Z"]})
        self.assertEqual(release["unknown"], ["Z"])
        self.assertEqual(list(release["tracks"]), ["full", releasepace.NO_TRACK])

    def test_board_md_card_without_track_is_no_track(self):
        (self.state / "board.md").write_text(BOARD_HEAD.format(ready="- [Q] no track here\n", progress="", done=""), encoding="utf-8")
        self.events([])
        release = self.release([project(["Q"])])
        self.assertEqual(list(release["tracks"]), [releasepace.NO_TRACK])
        self.assertIs(release["tracks"][releasepace.NO_TRACK]["pace"], False)

    def test_capacity_is_information_only(self):
        self.card("A", "ready")
        self.card("B", "ready")
        self.events(closed_stories())
        plain = self.release([project(["A", "B"])])
        rich = self.release([project(["A", "B"], capacity_hours_week=1000)])
        self.assertEqual(plain["verdict"], releasepace.NOT_ARRIVE)
        self.assertEqual((rich["verdict"], rich["drop"]), (plain["verdict"], plain["drop"]))
        self.assertIsNone(plain["capacity_hours_week"])
        self.assertEqual(rich["capacity_hours_week"], 1000.0)
        rendered = releasestatus.render_text(self.run_status([project(["A", "B"], capacity_hours_week=1000)]))
        self.assertIn("capacity: 1000 h/week (information)", rendered)
        self.assertNotIn("capacity", releasestatus.render_text(self.run_status([project(["A", "B"])])))

    def test_arrives_with_pace_and_at_risk_without(self):
        self.card("A", "ready")
        self.events(closed_stories())
        self.assertEqual(self.release([project(["A"], FRIDAY_31)])["verdict"], releasepace.ARRIVES)
        self.events([])
        release = self.release([project(["A"], FRIDAY_31)])
        self.assertEqual(release["verdict"], releasepace.AT_RISK)
        self.assertIn("full no pace", releasestatus.render_text(self.run_status([project(["A"], FRIDAY_31)])))

    def test_late_card_is_reported(self):
        self.card("L", "in_progress")
        rows = closed_stories() + [{"ts": iso(NOW - timedelta(days=3)), "story": "L", "track": "full", "agent": "planner",
                                    "mode": "plan", "status": "success"}]
        self.events(rows)
        release = self.release([project(["L"], FRIDAY_31)])
        self.assertEqual(release["late"], ["L"])
        self.assertEqual(release["verdict"], releasepace.AT_RISK)
        self.assertIn("late: L", releasestatus.render_text(self.run_status([project(["L"], FRIDAY_31)])))

    def test_no_release_block_is_null(self):
        result = self.run_status([{"name": "q"}])
        self.assertEqual(result["data"]["projects"], [{"project": "q", "release": None}])
        self.assertIn("no release configured", releasestatus.render_text(result))

    def test_invalid_config_is_needs_human(self):
        self.board()
        result = self.run_status([project(["A"]), project(["B"], weekday="monday")])
        self.assertEqual(result["status"], "needs_human")
        self.assertNotIn("projects", result["data"])
        self.assertTrue(result["data"]["problems"])
        self.assertIn("next is not a monday", releasestatus.render_text(result))

    def test_invalid_card_track_is_no_pace(self):
        self.card("A", "ready", track='["x"]')
        self.card("B", "ready", track="7")
        self.events(closed_stories())
        release = self.release([project(["A", "B"], FRIDAY_31)])
        self.assertEqual(release["verdict"], releasepace.AT_RISK)
        listed = releasestatus.render_text(self.run_status([project(["A", "B"], FRIDAY_31)]))
        self.assertIn("no pace", listed)

    def test_non_string_track_values_are_no_track(self):
        self.card("A", "ready")
        self.card("B", "ready")
        self.events(closed_stories())
        real = cardstore.CardStore.cards

        def patched(store, include_archive=False):
            found = real(store, include_archive)
            tracks = {"A": ["x"], "B": 5}
            return [(path, cardstore.Card(card.id, card.title, card.status, {"track": tracks[card.id]})) for path, card in found]

        with mock.patch.object(cardstore.CardStore, "cards", patched):
            release = self.release([project(["A", "B"], FRIDAY_31)])
        self.assertEqual(list(release["tracks"]), [releasepace.NO_TRACK])
        self.assertEqual(release["verdict"], releasepace.AT_RISK)
        self.assertIn("(no track) no pace", releasestatus.render_text({"status": "success", "data": {
            "projects": [{"project": "p", "release": release}]}}))

    def test_long_drop_list_printed_in_full(self):
        ids = [f"CARD-{index:03d}-{'x' * 8}" for index in range(30)]
        for card_id in ids:
            self.card(card_id, "ready")
        self.events([])
        result = self.run_status([project(ids, "2026-06-23", "tuesday")])
        release = result["data"]["projects"][0]["release"]
        self.assertEqual(release["verdict"], releasepace.NOT_ARRIVE)
        self.assertEqual(release["drop"], ids)
        expected = ", ".join(ids)
        self.assertGreater(len(expected), 200)
        self.assertIn(f"drop {expected}", releasestatus.render_text(result))

    def test_render_is_ascii_and_escaped_per_value(self):
        self.card("A")
        self.events([])
        result = self.run_status([{"name": "p\u00e9", "release": {**project(["A", "Z\u00e9"])["release"], "goal": "g\u2028o"}}])
        rendered = releasestatus.render_text(result)
        self.assertTrue(rendered.isascii())
        self.assertIn("unknown: Z\\xe9", rendered)
        self.assertIn("project p\\xe9", rendered)
        self.assertIn("goal: g\\u2028o", rendered)
        bad = releasestatus.render_text(self.run_status([{"name": "p\u00e9", "release": {}}]))
        self.assertTrue(bad.isascii())
        self.assertIn("project p\\xe9:", bad)
        self.assertNotIn("\\\\xe9", bad)


class HostileInputTest(Base):
    def block(self, commit=("A",)) -> list:
        return [project(list(commit))]

    def assert_error(self, projects=None) -> dict:
        result = releasestatus.run(self.state, projects or self.block(), today=TODAY, now=NOW)
        self.assertEqual(result["status"], "error", result)
        self.assertTrue(result["data"]["error"].isascii())
        self.assertTrue(releasestatus.render_text(result).startswith("error: "))
        return result

    def fifo(self, path: Path) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("mkfifo is not supported")
        os.mkfifo(path)

    def test_unreadable_store_is_error_envelope(self):
        cases = ["symlinked card", "board without columns", "oversized board", "events symlink", "events fifo",
                 "events directory", "board symlink", "board fifo"]
        for name in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                self.state = Path(tmp) / "state"
                self.state.mkdir()
                if name == "symlinked card":
                    path = self.card("A")
                    target = Path(tmp) / "elsewhere.md"
                    target.write_bytes(path.read_bytes())
                    path.unlink()
                    path.symlink_to(target)
                    self.events([])
                elif name == "board without columns":
                    (self.state / "board.md").write_text("no columns here\n", encoding="utf-8")
                    self.events([])
                elif name == "oversized board":
                    self.board(ready=["A"])
                    self.events([])
                elif name == "events symlink":
                    self.board(ready=["A"])
                    real = Path(tmp) / "real.jsonl"
                    real.write_text("", encoding="utf-8")
                    (self.state / "events.jsonl").symlink_to(real)
                elif name == "events fifo":
                    self.board(ready=["A"])
                    self.fifo(self.state / "events.jsonl")
                elif name == "events directory":
                    self.board(ready=["A"])
                    (self.state / "events.jsonl").mkdir()
                elif name == "board symlink":
                    real = Path(tmp) / "real.md"
                    real.write_text(BOARD_HEAD.format(ready="- [A] t\n", progress="", done=""), encoding="utf-8")
                    (self.state / "board.md").symlink_to(real)
                    self.events([])
                else:
                    self.fifo(self.state / "board.md")
                    self.events([])
                before = snapshot(self.state)
                cap = 64 if name == "oversized board" else statebudget.READ_CAP
                with mock.patch.object(statebudget, "READ_CAP", cap):
                    self.assert_error()
                self.assertEqual(snapshot(self.state), before)

    def test_board_within_cap_is_read(self):
        self.board(ready=["A"])
        self.events([])
        with mock.patch.object(statebudget, "READ_CAP", 64 * 1024):
            self.assertEqual(self.release(self.block())["counts"]["not_started"], 1)

    def test_nested_event_line_is_error_envelope(self):
        self.board(ready=["A"])
        (self.state / "events.jsonl").write_text("[" * 100000 + "\n", encoding="utf-8")
        result = self.assert_error()
        self.assertIn("RecursionError", result["data"]["error"])

    def test_missing_board_is_error_envelope(self):
        self.events([])
        self.assert_error()

    def test_non_utf8_board_is_error_envelope(self):
        (self.state / "board.md").write_bytes(b"## Ready\n- [A] \xff\xfe\n")
        self.events([])
        self.assert_error()

    def test_no_block_reads_nothing(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("mkfifo is not supported")
        os.mkfifo(self.state / "events.jsonl")
        os.mkfifo(self.state / "board.md")
        before = snapshot(self.state)
        result = releasestatus.run(self.state, [{"name": "q"}], today=TODAY, now=NOW)
        self.assertEqual(result["status"], "success")
        self.assertEqual(snapshot(self.state), before)

    def test_run_writes_nothing(self):
        self.card("A", "in_progress")
        self.events(closed_stories())
        before = snapshot(self.state)
        self.release(self.block())
        self.assertEqual(snapshot(self.state), before)
        self.assertFalse(list(self.state.rglob(".lock")))


if __name__ == "__main__":
    unittest.main()
