"""Planning lane, slice 4: `plan-base` worktree and planning base record (AC5, AC18, RC6, RC8, RC10, RC12, RC16).

Temporary repositories only: a bare `origin`, a clone used as the project, a second clone used to push.
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import planbase  # noqa: E402
import planlane  # noqa: E402
import state  # noqa: E402


def sh(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, check=True, env=env).stdout.strip()


def identity(repo: Path) -> None:
    sh(repo, "git", "config", "user.email", "test@example.com")
    sh(repo, "git", "config", "user.name", "Test")


def commit(repo: Path, name: str, text: str = "x\n") -> None:
    (repo / name).write_text(text, encoding="utf-8")
    sh(repo, "git", "add", "--", name)
    sh(repo, "git", "commit", "-q", "-m", f"add {name}")


class PlanBaseCase(unittest.TestCase):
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
        commit(self.repo, "README.md", "hello\n")
        sh(self.repo, "git", "remote", "add", "origin", str(self.origin))
        sh(self.repo, "git", "push", "-q", "origin", "main")
        self.pusher = self.root / "pusher"
        sh(self.root, "git", "clone", "-q", str(self.origin), str(self.pusher))
        identity(self.pusher)
        self.state = self.root / "state"
        self.state.mkdir()
        self.projects = [("app", self.repo)]
        self.target = self.state / ".main" / "app"

    def push(self, name: str) -> str:
        commit(self.pusher, name)
        sh(self.pusher, "git", "push", "-q", "origin", "main")
        return sh(self.pusher, "git", "rev-parse", "HEAD")

    def prepare(self, plan_id: str) -> None:
        directory = planlane.prepared_dir(self.state, plan_id)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "handoff.md").write_text("x\n", encoding="utf-8")

    def run_all(self, plans: list[str] | None = None, new_base: bool = False, projects=None, main: str = "main") -> dict:
        return planbase.refresh_all(self.state, projects or self.projects, main, plans or [], new_base)

    def events(self) -> list[dict]:
        path = self.state / "events.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def base(self, plan_id: str) -> dict:
        return json.loads(planlane.base_path(self.state, plan_id).read_text(encoding="utf-8"))


class WorktreeTest(PlanBaseCase):
    def test_creates_detached_worktree_at_origin_main_and_reports_sha(self) -> None:
        expected = sh(self.repo, "git", "rev-parse", "origin/main")
        result = self.run_all()
        self.assertEqual("success", result["status"])
        self.assertEqual(expected, result["data"]["bases"]["app"]["sha"])
        self.assertEqual(str(self.target), result["data"]["bases"]["app"]["path"])
        self.assertEqual(expected, sh(self.target, "git", "rev-parse", "HEAD"))
        detached = subprocess.run(["git", "symbolic-ref", "-q", "HEAD"], cwd=str(self.target), capture_output=True)
        self.assertNotEqual(0, detached.returncode)

    def test_refresh_moves_the_worktree_to_a_new_origin_main(self) -> None:
        self.run_all()
        new = self.push("second.txt")
        result = self.run_all()
        self.assertEqual("success", result["status"])
        self.assertEqual(new, result["data"]["bases"]["app"]["sha"])
        self.assertEqual(new, sh(self.target, "git", "rev-parse", "HEAD"))
        self.assertTrue((self.target / "second.txt").is_file())

    def test_repo_branch_index_and_working_tree_are_unchanged(self) -> None:
        commit(self.repo, "tracked.txt", "one\n")
        sh(self.repo, "git", "checkout", "-q", "-b", "feature/x")
        (self.repo / "tracked.txt").write_text("edited\n", encoding="utf-8")
        (self.repo / "staged.txt").write_text("s\n", encoding="utf-8")
        sh(self.repo, "git", "add", "--", "staged.txt")
        (self.repo / "untracked.txt").write_text("u\n", encoding="utf-8")
        self.push("moved.txt")
        sh(self.pusher, "git", "tag", "v1")
        sh(self.pusher, "git", "push", "-q", "origin", "v1")

        def snapshot() -> list[str]:
            return [sh(self.repo, "git", "symbolic-ref", "HEAD"), sh(self.repo, "git", "rev-parse", "HEAD"),
                    sh(self.repo, "git", "for-each-ref", "refs/heads", "refs/tags"),
                    sh(self.repo, "git", "status", "--porcelain", "-z"), sh(self.repo, "git", "diff"),
                    sh(self.repo, "git", "diff", "--cached")]

        before = snapshot()
        self.assertEqual("success", self.run_all()["status"])
        self.assertEqual(before, snapshot())
        self.assertEqual("edited\n", (self.repo / "tracked.txt").read_text(encoding="utf-8"))

    def test_failed_fetch_exits_non_zero_and_changes_nothing(self) -> None:
        self.prepare("PLAN-1")
        self.run_all()
        kept = sh(self.target, "git", "rev-parse", "HEAD")
        self.push("later.txt")
        sh(self.repo, "git", "remote", "set-url", "origin", str(self.root / "missing.git"))
        result = self.run_all(["PLAN-1"])
        self.assertEqual("error", result["status"])
        self.assertEqual(kept, sh(self.target, "git", "rev-parse", "HEAD"))
        self.assertFalse(planlane.base_path(self.state, "PLAN-1").exists())
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            masflow.emit(result)
        self.assertNotEqual(0, raised.exception.code)

    def test_no_repository_hook_or_fsmonitor_runs(self) -> None:
        marker = self.root / "marker"
        hooks = self.repo / ".git" / "hooks"
        for name in ("post-checkout", "reference-transaction"):
            hook = hooks / name
            hook.write_text(f"#!/bin/sh\necho {name} >> '{marker}'\n", encoding="utf-8")
            hook.chmod(0o755)
        monitor = self.root / "monitor.sh"
        monitor.write_text(f"#!/bin/sh\necho fsmonitor >> '{marker}'\n", encoding="utf-8")
        monitor.chmod(0o755)
        sh(self.repo, "git", "config", "core.fsmonitor", str(monitor))
        self.assertEqual("success", self.run_all()["status"])
        new = self.push("again.txt")
        self.assertEqual("success", self.run_all()["status"])
        self.assertFalse(marker.exists())
        # an inherited GIT_DIR pointing to another repository is ignored by the lane runner
        other = self.root / "other"
        other.mkdir()
        sh(other, "git", "init", "-q", "-b", "main")
        identity(other)
        commit(other, "o.txt")
        other_head = sh(other, "git", "rev-parse", "HEAD")
        newer = self.push("third.txt")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)}):
            result = self.run_all()
        self.assertEqual("success", result["status"])
        self.assertNotEqual(new, newer)
        self.assertEqual(newer, sh(self.target, "git", "rev-parse", "HEAD"))
        self.assertEqual(other_head, sh(other, "git", "rev-parse", "HEAD"))
        self.assertFalse((other / ".git" / "worktrees").exists())
        self.assertFalse(marker.exists())


class LockTest(PlanBaseCase):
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

    def test_fetch_runs_outside_the_state_lock(self) -> None:
        lock = self.fake_lock()
        under_lock: list[tuple] = []
        real = planbase.git

        def watching(repo, *args, **kwargs):
            if lock.held:
                under_lock.append(args)
            return real(repo, *args, **kwargs)

        self.prepare("PLAN-1")
        with mock.patch.object(state, "locked", lock.locked), mock.patch.object(planbase, "git", watching):
            result = self.run_all(["PLAN-1"])
        self.assertEqual("success", result["status"])
        self.assertEqual([], under_lock)
        self.assertEqual(0, lock.held)

    def test_nested_state_lock_raises(self) -> None:
        lock = self.fake_lock()
        self.prepare("PLAN-1")
        with mock.patch.object(state, "locked", lock.locked):
            with lock.locked(self.state), self.assertRaises(RuntimeError):
                with lock.locked(self.state):
                    pass
            self.assertEqual("success", self.run_all(["PLAN-1"])["status"])
        self.assertTrue(planlane.base_path(self.state, "PLAN-1").is_file())


class BaseRecordTest(PlanBaseCase):
    def test_plan_base_records_the_planning_base_once(self) -> None:
        self.prepare("PLAN-1")
        self.prepare("PLAN-2")
        first = self.run_all(["PLAN-1"])
        sha = first["data"]["bases"]["app"]["sha"]
        record = self.base("PLAN-1")
        self.assertEqual({"app": sha}, record["bases"])
        self.assertEqual(1, record["version"])
        self.assertEqual("PLAN-1", record["plan"])
        self.assertTrue(record["recorded_at"])
        event = self.events()[-1]
        self.assertEqual("plan_base", event["mode"])
        self.assertEqual({"app": sha}, event["bases"])
        self.assertEqual(["PLAN-1"], event["plans"])
        self.assertFalse(planlane.base_path(self.state, "PLAN-2").exists())

        # origin moved, second run without --new-base: base kept, the event does not name the plan
        moved = self.push("moved.txt")
        raw = planlane.base_path(self.state, "PLAN-1").read_bytes()
        second = self.run_all(["PLAN-1"])
        self.assertEqual(moved, second["data"]["bases"]["app"]["sha"])
        self.assertEqual(raw, planlane.base_path(self.state, "PLAN-1").read_bytes())
        self.assertEqual([], self.events()[-1]["plans"])
        self.assertEqual({"app": moved}, self.events()[-1]["bases"])

        third = self.run_all(["PLAN-1"], new_base=True)
        self.assertEqual("success", third["status"])
        self.assertEqual({"app": moved}, self.base("PLAN-1")["bases"])
        self.assertEqual(["PLAN-1"], self.events()[-1]["plans"])

    def test_invalid_plan_is_refused_before_any_git_call(self) -> None:
        self.prepare("GOOD")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "handoff.md").write_text("x\n", encoding="utf-8")
        (self.state / "prepared" / "LINK").symlink_to(outside)
        for plan in ("../x", "x\n", "-a", "NOPE", "LINK", ""):
            with self.subTest(plan=plan), mock.patch.object(planbase, "git", side_effect=AssertionError("git called")):
                result = self.run_all(["GOOD", plan])
                self.assertEqual("error", result["status"])
        self.assertFalse((self.state / ".main").exists())
        self.assertFalse(planlane.base_path(self.state, "GOOD").exists())
        self.assertEqual([], self.events())


class RefusalTest(PlanBaseCase):
    def test_dirty_worktree_is_refused_never_forced(self) -> None:
        self.run_all()
        kept = sh(self.target, "git", "rev-parse", "HEAD")
        self.push("later.txt")
        cases = {"untracked": lambda: (self.target / "mine.txt").write_text("m\n", encoding="utf-8"),
                 "tracked": lambda: (self.target / "README.md").write_text("changed\n", encoding="utf-8")}
        for name, dirty in cases.items():
            with self.subTest(name):
                dirty()
                result = self.run_all()
                self.assertEqual("needs_human", result["status"])
                self.assertEqual(kept, sh(self.target, "git", "rev-parse", "HEAD"))
                self.assertNotEqual("", sh(self.target, "git", "status", "--porcelain"))
                (self.target / "mine.txt").unlink(missing_ok=True)
                sh(self.target, "git", "checkout", "-q", "--", "README.md")

    def test_foreign_directory_at_target_is_refused(self) -> None:
        self.target.mkdir(parents=True)
        (self.target / "keep.txt").write_text("k\n", encoding="utf-8")
        result = self.run_all()
        self.assertEqual("needs_human", result["status"])
        self.assertEqual(["keep.txt"], sorted(p.name for p in self.target.iterdir()))
        self.assertNotIn("worktrees", os.listdir(self.repo / ".git"))
        # a worktree of another repository is foreign too
        (self.target / "keep.txt").unlink()
        self.target.rmdir()
        sh(self.root, "git", "clone", "-q", str(self.origin), str(self.target))
        stranger = sh(self.target, "git", "rev-parse", "HEAD")
        self.push("x.txt")
        result = self.run_all()
        self.assertEqual("needs_human", result["status"])
        self.assertEqual(stranger, sh(self.target, "git", "rev-parse", "HEAD"))

    def project_snapshot(self, repo: Path) -> list[str]:
        return [sh(repo, "git", "symbolic-ref", "-q", "HEAD"), sh(repo, "git", "rev-parse", "HEAD"),
                sh(repo, "git", "status", "--porcelain", "-z"), sh(repo, "git", "ls-files", "-s")]

    def test_redirected_target_gitdir_is_refused_and_project_unchanged(self) -> None:
        self.prepare("PLAN-1")
        self.assertEqual("success", self.run_all(["PLAN-1"])["status"])
        self.push("newer.txt")
        sh(self.repo, "git", "fetch", "-q", "origin", "main")
        (self.target / ".git").write_text(f"gitdir: {self.repo / '.git'}\n", encoding="utf-8")
        before = self.project_snapshot(self.repo)
        events = self.events()
        record = planlane.base_path(self.state, "PLAN-1").read_bytes()
        result = self.run_all(["PLAN-1"], new_base=True)
        self.assertEqual("needs_human", result["status"])
        self.assertEqual(before, self.project_snapshot(self.repo))
        self.assertEqual("refs/heads/main", before[0])
        self.assertEqual(events, self.events())
        self.assertEqual(record, planlane.base_path(self.state, "PLAN-1").read_bytes())

    def test_target_gitdir_of_another_worktree_is_refused(self) -> None:
        self.run_all()
        other = self.root / "other-wt"
        sh(self.repo, "git", "worktree", "add", "-q", "--detach", str(other), "HEAD")
        other_gitdir = Path(sh(other, "git", "rev-parse", "--absolute-git-dir"))
        self.push("newer.txt")
        (self.target / ".git").write_text(f"gitdir: {other_gitdir}\n", encoding="utf-8")
        before = [sh(other, "git", "rev-parse", "HEAD"), sh(other, "git", "status", "--porcelain", "-z")]
        result = self.run_all()
        self.assertEqual("needs_human", result["status"])
        self.assertEqual(before, [sh(other, "git", "rev-parse", "HEAD"), sh(other, "git", "status", "--porcelain", "-z")])

    def test_symlinked_target_git_to_other_worktree_is_refused(self) -> None:
        self.run_all()
        other = self.root / "other-wt"
        sh(self.repo, "git", "worktree", "add", "-q", "--detach", str(other), "HEAD")
        self.push("newer.txt")
        (self.target / ".git").unlink()
        (self.target / ".git").symlink_to(other / ".git")
        before = [sh(other, "git", "rev-parse", "HEAD"), sh(other, "git", "status", "--porcelain", "-z"),
                  sh(other, "git", "ls-files", "-s")]
        result = self.run_all()
        self.assertEqual("needs_human", result["status"])
        self.assertEqual(before, [sh(other, "git", "rev-parse", "HEAD"), sh(other, "git", "status", "--porcelain", "-z"),
                                  sh(other, "git", "ls-files", "-s")])

    def test_target_git_rewritten_during_fetch_leaves_project_unchanged(self) -> None:
        self.run_all()
        self.push("newer.txt")
        real_fetch = planbase.fetch

        def rewriting(repo, main):
            result = real_fetch(repo, main)
            (self.target / ".git").write_text(f"gitdir: {self.repo / '.git'}\n", encoding="utf-8")
            return result

        before = self.project_snapshot(self.repo)
        with mock.patch.object(planbase, "fetch", rewriting):
            self.run_all()
        self.assertEqual(before, self.project_snapshot(self.repo))
        self.assertEqual("refs/heads/main", before[0])

    def test_target_dir_swapped_during_fetch_leaves_victim_unchanged(self) -> None:
        self.run_all()
        self.push("newer.txt")
        real_fetch = planbase.fetch

        def swapping(repo, main):
            result = real_fetch(repo, main)
            self.target.rename(self.state / ".main" / "moved")
            self.target.symlink_to(self.repo)
            return result

        before = self.project_snapshot(self.repo)
        files = sorted(p.name for p in self.repo.iterdir())
        readme = (self.repo / "README.md").read_bytes()
        with mock.patch.object(planbase, "fetch", swapping):
            result = self.run_all()
        self.assertEqual("needs_human", result["status"])
        self.assertEqual(before, self.project_snapshot(self.repo))
        self.assertEqual("refs/heads/main", before[0])
        self.assertEqual(files, sorted(p.name for p in self.repo.iterdir()))
        self.assertEqual(readme, (self.repo / "README.md").read_bytes())

    def test_target_git_directory_is_refused(self) -> None:
        self.run_all()
        self.push("newer.txt")
        gitdir = Path(sh(self.target, "git", "rev-parse", "--absolute-git-dir"))
        (self.target / ".git").unlink()
        shutil.copytree(gitdir, self.target / ".git")
        (self.target / ".git" / "commondir").write_text(f"{self.repo / '.git'}\n", encoding="utf-8")
        before = self.project_snapshot(self.repo)
        result = self.run_all()
        self.assertEqual("needs_human", result["status"])
        self.assertEqual(before, self.project_snapshot(self.repo))

    def test_symlinked_target_is_refused(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.state / ".main").mkdir()
        self.target.symlink_to(elsewhere)
        self.assertEqual("needs_human", self.run_all()["status"])
        self.assertEqual([], list(elsewhere.iterdir()))
        self.target.unlink()
        (self.state / ".main").rmdir()
        (self.state / ".main").symlink_to(elsewhere)
        self.assertEqual("needs_human", self.run_all()["status"])
        self.assertEqual([], list(elsewhere.iterdir()))

    def test_unsafe_or_unconfigured_project_is_refused(self) -> None:
        for name in ("x\n", "../x", "-x", "", "a/b"):
            with self.subTest(project=name), mock.patch.object(planbase, "git", side_effect=AssertionError("git called")):
                result = self.run_all(projects=[(name, self.repo)])
                self.assertEqual("error", result["status"])
        for main in ("--force", "a b", "a..b", "-x", "main\n", "", "main:refs/heads/foo", "a~1", "a^", "a?", "a*",
                     "a[b", "a\\b", "a//b", "/a", "a/"):
            with self.subTest(main=main), mock.patch.object(planbase, "git", side_effect=AssertionError("git called")):
                self.assertEqual("error", self.run_all(main=main)["status"])
        self.assertFalse((self.state / ".main").exists())
        ws = masflow.Workspace(self.root, {"state_dir": "state", "projects": [{"name": "app", "path": str(self.repo)}]})
        with mock.patch.object(planbase, "git", side_effect=AssertionError("git called")), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            masflow.cmd_plan_base(ws, argparse.Namespace(project="nope", plan=[], new_base=False))
        self.assertEqual(1, raised.exception.code)
        self.assertFalse((self.state / ".main").exists())

    def test_not_a_repository_or_no_origin_is_an_error(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual("error", self.run_all(projects=[("plain", plain)])["status"])
        sh(self.repo, "git", "remote", "remove", "origin")
        self.assertEqual("error", self.run_all()["status"])
        self.assertFalse(self.target.exists())


class CliTest(PlanBaseCase):
    def test_live_handoff_and_board_are_untouched(self) -> None:
        (self.state / "handoff.md").write_bytes(b"---\nstory: LIVE-1\n---\nlive\n")
        (self.state / "board.md").write_bytes(b"# Board\n")
        before = {name: (self.state / name).read_bytes() for name in ("handoff.md", "board.md")}
        ws = masflow.Workspace(self.root, {"state_dir": "state", "projects": [
            {"name": "app", "path": str(self.repo)}, {"name": "app2", "path": str(self.repo)}]})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
            masflow.cmd_plan_base(ws, argparse.Namespace(project=None, plan=[], new_base=False))
        self.assertEqual(0, raised.exception.code)
        self.assertEqual(["app"], list(json.loads(out.getvalue())["data"]["bases"]))
        self.assertEqual(before, {name: (self.state / name).read_bytes() for name in before})
        lines = (self.state / "events.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(1, len(lines))
        self.assertTrue(lines[0].isascii())
        self.assertEqual("plan_base", json.loads(lines[0])["mode"])


if __name__ == "__main__":
    unittest.main()
