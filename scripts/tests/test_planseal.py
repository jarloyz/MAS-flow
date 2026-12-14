"""Planning lane, slice 5: `plan-seal` and `fingerprint.json` (AC3, AC6, AC7, AC18, RC1, RC3, RC4, RC7, RC9, RC10,
RC12, RC15, RC16).

Temporary repositories only: a bare `origin`, a clone used as the project, a second clone used to push.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import planbase  # noqa: E402
import planlane  # noqa: E402
import planseal  # noqa: E402
import state  # noqa: E402
import cardstore  # noqa: E402
from cardstore import CardStore  # noqa: E402

PLAN = "PLAN-1"
SECTION_2 = "## 2. Research Pointers\n- pointer: src/a.py\n\n"
BOARD = (f"# Board\n\n## Ready\n- [{PLAN}] the planned story · track: full\n- [OTHER-1] another card · track: full\n\n"
         "## Done\n- [OLD-1] finished\n")
SECTION_5 = "## 5. Open Issues\n### Threat-model required controls\n- RC1 verdicts bound to digests\n"


def sh(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, check=True, env=env).stdout.strip()


def identity(repo: Path) -> None:
    sh(repo, "git", "config", "user.email", "test@example.com")
    sh(repo, "git", "config", "user.name", "Test")


def commit_file(repo: Path, name: str, data: bytes) -> None:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    sh(repo, "git", "add", "--", name)
    sh(repo, "git", "commit", "-q", "-m", f"add {name}")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class SealCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.origin = self.root / "origin.git"
        self.origin.mkdir()
        sh(self.origin, "git", "init", "-q", "--bare", "-b", "main")
        self.repo = self.root / "repo"
        self.repo.mkdir()
        sh(self.repo, "git", "init", "-q", "-b", "main")
        identity(self.repo)
        commit_file(self.repo, "src/a.py", b"a\n")
        commit_file(self.repo, "docs/read.md", b"read\n")
        sh(self.repo, "git", "remote", "add", "origin", str(self.origin))
        sh(self.repo, "git", "push", "-q", "origin", "main")
        self.pusher = self.root / "pusher"
        sh(self.root, "git", "clone", "-q", str(self.origin), str(self.pusher))
        identity(self.pusher)
        self.state = self.root / "state"
        self.state.mkdir()
        self.projects = {"app": self.repo}
        self.config = {"state_dir": "state", "projects": [{"name": "app", "path": str(self.repo)}]}
        self.ws = masflow.Workspace(self.root, self.config)
        self.handoff = planlane.prepared_handoff(self.state, PLAN)
        self.board = self.state / "board.md"
        self.board.write_text(BOARD, encoding="utf-8")
        self.make_plan()

    # -- fixtures

    def push(self, name: str, data: bytes = b"x\n") -> str:
        commit_file(self.pusher, name, data)
        sh(self.pusher, "git", "push", "-q", "origin", "main")
        return sh(self.pusher, "git", "rev-parse", "HEAD")

    def spec(self, writes: list[str], reads: list[str], project: str = "app") -> str:
        block = "\n".join(f"  - `{self.repo}/{path}`" for path in writes)
        return (f"---\nproject: {project}\nwrites: [{', '.join(writes)}]\nreads: [{', '.join(reads)}]\n---\n"
                f"# Slice\n\n- **Create/modify:**\n{block}\n- **Tests:** none\n")

    def handoff_text(self, track: str = "full", rows: list[str] | None = None, section_2: str = SECTION_2,
                     section_5: str = SECTION_5, extra_front: str = "") -> str:
        table = "".join(f"| {number} | slice {number} |\n" for number in (rows or ["1"]))
        return ("---\nmasflow: 1\nstory: PLAN-1\ntitle: T\ncapability: CAP-X-01\n"
                f"track: {track}\nphase: 1.5\nstatus: planned\ncurrent_slice: null\nnext_agent: null\nnext_task: null\n"
                f"updated_by: planner\nupdated_at: 2026-01-01\n{extra_front}---\n# Handoff\n\n"
                "## 1. User Story\nstory\n\n" + section_2 + "## 3. Technical Plan\n| # | Title |\n|---|---|\n" + table +
                "\n## 4. Execution Log\n\n" + section_5)

    def make_plan(self, slices: list[tuple[str, list[str], list[str]]] | None = None, reviewed: bool = True,
                  **handoff_args) -> None:
        slices = slices or [("1", ["src/a.py", "src/new.py"], ["docs/read.md"])]
        directory = self.handoff.parent
        (directory / "slices").mkdir(parents=True, exist_ok=True)
        for old in (directory / "slices").glob("*"):
            old.unlink()
        self.handoff.write_text(self.handoff_text(rows=[number for number, _, _ in slices], **handoff_args),
                                encoding="utf-8")
        for number, writes, reads in slices:
            (directory / "slices" / f"slice-{number}.md").write_text(self.spec(writes, reads), encoding="utf-8")
        result = planbase.refresh_all(self.state, [("app", self.repo)], "main", [PLAN], True)
        self.assertEqual("success", result["status"])
        if reviewed:
            self.review()

    def review(self, which: tuple[str, ...] = ("guard", "security")) -> None:
        modes = {"guard": "plan_review", "security": "threat_model"}
        for agent in which:
            masflow._record(self.ws, agent, "success", "ok", modes[agent], None, None, None, True, None, PLAN)

    def rewrite_handoff(self, **front) -> None:
        self.handoff.write_text(state.update_front_matter(self.handoff.read_text(encoding="utf-8"), front),
                                encoding="utf-8")

    # -- runners

    def events(self) -> list[dict]:
        return state.read_events(self.state)

    def problems(self, **kwargs) -> list[str]:
        return planseal.seal_problems(self.state, PLAN, self.projects, "main", masflow.HANDOFF_KEYS, self.config,
                                      self.events(), **kwargs)

    def run_cmd(self) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
            masflow.cmd_plan_seal(self.ws, argparse.Namespace(id=PLAN))
        return raised.exception.code, json.loads(out.getvalue())

    def fingerprint_file(self) -> Path:
        return planlane.fingerprint_path(self.state, PLAN)

    def assertRefused(self, *needles: str) -> list[str]:
        events = len(self.events())
        before = self.handoff.read_bytes()
        code, envelope = self.run_cmd()
        self.assertEqual(2, code)
        self.assertEqual("rejected", envelope["status"])
        problems = envelope["data"]["problems"]
        for needle in needles:
            self.assertTrue(any(needle in problem for problem in problems), f"{needle!r} not in {problems}")
        self.assertFalse(self.fingerprint_file().exists())
        self.assertEqual(events, len(self.events()))
        self.assertEqual(before, self.handoff.read_bytes())
        return problems

    def assertSealed(self) -> dict:
        code, envelope = self.run_cmd()
        self.assertEqual((0, "success"), (code, envelope["status"]), envelope["data"])
        return json.loads(self.fingerprint_file().read_text(encoding="utf-8"))


class SealRecordTest(SealCase):
    def test_seal_records_bases_file_hashes_and_plan_hashes(self) -> None:
        sha = sh(self.repo, "git", "rev-parse", "origin/main")
        plan_before = planlane.plan_digests(self.state, PLAN, ("1", "2", "3", "5"))
        fingerprint = self.assertSealed()
        self.assertEqual(2, fingerprint["version"])
        self.assertEqual(PLAN, fingerprint["plan"])
        self.assertEqual({"app": sha}, fingerprint["planning_bases"])
        self.assertEqual({"app": sha}, fingerprint["bases"])
        self.assertEqual({"app:src/a.py": sha256(b"a\n"), "app:src/new.py": "absent",
                          "app:docs/read.md": sha256(b"read\n")}, fingerprint["files"])
        self.assertEqual({"1": {"project": "app", "writes": ["app:src/a.py", "app:src/new.py"],
                                "reads": ["app:docs/read.md"]}}, fingerprint["slices"])
        self.assertEqual(plan_before, fingerprint["plan_files"])
        for key in ("handoff#1", "handoff#2", "handoff#3", "handoff#5", "handoff#meta", "base.json",
                    "slices/slice-1.md"):
            self.assertIn(key, fingerprint["plan_files"])
        self.assertTrue(fingerprint["sealed_at"])
        event = self.events()[-1]
        self.assertEqual(("plan_seal", "success", PLAN), (event["mode"], event["status"], event["plan"]))
        self.assertEqual(sha256(self.fingerprint_file().read_bytes()), event["fingerprint_sha256"])
        self.assertEqual(planseal.fingerprint_text(fingerprint), self.fingerprint_file().read_text(encoding="utf-8"))

    def test_seal_hashes_git_objects_not_the_worktree_file(self) -> None:
        (self.repo / "src" / "a.py").write_bytes(b"edited in the project checkout\n")
        (self.state / ".main" / "app" / "src" / "a.py").write_bytes(b"edited in the planning worktree\n")
        fingerprint = self.assertSealed()
        self.assertEqual(sha256(b"a\n"), fingerprint["files"]["app:src/a.py"])

    def test_seal_can_run_again_and_log_lines_do_not_void_it(self) -> None:
        first = self.assertSealed()
        masflow._record(self.ws, "orchestrator", "success", "a later note", "note", None, None,
                        {"phase": "1.5", "next_agent": "architect"}, True, None, PLAN)
        second = self.assertSealed()
        self.assertEqual(first["plan_files"], second["plan_files"])
        self.assertEqual(2, len([e for e in self.events() if e.get("mode") == "plan_seal"]))

    def test_seal_ignores_slash_after_closing_backtick(self) -> None:
        first = self.assertSealed()
        spec = self.handoff.parent / "slices" / "slice-1.md"
        text = spec.read_text(encoding="utf-8")
        self.assertIn("- **Tests:**", text)
        spec.write_text(text.replace("- **Tests:**", "  - `first` / `second`, or `left`/`right`\n- **Tests:**", 1),
                        encoding="utf-8")
        self.review()
        code, envelope = self.run_cmd()
        self.assertEqual((0, "success"), (code, envelope["status"]), envelope["data"])
        self.assertFalse(any("'/'" in problem for problem in envelope["data"].get("problems", [])))
        second = json.loads(self.fingerprint_file().read_text(encoding="utf-8"))
        self.assertEqual(first["slices"], second["slices"])
        self.assertEqual(first["files"], second["files"])

    def test_seal_uses_one_snapshot_of_the_plan_files(self) -> None:
        spec = self.handoff.parent / "slices" / "slice-1.md"
        original = spec.read_bytes()
        with planseal.take_snapshot(self.state, PLAN) as snap:
            checked = dict(snap.plan_files)
            self.assertEqual([], self.problems(snap=snap))
            spec.write_text(original.decode("utf-8") + "\nchanged after the checks\n", encoding="utf-8")
            fingerprint = planseal.build_fingerprint(self.state, PLAN, self.projects, "main", "2026-01-01T00:00:00+00:00",
                                                     snap=snap)
        self.assertEqual(checked, fingerprint["plan_files"])
        self.assertEqual(sha256(original), fingerprint["plan_files"]["slices/slice-1.md"])
        self.assertNotEqual(checked["slices/slice-1.md"],
                            planlane.plan_digests(self.state, PLAN, ("1", "2", "3", "5"))["slices/slice-1.md"])

    def test_blob_sha256_refuses_inexact_text_and_bad_arguments(self) -> None:
        sha = sh(self.repo, "git", "rev-parse", "origin/main")
        self.assertEqual("absent", planseal.blob_sha256(self.repo, sha, "src/none.py"))
        self.assertEqual("absent", planseal.blob_sha256(self.repo, sha, "nodir/none.py"))
        self.assertEqual(sha256(b"a\n"), planseal.blob_sha256(self.repo, sha, "src/a.py"))
        crlf = self.push("docs/crlf.txt", b"one\r\ntwo\r\n")
        binary = self.push("docs/bin.dat", b"\xff\xfe\x00\x01")
        for commit, path in ((crlf, "docs/crlf.txt"), (binary, "docs/bin.dat")):
            with self.subTest(path=path), self.assertRaises(ValueError):
                planseal.blob_sha256(self.repo, commit, path)
        for commit, path in ((sha, "-x"), (sha, "/abs"), (sha, "a/../b"), ("--output=x", "src/a.py"), ("main", "src/a.py")):
            with self.subTest(commit=commit, path=path), mock.patch.object(planbase, "git", side_effect=AssertionError("git")):
                with self.assertRaises(ValueError):
                    planseal.blob_sha256(self.repo, commit, path)


class SealRefusalTest(SealCase):
    def test_seal_refuses_and_names_missing_pointers_controls_and_verdict(self) -> None:
        good = self.handoff.read_text(encoding="utf-8")
        cases = {
            "no section 2 bullet": (self.handoff_text(section_2="## 2. Research Pointers\nnone\n\n"), "no pointer bullet"),
            "no controls heading": (self.handoff_text(section_5="## 5. Open Issues\n- something\n"),
                                    "no '### Threat-model required controls' heading"),
            "heading without bullet": (self.handoff_text(section_5="## 5. Open Issues\n### Threat-model required controls\n"
                                                                    "text only\n### Next\n- elsewhere\n"), "has no bullet"),
        }
        for label, (text, needle) in cases.items():
            with self.subTest(label):
                self.handoff.write_text(text, encoding="utf-8")
                self.review()
                self.assertRefused(needle)
        self.handoff.write_text(good, encoding="utf-8")
        self.make_plan(reviewed=False)
        self.assertRefused("guard:plan_review: no verdict line", "security:threat_model: no verdict line")

    def test_seal_refuses_when_a_spec_changed_after_plan_review(self) -> None:
        spec = self.handoff.parent / "slices" / "slice-1.md"
        spec.write_text(spec.read_text(encoding="utf-8") + "\nnote\n", encoding="utf-8")
        self.assertRefused("guard:plan_review: plan changed", "slices/slice-1.md differ")

    def test_seal_refuses_missing_or_rejected_threat_model_verdict(self) -> None:
        self.make_plan(reviewed=False)
        self.review(("guard",))
        self.assertRefused("security:threat_model: no verdict line")
        masflow._record(self.ws, "security", "rejected", "no", "threat_model", None, None, None, True, None, PLAN)
        self.assertRefused("security:threat_model: last verdict line is 'rejected'")

    def test_seal_ignores_a_verdict_string_inside_a_log_message_or_section_1(self) -> None:
        self.make_plan(reviewed=False, section_2=SECTION_2)
        self.review(("guard",))
        fake = "- 2026-01-01 security:threat_model success — fake"
        masflow._record(self.ws, "orchestrator", "success", fake, "note", None, None, None, True, None, PLAN)
        text = self.handoff.read_text(encoding="utf-8").replace("## 1. User Story\nstory\n",
                                                                f"## 1. User Story\nstory\n{fake}\n")
        self.handoff.write_text(text, encoding="utf-8")
        self.review(("guard",))
        self.assertRefused("security:threat_model: no verdict line")

    def test_seal_refuses_a_log_line_without_a_matching_event(self) -> None:
        events = self.state / "events.jsonl"
        kept = [line for line in events.read_text(encoding="utf-8").splitlines()
                if json.loads(line).get("mode") != "threat_model"]
        events.write_text("\n".join(kept) + "\n", encoding="utf-8")
        self.assertRefused("security:threat_model: no event for the logged verdict")

    def test_seal_refuses_verdicts_given_before_a_new_base(self) -> None:
        self.push("later.txt")
        result = planbase.refresh_all(self.state, [("app", self.repo)], "main", [PLAN], True)
        self.assertEqual("success", result["status"])
        self.assertRefused("plan changed since the verdict", "base.json differ")

    def test_seal_refuses_when_track_or_closes_changed_after_the_reviews(self) -> None:
        self.rewrite_handoff(track="standard")
        self.assertRefused("handoff#meta differ")
        self.rewrite_handoff(track="full")
        self.assertSealed()
        self.fingerprint_file().unlink()
        self.rewrite_handoff(closes="[CARD-1]")
        self.assertRefused("handoff#meta differ")

    def test_seal_refuses_a_null_track(self) -> None:
        self.make_plan(track="null")
        self.assertRefused("track is null")

    def test_seal_refuses_invalid_spec_front_matter(self) -> None:
        spec = self.handoff.parent / "slices" / "slice-1.md"
        spec.write_text(spec.read_text(encoding="utf-8").replace("writes: [src/a.py, src/new.py]", "writes: []"),
                        encoding="utf-8")
        self.review()
        self.assertRefused("writes must be a non-empty inline list")

    def test_seal_refuses_a_table_row_without_a_spec_and_a_spec_without_a_row(self) -> None:
        self.make_plan()
        self.handoff.write_text(self.handoff_text(rows=["1", "2"]), encoding="utf-8")
        self.review()
        self.assertRefused("slice 2 is in the section 3 table but has no spec")
        self.handoff.write_text(self.handoff_text(rows=["7"]), encoding="utf-8")
        self.review()
        self.assertRefused("slice 1 has a spec but no row", "slice 7 is in the section 3 table")

    def test_seal_refuses_duplicate_front_matter_key(self) -> None:
        self.handoff.write_text(self.handoff_text(extra_front="title: again\n"), encoding="utf-8")
        self.review()
        self.assertRefused("front matter key 'title' is duplicated")

    def test_seal_refuses_symlinked_handoff(self) -> None:
        elsewhere = self.root / "elsewhere.md"
        elsewhere.write_bytes(self.handoff.read_bytes())
        self.handoff.unlink()
        self.handoff.symlink_to(elsewhere)
        self.assertRefused("unsafe path")

    def test_seal_refuses_a_read_path_absent_at_base(self) -> None:
        self.make_plan(slices=[("1", ["src/new.py"], ["src/missing.py"])])
        self.assertRefused("slice 1 reads app:src/missing.py which is absent at the base")

    def test_a_read_written_by_an_earlier_slice_is_accepted(self) -> None:
        self.make_plan(slices=[("1", ["src/new.py"], []), ("2", ["src/other.py"], ["src/new.py"])])
        fingerprint = self.assertSealed()
        self.assertEqual("absent", fingerprint["files"]["app:src/new.py"])
        self.fingerprint_file().unlink()
        self.make_plan(slices=[("1", ["src/other.py"], ["src/new.py"]), ("2", ["src/new.py"], [])])
        self.assertRefused("slice 1 reads app:src/new.py which is absent at the base")

    def test_seal_refuses_non_blob_keys(self) -> None:
        os.symlink("read.md", self.pusher / "docs" / "link")
        sh(self.pusher, "git", "add", "--", "docs/link")
        sh(self.pusher, "git", "update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},docs/sub")
        sh(self.pusher, "git", "commit", "-q", "-m", "link and submodule")
        sh(self.pusher, "git", "push", "-q", "origin", "main")
        for path in ("docs/link", "docs", "docs/sub"):
            with self.subTest(path=path):
                self.make_plan(slices=[("1", ["src/new.py"], [path])])
                self.assertRefused(f"app:{path}: ", "is not a regular file")

    def test_seal_refuses_when_a_declared_file_changed_since_the_planning_base(self) -> None:
        self.push("unrelated.txt")
        self.assertEqual("success", planbase.refresh_all(self.state, [("app", self.repo)], "main", [], False)["status"])
        fingerprint = self.assertSealed()
        self.assertNotEqual(fingerprint["planning_bases"], fingerprint["bases"])
        self.fingerprint_file().unlink()
        self.push("src/a.py", b"changed upstream\n")
        self.assertEqual("success", planbase.refresh_all(self.state, [("app", self.repo)], "main", [], False)["status"])
        self.assertRefused("app:src/a.py: changed since the planning base")

    def test_seal_refuses_when_the_worktree_is_behind_origin_main(self) -> None:
        self.push("ahead.txt")
        sh(self.repo, "git", "fetch", "-q", "origin")
        self.assertRefused("planning worktree is at")

    def test_seal_refuses_a_missing_or_foreign_worktree(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        target = self.state / ".main" / "app"
        moved = self.state / ".main" / "app.moved"
        target.rename(moved)
        self.assertRefused("is not a planning worktree")
        target.symlink_to(elsewhere)
        self.assertRefused("is not a planning worktree")
        target.unlink()
        moved.rename(target)
        self.assertSealed()


def migrate(case: SealCase) -> CardStore:
    """Turn the state of `case` into a migrated board holding the card PLAN."""
    cards = case.state / "cards"
    cards.mkdir()
    (cards / "view.json").write_text('{"version": 1, "preamble": ["# Board"], "sections": {}}', encoding="utf-8")
    store = CardStore(cards)
    store.create(PLAN, cardstore.format_card(PLAN, "the planned story", "ready", {}))
    return store


class CardDigestTest(SealCase):
    def test_fingerprint_v2_records_card_digest(self) -> None:
        fingerprint = self.assertSealed()
        self.assertEqual(2, fingerprint["version"])
        self.assertRegex(fingerprint["card"], r"^[0-9a-f]{64}$")
        self.assertEqual(planseal.card_digest(self.state, PLAN), fingerprint["card"])
        store = migrate(self)
        migrated = planseal.card_digest(self.state, PLAN)
        self.assertRegex(migrated, r"^[0-9a-f]{64}$")
        self.assertNotEqual(fingerprint["card"], migrated)
        self.assertEqual(sha256(store.find(PLAN).read_bytes()), migrated)

    def test_seal_refuses_missing_card(self) -> None:
        self.board.write_text(BOARD.replace(f"[{PLAN}]", "[ELSE-1]"), encoding="utf-8")
        self.assertEqual("missing", planseal.card_digest(self.state, PLAN))
        self.assertRefused("is missing")
        self.board.write_text(BOARD, encoding="utf-8")
        migrate(self)
        self.assertEqual("missing", planseal.card_digest(self.state, "NOPE-1"))
        store = CardStore(self.state / "cards")
        store.find(PLAN).unlink()
        self.assertRefused("is missing")

    def test_board_md_card_digest_is_the_card_block(self) -> None:
        before = planseal.card_digest(self.state, PLAN)
        self.board.write_text(BOARD.replace("another card", "another card edited").replace("finished", "done more"),
                              encoding="utf-8")
        self.assertEqual(before, planseal.card_digest(self.state, PLAN))
        self.board.write_text(BOARD.replace("the planned story", "the planned story\n  - note: later"),
                              encoding="utf-8")
        self.assertNotEqual(before, planseal.card_digest(self.state, PLAN))
        self.board.write_text(BOARD.replace("[PLAN-1]", "[PLAN-1 + PLAN-2]"), encoding="utf-8")
        combined = planseal.card_digest(self.state, PLAN)
        self.assertRegex(combined, r"^[0-9a-f]{64}$")
        self.assertEqual(combined, planseal.card_digest(self.state, "PLAN-2"))
        moved = BOARD.replace("## Ready\n- [PLAN-1] the planned story · track: full\n", "## Ready\n")
        moved = moved.replace("## Done\n", "## Done\n- [PLAN-1] the planned story · track: full\n")
        self.board.write_text(moved, encoding="utf-8")
        self.assertNotEqual(before, planseal.card_digest(self.state, PLAN))
        self.board.write_text(BOARD + "- [PLAN-1] twin\n", encoding="utf-8")
        self.assertEqual("unreadable", planseal.card_digest(self.state, PLAN))

    def test_malformed_board_md_refuses_seal_without_traceback(self) -> None:
        for label, text in (("no known column", "# Board\n\n## Notes\n- [PLAN-1] x\n"),
                            ("card before a heading", "- [PLAN-1] x\n\n## Ready\n"),
                            ("not utf-8", None)):
            with self.subTest(label):
                if text is None:
                    self.board.write_bytes(b"\xff\xfe")
                else:
                    self.board.write_text(text, encoding="utf-8")
                self.assertEqual("unreadable", planseal.card_digest(self.state, PLAN))
                self.assertRefused("is unreadable")
        self.board.write_text(BOARD, encoding="utf-8")
        self.assertSealed()

    def test_card_digest_refuses_a_fifo_without_blocking(self) -> None:
        self.board.unlink()
        os.mkfifo(self.board)
        outcome: list[str] = []
        worker = threading.Thread(target=lambda: outcome.append(planseal.card_digest(self.state, PLAN)), daemon=True)
        worker.start()
        worker.join(5)
        if worker.is_alive():
            # unblock the stuck open so the daemon thread ends, then fail
            descriptor = os.open(self.board, os.O_WRONLY | os.O_NONBLOCK)
            os.close(descriptor)
            worker.join(5)
            self.fail("card_digest blocked on a FIFO")
        self.assertEqual(["unreadable"], outcome)

    def test_card_digest_does_not_follow_symlink(self) -> None:
        elsewhere = self.root / "elsewhere.md"
        elsewhere.write_text(BOARD, encoding="utf-8")
        self.board.unlink()
        self.board.symlink_to(elsewhere)
        self.assertEqual("unreadable", planseal.card_digest(self.state, PLAN))
        self.board.unlink()
        self.board.write_text(BOARD, encoding="utf-8")
        store = migrate(self)
        target = self.root / "card-target.md"
        path = store.find(PLAN)
        target.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(target)
        self.assertEqual("unreadable", planseal.card_digest(self.state, PLAN))


class BaseRecordTest(SealCase):
    def test_seal_refuses_missing_or_invalid_base_json(self) -> None:
        path = planlane.base_path(self.state, PLAN)
        good = json.loads(path.read_text(encoding="utf-8"))
        sha = good["bases"]["app"]
        other = "b" * 40
        cases = {
            "absent": (None, "base.json is missing"),
            "not json": ("{", "not valid JSON"),
            "not an object": ("[]", "not an object"),
            "wrong plan": ({**good, "plan": "OTHER"}, "base.json plan is 'OTHER'"),
            "wrong version": ({**good, "version": True}, "version must be 1"),
            "non-hex sha": ({**good, "bases": {"app": "z" * 40}}, "is not a 40 hex sha"),
            "dash sha": ({**good, "bases": {"app": "--output=/tmp/x"}}, "is not a 40 hex sha"),
            "short sha": ({**good, "bases": {"app": sha[:12]}}, "is not a 40 hex sha"),
            "unknown project": ({**good, "bases": {"app": sha, "ghost": sha}}, "unconfigured project 'ghost'"),
            "unused project missing": ({**good, "bases": {}}, "no base for project 'app'"),
            "bad recorded_at": ({**good, "recorded_at": "yesterday"}, "recorded_at"),
            "naive recorded_at": ({**good, "recorded_at": "2026-01-01T00:00:00"}, "recorded_at"),
            "sha differs from the event": ({**good, "bases": {"app": other}}, "differ from the last plan_base event"),
        }
        for label, (record, needle) in cases.items():
            with self.subTest(label):
                if record is None:
                    path.unlink()
                else:
                    path.write_text(record if isinstance(record, str) else json.dumps(record), encoding="utf-8")
                self.review()
                calls: list[tuple] = []
                real = planbase.git

                def watching(repo, *args, **kwargs):
                    calls.append(args)
                    return real(repo, *args, **kwargs)

                with mock.patch.object(planbase, "git", watching):
                    self.assertRefused(needle)
                self.assertEqual([], calls)
        path.write_text(json.dumps(good, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.review()
        self.assertSealed()


class LockTest(SealCase):
    def fake_lock(self) -> mock.Mock:
        lock = mock.Mock()
        lock.held = 0

        @contextlib.contextmanager
        def locked(_state_dir):
            if lock.held:
                raise RuntimeError("nested state lock")
            lock.held += 1
            try:
                yield
            finally:
                lock.held -= 1

        lock.locked = locked
        return lock

    def test_nested_state_lock_raises(self) -> None:
        lock = self.fake_lock()
        with mock.patch.object(state, "locked", lock.locked):
            with lock.locked(self.state), self.assertRaises(RuntimeError):
                masflow.cmd_plan_seal(self.ws, argparse.Namespace(id=PLAN))
            self.assertFalse(self.fingerprint_file().exists())
            self.assertEqual((0, "success"), (lambda r: (r[0], r[1]["status"]))(self.run_cmd()))
        self.assertEqual(0, lock.held)

    def test_only_local_git_reads_run_under_the_state_lock(self) -> None:
        lock = self.fake_lock()
        under_lock: list[str] = []
        real = planbase.git

        def watching(repo, *args, **kwargs):
            if lock.held:
                under_lock.append(args[0])
            return real(repo, *args, **kwargs)

        with mock.patch.object(state, "locked", lock.locked), mock.patch.object(planbase, "git", watching):
            self.assertSealed()
        self.assertTrue(under_lock)
        self.assertTrue(set(under_lock) <= {"rev-parse", "ls-tree", "cat-file"}, under_lock)


if __name__ == "__main__":
    unittest.main()
