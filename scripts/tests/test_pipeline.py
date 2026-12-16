"""Tests for the deterministic pipeline: state, git lifecycle, checks, verify, stats and the CLI."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gitops  # noqa: E402
import hygiene  # noqa: E402
import masflow  # noqa: E402
import runs  # noqa: E402
import state  # noqa: E402
import stats  # noqa: E402

HANDOFF = (masflow.TEMPLATES_DIR / "handoff.md").read_text(encoding="utf-8")
PLAN = """## 3. Technical Plan

**Approach:** short.

### Slices
| # | Title | Project | Layer | Executor | Depends on | Wave | Risk | AC | Status | Branch | Retries |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Model | app | data | executor | — | 1 | low | AC1 | pending | — | 0 |
| 2a | Endpoint | app | http | executor | 1 | 2 | high | AC2 | pending | — | 0 |

### AC Traceability
| AC | Slice | Test(s) |
|---|---|---|
| AC1 | 1 | `XTest::test_a` |
"""


def sh(cwd: Path, *args: str) -> str:
    proc = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def make_repo(root: Path, with_origin: bool = True) -> Path:
    repo = root / "repo"
    repo.mkdir()
    sh(repo, "git", "init", "-q", "-b", "main")
    sh(repo, "git", "config", "user.email", "test@example.com")
    sh(repo, "git", "config", "user.name", "Test")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    sh(repo, "git", "add", "README.md")
    sh(repo, "git", "commit", "-q", "-m", "init")
    if with_origin:
        sh(root, "git", "init", "-q", "--bare", "-b", "main", "origin.git")
        sh(repo, "git", "remote", "add", "origin", str(root / "origin.git"))
        sh(repo, "git", "push", "-q", "-u", "origin", "main")
    return repo


def with_plan(text: str) -> str:
    start = text.index("## 3. Technical Plan")
    end = text.index("## 4. Execution Log")
    return text[:start] + PLAN + "\n" + text[end:]


class StateTest(unittest.TestCase):
    def test_update_front_matter_replaces_quotes_and_keeps_other_keys(self):
        text = state.update_front_matter(HANDOFF, {"story": "HU-7", "title": "Fix: the thing #2", "phase": 4, "next_task": None})
        meta, body = masflow.split_front_matter(text)
        self.assertEqual(meta["story"], "HU-7")
        self.assertEqual(meta["title"], "Fix: the thing #2")
        self.assertEqual(meta["phase"], "4")
        self.assertIsNone(meta["next_task"])
        self.assertEqual(meta["status"], "idle")
        self.assertTrue(body.startswith("# MAS-Flow Handoff"))

    def test_update_front_matter_requires_front_matter(self):
        with self.assertRaises(ValueError):
            state.update_front_matter("# no front matter\n", {"story": "x"})

    def test_append_log_goes_inside_section_4(self):
        text = state.append_log(HANDOFF, "- 2026-01-01 planner success — one")
        text = state.append_log(text, "- 2026-01-01 guard rejected — two")
        log = state.sections(text)["4"]
        self.assertIn("— one\n- 2026-01-01 guard rejected — two", log)
        self.assertNotIn("— one", state.sections(text)["5"])
        self.assertIn("## 5. Open Issues", text)

    def test_log_line_is_truncated_to_the_budget(self):
        line = state.log_line("2026-01-01", "guard", "warnings", "word " * 200, 240)
        self.assertLessEqual(len(line), 240)
        self.assertTrue(line.endswith("…"))

    def test_set_slice_row_updates_cells_by_header(self):
        text, found = state.set_slice_row(with_plan(HANDOFF), "2a", {"Status": "closed", "Retries": 1, "Branch": "masflow/HU-1"})
        self.assertTrue(found)
        rows = {row["#"]: row for row in state.slice_rows(text)}
        self.assertEqual((rows["2a"]["Status"], rows["2a"]["Retries"], rows["2a"]["Branch"]), ("closed", "1", "masflow/HU-1"))
        self.assertEqual(rows["1"]["Status"], "pending")
        self.assertEqual(rows["2a"]["Risk"], "high")
        self.assertFalse(state.set_slice_row(text, "9", {"Status": "closed"})[1])

    def test_slice_rows_ignore_other_tables(self):
        self.assertEqual([row["#"] for row in state.slice_rows(with_plan(HANDOFF))], ["1", "2a"])

    def test_budgets_flag_what_is_too_big(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            big_plan = with_plan(HANDOFF).replace("**Approach:** short.", "**Approach:** " + "x" * 20000)
            (directory / "handoff.md").write_text(state.append_log(big_plan, "- 2026-01-01 guard success — " + "y" * 400), encoding="utf-8")
            (directory / "slices").mkdir()
            (directory / "slices" / "slice-1.md").write_text("z" * 9000, encoding="utf-8")
            (directory / "lessons.md").write_text("## Active Rules\n" + "".join(f"- R{i} rule\n" for i in range(40)) + "\n## Log\n- not a rule\n", encoding="utf-8")
            problems = "\n".join(state.budget_problems(directory, {"budgets": {"story_slices": 1}}))
        for expected in ("handoff §3 Technical Plan", "slices in the story is 2", "slices/slice-1.md", "Execution Log lines exceed",
                         "Active Rules is 40 rules"):
            self.assertIn(expected, problems)

    def test_budgets_are_quiet_on_the_templates(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("handoff.md", "lessons.md"):
                (Path(tmp) / name).write_text((masflow.TEMPLATES_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(state.budget_problems(Path(tmp), {}), [])

    def test_archive_moves_handoff_and_slices_and_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "handoff.md").write_text("old", encoding="utf-8")
            (directory / "slices").mkdir()
            (directory / "slices" / "slice-1.md").write_text("spec", encoding="utf-8")
            target = state.archive_story(directory, HANDOFF, "HU 9/x")
            self.assertEqual((target / "handoff.md").read_text(encoding="utf-8"), "old")
            self.assertTrue((target / "slices" / "slice-1.md").exists())
            self.assertFalse((directory / "slices").exists())
            self.assertEqual((directory / "handoff.md").read_text(encoding="utf-8"), HANDOFF)
            with self.assertRaises(ValueError):
                state.archive_story(directory, HANDOFF, None)


class GitOpsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_full_story_lifecycle_with_a_remote(self):
        repo = make_repo(self.root)
        branch = "masflow/HU-1"
        self.assertEqual(gitops.create_branch(repo, branch, "main")["status"], "success")
        self.assertEqual(gitops.current_branch(repo), branch)
        (repo / "a.txt").write_text("a\n", encoding="utf-8")
        (repo / "wip.txt").write_text("human wip\n", encoding="utf-8")
        result = gitops.commit_slice(repo, branch, "HU-1", "1", "add a", [str(repo / "a.txt")])
        self.assertEqual(result["status"], "success")
        self.assertIn("wip.txt", result["data"]["pending_changes"])
        self.assertEqual(sh(repo, "git", "show", "--name-only", "--format=%s", "HEAD").splitlines(), ["masflow: HU-1 slice1 — add a", "", "a.txt"])
        self.assertEqual(gitops.push_branch(repo, branch)["status"], "success")
        merged = gitops.merge_story(repo, branch, "main", "HU-1", "Title", validated=True, use_gh=False)
        self.assertEqual(merged["status"], "success", merged)
        self.assertEqual(gitops.current_branch(repo), "main")
        self.assertTrue((repo / "a.txt").exists())
        self.assertFalse(gitops.branch_exists(repo, branch))
        self.assertEqual(sh(repo, "git", "rev-parse", "main"), sh(repo, "git", "rev-parse", "origin/main"))
        self.assertTrue((repo / "wip.txt").exists())

    def test_local_only_repository_merges_without_pushing(self):
        repo = make_repo(self.root, with_origin=False)
        gitops.create_branch(repo, "masflow/HU-2", "main")
        (repo / "b.txt").write_text("b\n", encoding="utf-8")
        gitops.commit_slice(repo, "masflow/HU-2", "HU-2", "1", "add b", ["b.txt"])
        self.assertEqual(gitops.push_branch(repo, "masflow/HU-2")["status"], "warnings")
        self.assertEqual(gitops.merge_story(repo, "masflow/HU-2", "main", "HU-2", "T", validated=True)["status"], "success")
        self.assertIn("feat: HU-2 — T", sh(repo, "git", "log", "--format=%s", "-1"))

    def test_create_branch_stops_on_tracked_changes(self):
        repo = make_repo(self.root, with_origin=False)
        (repo / "README.md").write_text("changed\n", encoding="utf-8")
        result = gitops.create_branch(repo, "masflow/HU-3", "main")
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(gitops.current_branch(repo), "main")
        self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "changed\n")

    def test_commit_slice_refuses_wrong_branch_and_empty_commit(self):
        repo = make_repo(self.root, with_origin=False)
        self.assertEqual(gitops.commit_slice(repo, "masflow/HU-4", "HU-4", "1", "x", ["README.md"])["status"], "needs_human")
        gitops.create_branch(repo, "masflow/HU-4", "main")
        self.assertEqual(gitops.commit_slice(repo, "masflow/HU-4", "HU-4", "1", "x", ["README.md"])["status"], "error")

    def test_commit_slice_runs_the_formatter_and_stops_when_it_fails(self):
        repo = make_repo(self.root, with_origin=False)
        gitops.create_branch(repo, "masflow/HU-5", "main")
        (repo / "c.txt").write_text("c\n", encoding="utf-8")
        failed = gitops.commit_slice(repo, "masflow/HU-5", "HU-5", "1", "x", ["c.txt"], lambda name: (False, "syntax error"))
        self.assertEqual(failed["status"], "rejected")

        def formatter(name: str):
            (repo / name).write_text("formatted\n", encoding="utf-8")
            return True, ""
        done = gitops.commit_slice(repo, "masflow/HU-5", "HU-5", "1", "x", ["c.txt"], formatter)
        self.assertEqual((done["status"], done["data"]["formatted"]), ("success", ["c.txt"]))
        self.assertEqual(sh(repo, "git", "show", "HEAD:c.txt"), "formatted")

    def test_merge_needs_validation_a_pushed_branch_and_an_unmoved_main(self):
        repo = make_repo(self.root)
        branch = "masflow/HU-6"
        gitops.create_branch(repo, branch, "main")
        (repo / "d.txt").write_text("d\n", encoding="utf-8")
        gitops.commit_slice(repo, branch, "HU-6", "1", "x", ["d.txt"])
        self.assertEqual(gitops.merge_story(repo, branch, "main", "HU-6", "T")["status"], "needs_human")
        not_pushed = gitops.merge_story(repo, branch, "main", "HU-6", "T", validated=True, use_gh=False)
        self.assertIn("push_branch first", not_pushed["summary"])
        gitops.push_branch(repo, branch)

        other = self.root / "other"
        sh(self.root, "git", "clone", "-q", str(self.root / "origin.git"), "other")
        sh(other, "git", "config", "user.email", "o@example.com")
        sh(other, "git", "config", "user.name", "Other")
        (other / "e.txt").write_text("e\n", encoding="utf-8")
        sh(other, "git", "add", "e.txt")
        sh(other, "git", "commit", "-q", "-m", "someone else")
        sh(other, "git", "push", "-q", "origin", "main")

        moved = gitops.merge_story(repo, branch, "main", "HU-6", "T", validated=True, use_gh=False)
        self.assertEqual(moved["status"], "needs_human")
        self.assertIn("moved", moved["summary"])
        self.assertTrue(gitops.branch_exists(repo, branch))

    def test_rollback_reverts_the_slice_commits(self):
        repo = make_repo(self.root, with_origin=False)
        branch = "masflow/HU-7"
        gitops.create_branch(repo, branch, "main")
        (repo / "f.txt").write_text("f\n", encoding="utf-8")
        commit = gitops.commit_slice(repo, branch, "HU-7", "1", "x", ["f.txt"])["data"]["commit"]
        self.assertEqual(gitops.rollback_slice(repo, branch, [commit])["status"], "success")
        self.assertFalse((repo / "f.txt").exists())


class RunsTest(unittest.TestCase):
    def test_extract_failures_from_common_runners(self):
        output = "\n".join([
            "There were 2 failures:",
            "1) Tests\\Feature\\FooTest::test_it_works",
            "2) Tests\\Unit\\BarTest::test_edge with data set \"empty\" ('')",
            "   \x1b[41;1m FAILED \x1b[0m Tests\\Feature\\BazTest > it does a thing                       QueryException",
            "FAILED tests/test_api.py::test_login - AssertionError: nope",
            "  ● checkout › applies the discount",
            "Tests: 3 failed, 120 passed",
        ])
        self.assertEqual(runs.extract_failures(output), [
            "Tests\\Feature\\BazTest > it does a thing", "Tests\\Feature\\FooTest::test_it_works",
            "Tests\\Unit\\BarTest::test_edge", "checkout › applies the discount", "tests/test_api.py::test_login"])

    def test_junit_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "junit.xml"
            report.write_text('<testsuites><testsuite><testcase classname="A" name="ok"/>'
                              '<testcase classname="A" name="bad"><failure>x</failure></testcase>'
                              '<testcase classname="B" name="boom"><error>y</error></testcase></testsuite></testsuites>', encoding="utf-8")
            self.assertEqual(runs.junit_failures(report), ["A::bad", "B::boom"])
            self.assertIsNone(runs.junit_failures(Path(tmp) / "missing.xml"))

    def test_run_checks_filters_files_and_reports_failures(self):
        calls = []

        def fake(command: str, timeout: int):
            calls.append(command)
            return (1, "error on line 3") if "stan" in command else (0, "")
        project = {"name": "app", "slice_checks": [
            "fmt --test {files}",
            {"run": "stan {files}", "ext": [".php"], "under": ["app/"]},
            {"run": "eslint {files}", "ext": [".js"]},
        ]}
        result = runs.run_checks(project, lambda text: text, ["app/A b.php", "tests/ATest.php"], fake)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(calls, ["fmt --test 'app/A b.php' tests/ATest.php", "stan 'app/A b.php'"])
        self.assertEqual([c["result"] for c in result["data"]["checks"]], ["pass", "fail", "skipped"])

    def test_run_checks_without_configuration_lists_manual_checks(self):
        result = runs.run_checks({"name": "app", "checks": ["lint <files>"]}, lambda text: text, ["a"])
        self.assertEqual((result["status"], result["data"]["not_configured"], result["data"]["manual_checks"]), ("warnings", True, ["lint <files>"]))

    def test_verify_project_compares_with_the_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = {"name": "app", "tests": {"full": "run"}}
            output = "1) FooTest::test_old\n2) FooTest::test_new\n"
            red = runs.verify_project(project, lambda t: t, ["FooTest::test_old", "FooTest::test_gone"], Path(tmp) / "app.log", lambda c, t: (1, output))
            self.assertEqual((red["result"], red["regressions"], red["baseline_fixed"]), ("red", ["FooTest::test_new"], ["FooTest::test_gone"]))
            self.assertEqual((Path(tmp) / "app.log").read_text(encoding="utf-8"), output)
            green = runs.verify_project(project, lambda t: t, ["FooTest::test_old", "FooTest::test_new"], Path(tmp) / "app.log", lambda c, t: (1, output))
            self.assertEqual(green["result"], "green")
            unreadable = runs.verify_project(project, lambda t: t, [], Path(tmp) / "app.log", lambda c, t: (2, "Segmentation fault"))
            self.assertEqual(unreadable["result"], "error")


FIXTURES = Path(__file__).resolve().parent / "fixtures"
CORE_BASELINE = [  # real contents of baseline.json (mudrais) on 2026-11-29
    "Tests\\Feature\\Ai\\AiModelSeparationByPurposeTest > fallback to con…",
    "Tests\\Feature\\HubAuthTest > login authenticates and redirects to…",
    "Tests\\Unit\\Ai\\Agents\\ContextOptimizerAgentTest > does not fallbac…",
    "Tests\\Unit\\Ai\\Agents\\ContextOptimizerAgentTest > fallback model i…",
    "Tests\\Unit\\Ai\\OpenAiCompatibleChatGatewayTest > non streaming err…",
    "Tests\\Unit\\HorizonConfigTest > supervisor index max processes res…",
]
ENTERPRISE_BASELINE = ["Mudrais\\Enterprise\\Tests\\Feature\\Shopify\\ShopifyAppTest > shopify…"]
PROVISION = "Mudrais\\Enterprise\\Tests\\Feature\\Domains\\Saas\\Actions\\ProvisionTenantFromPlatformTest"


class VerifyParserTest(unittest.TestCase):
    """verify fails closed: the `Tests:` summary count, truncated names and the exit code decide, not only parsed names."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log = Path(self._tmp.name) / "app.log"
        self.project = {"name": "app", "tests": {"full": "run"}}

    def verify(self, output: str, baseline: list[str], code: int = 1) -> dict:
        return runs.verify_project(self.project, lambda t: t, baseline, self.log, lambda c, t: (code, output))

    @staticmethod
    def laravel(failed_lines: list[str], summary: str) -> str:
        return "\n".join(failed_lines + ["", f"  Tests:    {summary}", "  Duration: 1.00s"])

    def test_summary_count_is_read_wherever_failed_sits_in_the_list(self):
        for summary, expected in [("1 deprecated, 19 failed, 2 warnings, 1 skipped, 1425 passed (9357 assertions)", 19),
                                  ("3 failed, 120 passed (400 assertions)", 3), ("120 passed (400 assertions)", None)]:
            self.assertEqual(runs.parse_summary(f"\x1b[90mTests:\x1b[39m    {summary}\n"), (True, expected))
        self.assertEqual(runs.parse_summary("no summary here"), (False, None))

    def test_truncated_class_line_is_recognised_and_attributed_to_its_class(self):
        output = "\n".join([
            "   FAIL  Tests\\Unit\\FooServiceTest",
            "  ⨯ first case                      0.01s",
            "  ✓ fine case",
            "  ⨯ second case",
            "   PASS  Tests\\Unit\\Other",
            "  ⨯ not under a FAIL header",
            "   FAILED  Tests\\Unit\\FooServic…  BadMethodCallException",
            "   FAILED  Tests\\Unit\\FooServic…  BadMethodCallException",
        ])
        self.assertEqual(runs.extract_failures(output), ["Tests\\Unit\\FooServiceTest > first case",
                                                          "Tests\\Unit\\FooServiceTest > second case"])

    def test_truncated_line_without_a_unique_class_stays_unattributed(self):
        output = "\n".join(["   FAIL  Tests\\Unit\\FooATest", "  ⨯ a", "   FAIL  Tests\\Unit\\FooBTest", "  ⨯ b",
                            "   FAILED  Tests\\Unit\\Foo…", "   FAILED  Tests\\Unit\\Nowhere…"])
        self.assertEqual(runs.extract_failures(output), [])
        result = self.verify(self.laravel(output.splitlines(), "2 failed, 5 passed"), [])
        self.assertEqual((result["failed"], result["summary_failed"], result["unattributed"], result["result"]),
                         ([], 2, 2, "red"))

    def test_class_headers_never_duplicate_a_failure_already_named(self):
        output = "\n".join(["   FAIL  Tests\\Unit\\BarTest", "  ⨯ named case",
                            "   FAILED  Tests\\Unit\\BarTest > named case…   ", "   FAILED  Tests\\Unit\\Bar…"])
        self.assertEqual(runs.extract_failures(output), ["Tests\\Unit\\BarTest > named case…"])

    def test_unattributed_above_baseline_count_is_red_even_when_every_name_is_known(self):
        known = ["Tests\\A > one…", "Tests\\A > two…"]
        output = self.laravel(["   FAILED  Tests\\A > one…   ", "   FAILED  Tests\\A > two…   ",
                               "   FAILED  Tests\\Hidden…  Exception"], "3 failed, 9 passed")
        result = self.verify(output, known)
        self.assertEqual((result["regressions"], result["summary_failed"], result["unattributed"], result["result"]),
                         ([], 3, 1, "red"))

    def test_summary_not_above_baseline_count_stays_as_today_and_reports_unattributed(self):
        known = ["Tests\\A > one…", "Tests\\A > two…", "Tests\\A > three…"]
        output = self.laravel(["   FAILED  Tests\\A > one…   ", "   FAILED  Tests\\Hidden…  Exception"], "2 failed, 9 passed")
        result = self.verify(output, known)
        self.assertEqual((result["result"], result["unattributed"], result["regressions"]), ("green", 1, []))

    def test_a_parsed_name_missing_from_the_baseline_is_red_and_named(self):
        result = self.verify(self.laravel(["   FAILED  Tests\\A > brand new…   "], "1 failed, 9 passed"), CORE_BASELINE)
        self.assertEqual((result["result"], result["regressions"], result["unattributed"]), ("red", ["Tests\\A > brand new…"], 0))

    def test_non_zero_exit_without_a_summary_line_is_error(self):
        self.assertEqual(self.verify("Segmentation fault", [])["result"], "error")
        self.assertEqual(self.verify("PHP Fatal error: boom", CORE_BASELINE, code=255)["result"], "error")

    def test_non_zero_exit_without_known_failures_is_never_green(self):
        """A non-zero exit that no known failure explains is red. AC5 takes precedence for known reds: names within the
        baseline count stay green on exit 1 (see test_summary_not_above_baseline_count_stays_as_today...)."""
        no_count = self.verify("  Tests:    120 passed (400 assertions)", [], code=1)
        self.assertEqual((no_count["result"], no_count["summary_failed"], no_count["failed"]), ("red", None, []))
        unexplained = self.verify(self.laravel([], "7 failed, 9 passed"), CORE_BASELINE, code=1)
        self.assertEqual((unexplained["result"], unexplained["unattributed"]), ("red", 7))

    def test_summary_failures_with_zero_parsed_names_are_red_even_within_the_baseline_count(self):
        blind = self.verify(self.laravel([], "2 failed, 9 passed"), CORE_BASELINE, code=1)
        self.assertEqual((blind["result"], blind["failed"], blind["unattributed"]), ("red", [], 2))
        zero_exit = self.verify(self.laravel([], "2 failed, 9 passed"), CORE_BASELINE, code=0)
        self.assertEqual((zero_exit["result"], zero_exit["unattributed"]), ("red", 2))

    def test_a_countless_later_summary_line_never_hides_the_failure_count(self):
        self.assertEqual(runs.parse_summary("  Tests:    9 failed\n  Tests:    done"), (True, 9))
        self.assertEqual(runs.parse_summary("  Tests:    3 failed, 1 passed\n  Tests:    9 failed"), (True, 9))
        self.assertEqual(runs.parse_summary("  Tests:    9 failed\n  Tests:    3 failed"), (True, 9))
        self.assertEqual(runs.parse_summary("  Tests:    done"), (True, None))
        blind = self.verify("  Tests:    9 failed\n  Tests:    done", CORE_BASELINE, code=1)
        self.assertEqual(blind["result"], "red")

    def test_very_long_lines_are_skipped_quickly_and_do_not_change_the_result(self):
        import time
        output = "\n".join(["   FAIL  Tests\\A", "  ⨯ " + "x" * 100000 + " " * 8000, "  ⨯ real case",
                            "   FAILED  Tests\\A…", "  Tests:    " + "9" * 100000 + " failed", "  Tests:    1 failed, 2 passed"])
        started = time.monotonic()
        failures, summary = runs.extract_failures(output), runs.parse_summary(output)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(failures, ["Tests\\A > real case"])
        self.assertEqual(summary, (True, 1))

    def test_zero_exit_with_no_failures_is_green(self):
        result = self.verify("  Tests:    120 passed (400 assertions)", [], code=0)
        self.assertEqual((result["result"], result["failed"], result["unattributed"]), ("green", [], 0))

    def test_names_with_a_separator_are_byte_identical_to_the_baseline_strings(self):
        output = self.laravel([f"   \x1b[41;1m FAILED \x1b[49;22m \x1b[1m{name.split(' > ')[0]}\x1b[22m \x1b[90m>\x1b[39m "
                               f"{name.split(' > ')[1]}   " for name in CORE_BASELINE], "6 failed, 9 passed")
        self.assertEqual(runs.extract_failures(output), sorted(CORE_BASELINE))
        result = self.verify(output, CORE_BASELINE)
        self.assertEqual((result["result"], result["regressions"], result["baseline_fixed"], result["unattributed"]), ("green", [], [], 0))

    def replay(self, name: str, baseline: list[str]) -> dict:
        return self.verify((FIXTURES / name).read_text(encoding="utf-8"), baseline)

    def test_replay_2026_11_29_core_is_red_with_every_failure_named(self):
        output = (FIXTURES / "verify_2026-11-29_core.txt").read_text(encoding="utf-8")
        self.assertIn("\x1b[", output)
        result = self.replay("verify_2026-11-29_core.txt", CORE_BASELINE)
        self.assertEqual((result["result"], result["summary_failed"], len(result["failed"]), result["unattributed"]), ("red", 19, 19, 0))
        self.assertTrue(set(CORE_BASELINE) <= set(result["failed"]))
        self.assertEqual(len(result["regressions"]), 13)
        self.assertIn("Tests\\Unit\\Search\\CrossEntitySearchServiceTest > reference weights cast to float", result["failed"])
        self.assertIn("Tests\\Feature\\Indexing\\IndexContextJobFastPathTest > pre generated text skips gatekeeper and optimizer",
                      result["failed"])
        accepted = self.verify(output, result["failed"])  # after the Human accepts the parsed names the run is stable
        self.assertEqual((accepted["result"], accepted["regressions"]), ("green", []))

    def test_replay_2026_11_29_enterprise_is_red_with_two_named_failures(self):
        result = self.replay("verify_2026-11-29_enterprise.txt", ENTERPRISE_BASELINE)
        self.assertEqual((result["result"], result["summary_failed"], result["unattributed"]), ("red", 2, 0))
        self.assertEqual(result["failed"], [f"{PROVISION} > provisions new tenant with correct user and credits",
                                             f"{PROVISION} > uses synthetic email if email is taken"])


class StatsTest(unittest.TestCase):
    EVENTS = [
        {"ts": "2026-01-01T10:00:00+00:00", "story": "HU-1", "track": "full", "agent": "planner", "status": "success"},
        {"ts": "2026-01-01T11:00:00+00:00", "story": "HU-1", "agent": "guard", "mode": "code_audit", "status": "rejected", "slice": "1"},
        {"ts": "2026-01-01T11:30:00+00:00", "story": "HU-1", "agent": "guard", "mode": "code_audit", "status": "success", "slice": "1"},
        {"ts": "2026-01-01T12:00:00+00:00", "story": "HU-1", "agent": "orchestrator", "status": "success", "slice": "1", "slice_status": "closed"},
        {"ts": "2026-01-01T12:10:00+00:00", "story": "HU-1", "agent": "masflow", "mode": "commit_slice", "status": "success"},
        {"ts": "2026-01-01T12:30:00+00:00", "story": "HU-1", "agent": "masflow", "mode": "checks", "status": "success"},
    ]

    def test_story_and_gate_stats(self):
        story = stats.story_stats(self.EVENTS)[0]
        self.assertEqual((story["story"], story["track"], story["lead_hours"], story["rejected"], story["slices_closed"]), ("HU-1", "full", 2.5, 1, 1))
        gates = {g["gate"]: g for g in stats.gate_stats(self.EVENTS)}
        self.assertEqual(set(gates), {"guard code_audit", "masflow checks"})
        self.assertEqual((gates["guard code_audit"]["runs"], gates["guard code_audit"]["reject_rate"]), (2, 0.5))

    def test_log_stats_reads_execution_log_lines(self):
        body = "- 2026-01-01 guard:code_audit rejected — x\n- 2026-01-01 planner success — y\n- 2026-01-01 10:00 guard warnings — z\nnot a line\n"
        result = stats.log_stats(body)
        self.assertEqual(result["statuses"], {"rejected": 1, "success": 1, "warnings": 1})
        self.assertEqual(result["agents"]["planner"], 1)

    def test_transcript_stats_excludes_long_pauses(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "session" / "subagents"
            directory.mkdir(parents=True)
            (directory / "agent-1.meta.json").write_text(json.dumps({"agentType": "architect"}), encoding="utf-8")
            lines = [
                {"timestamp": "2026-01-01T10:00:00Z", "type": "user", "message": {"content": "go"}},
                {"timestamp": "2026-01-01T10:02:00Z", "type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 50}}},
                {"timestamp": "2026-01-01T10:02:00Z", "type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 50}}},
                {"timestamp": "2026-01-01T12:00:00Z", "type": "user", "message": {"content": "tool result"}},
                {"timestamp": "2026-01-01T12:01:00Z", "type": "assistant", "message": {"id": "m2", "usage": {"input_tokens": 2000, "output_tokens": 10}}},
            ]
            (directory / "agent-1.jsonl").write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
            report = stats.transcript_stats(Path(tmp))
        row = report["agents"][0]
        self.assertEqual((row["agent"], row["runs"], row["active_min"], row["avg_peak_context"], row["avg_output_tokens"]), ("architect", 1, 3.0, 2000, 60))
        self.assertEqual(report["idle_hours"], 2.0)


class CliCase(unittest.TestCase):
    """End-to-end through masflow.main() in a throwaway workspace (no tests of its own)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = make_repo(Path(self.tmp.name), with_origin=False)
        self.run_cli("init", "--yes")

    def run_cli(self, *args: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        argv = sys.argv
        sys.argv = ["masflow.py", "--workspace", str(self.root), *args]
        code = 0
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                masflow.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
        finally:
            sys.argv = argv
        return code, out.getvalue() + err.getvalue()

    def handoff(self) -> str:
        return (self.root / ".masflow" / "handoff.md").read_text(encoding="utf-8")


class CliTest(CliCase):
    def test_init_creates_a_workspace_that_passes_check(self):
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertIn("masflow check: OK", output)

    def test_story_runs_end_to_end_without_an_agent(self):
        code, output = self.run_cli("log", "--agent", "planner", "--status", "success", "--message", "story written",
                                    "--set", "story=HU-1", "--set", "title=Demo: a title", "--set", "track=standard",
                                    "--set", "phase=4", "--set", "status=in_progress", "--set", "current_slice=1")
        self.assertEqual(code, 0, output)
        handoff = self.root / ".masflow" / "handoff.md"
        handoff.write_text(with_plan(self.handoff()), encoding="utf-8")
        slices = self.root / ".masflow" / "slices"
        slices.mkdir()
        (slices / "slice-1.md").write_text("# Slice 1\n", encoding="utf-8")

        self.assertEqual(self.run_cli("git", "create-branch", "--project", "app")[0], 0)
        (self.root / "feature.txt").write_text("x\n", encoding="utf-8")
        code, output = self.run_cli("git", "commit-slice", "--project", "app", "--slice", "1", "--message", "feature", "--files", "feature.txt")
        self.assertEqual(code, 0, output)
        code, output = self.run_cli("checks", "--project", "app", "--slice", "1", "--files", "feature.txt")
        self.assertTrue(json.loads(output)["data"]["not_configured"])
        self.run_cli("log", "--agent", "orchestrator", "--status", "success", "--message", "closed", "--slice", "1", "--slice-status", "closed")

        meta, body = masflow.split_front_matter(self.handoff())
        rows = {row["#"]: row for row in state.slice_rows(body)}
        self.assertEqual((rows["1"]["Status"], rows["1"]["Branch"]), ("closed", "masflow/HU-1"))
        self.assertEqual((meta["story"], meta["title"], meta["updated_by"]), ("HU-1", "Demo: a title", "orchestrator"))
        self.assertIn("masflow:commit_slice success", body)

        code, output = self.run_cli("git", "merge-story", "--project", "app")
        self.assertEqual((code, json.loads(output)["status"]), (3, "needs_human"))
        code, output = self.run_cli("git", "merge-story", "--project", "app", "--validated")
        self.assertEqual(code, 0, output)
        self.assertEqual(gitops.current_branch(self.root), "main")

        code, output = self.run_cli("archive-story")
        self.assertEqual(code, 0, output)
        self.assertEqual(masflow.split_front_matter(self.handoff())[0]["status"], "idle")
        self.assertTrue((self.root / ".masflow" / "archive" / "HU-1" / "slices" / "slice-1.md").exists())
        self.assertEqual(self.run_cli("archive-story")[0], 1)

        code, output = self.run_cli("stats", "--json", "--transcripts", str(self.root / "none"))
        report = json.loads(output)
        self.assertEqual(report["stories"][0]["story"], "HU-1")
        self.assertEqual(report["stories"][0]["slices_closed"], 1)
        self.assertIsNone(report["transcripts"])

    def test_check_fails_when_a_budget_is_exceeded(self):
        handoff = self.root / ".masflow" / "handoff.md"
        handoff.write_text(self.handoff().replace("## 1. User Story", "## 1. User Story\n" + "word " * 3000), encoding="utf-8")
        code, output = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("budget: handoff §1 User Story", output)

    def test_agent_skills_are_preloaded_and_must_be_installed(self):
        config_file = self.root / "masflow.config.json"
        config = json.loads(config_file.read_text(encoding="utf-8"))
        config.setdefault("claude_code", {})["agent_skills"] = {"executor": ["web-guide"]}
        config_file.write_text(json.dumps(config), encoding="utf-8")

        code, output = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("skill 'web-guide' is not installed", output)

        skill = self.root / ".claude" / "skills" / "web-guide"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: web-guide\ndescription: x\n---\n", encoding="utf-8")
        self.assertEqual(self.run_cli("sync")[0], 0)
        self.assertIn("skills:\n  - web-guide\nmodel:", (self.root / ".claude" / "agents" / "executor.md").read_text(encoding="utf-8"))
        self.assertNotIn("skills:", (self.root / ".claude" / "agents" / "tester.md").read_text(encoding="utf-8"))
        self.assertTrue((skill / "SKILL.md").exists(), "sync must never remove a hand-installed skill")
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)

    def _set_config(self, **changes) -> None:
        config_file = self.root / "masflow.config.json"
        config = json.loads(config_file.read_text(encoding="utf-8"))
        for key, value in changes.items():
            if value is None:
                config.pop(key, None)
            else:
                config[key] = value
        config_file.write_text(json.dumps(config), encoding="utf-8")

    def _state_tree(self) -> dict[str, bytes]:
        state_dir = self.root / ".masflow"
        return {str(p.relative_to(state_dir)): p.read_bytes() if p.is_file() else b""
                for p in sorted(state_dir.rglob("*"))}

    def _big_history(self, size: int = 40000) -> Path:
        history = self.root / ".masflow" / "history.md"
        history.write_text("# History\n\n## Big section\n" + "x" * size + "\n", encoding="utf-8")
        return history

    def test_check_reports_state_file_budgets(self):
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertIn("masflow check: OK", output)
        self.assertIn("state-file budgets:", output)
        for name in ("core_architecture.md", "product_map.md", "functional_map.md", "repository_map.md",
                     "lessons.md", "history.md"):
            self.assertRegex(output, rf"{name}: \d+ B, budget \d+ B \(default\)")
        (self.root / ".masflow" / "history.md").unlink()
        code, output = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("history.md: absent", output)
        self.assertIn("missing state file", output)

    def test_check_warns_on_state_budget_without_failing(self):
        self._big_history()
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertIn("masflow check: warnings", output)
        self.assertIn("## Big section", output)

    def test_state_budget_warning_leaves_other_problems_unchanged(self):
        self._big_history()
        self._set_config(phases=["a", "a"])
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("config.phases:", output)
        problem_lines = output.split("masflow check: problems found", 1)[1]
        self.assertNotIn("state budget", problem_lines)

    def test_check_fails_on_state_budget_when_strict(self):
        history = self._big_history()
        self._set_config(state_budgets={"strict": True})
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("masflow check: problems found", output)
        self.assertIn(f"history.md is {history.stat().st_size} B", output)
        self.assertIn("32768", output)

    def test_check_fails_closed_on_bad_state_budget_config(self):
        self._set_config(state_budgets={"lessons.md": "10"})
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("config.state_budgets", output)
        self.assertIn("lessons.md", output)

    def _lessons_with_log_line(self) -> Path:
        lessons = self.root / ".masflow" / "lessons.md"
        lessons.write_text(lessons.read_text(encoding="utf-8").rstrip("\n") + "\n- 2026-01-01 HU-1 slice 1 — guard: cause\n",
                           encoding="utf-8")
        return lessons

    def test_lessons_rotate_cli_dry_run_and_apply(self):
        lessons = self._lessons_with_log_line()
        before = lessons.read_bytes()
        code, output = self.run_cli("lessons-rotate")
        self.assertEqual(code, 0, output)
        self.assertFalse(json.loads(output)["data"]["applied"])
        self.assertEqual(lessons.read_bytes(), before)
        code, output = self.run_cli("lessons-rotate", "--apply")
        self.assertEqual(code, 0, output)
        self.assertTrue(json.loads(output)["data"]["applied"])
        archive = self.root / ".masflow" / "lessons_archive.md"
        self.assertIn("HU-1 slice 1 — guard: cause", archive.read_text(encoding="utf-8"))

    def test_lessons_rotate_cli_refusal_exit_code(self):
        self._lessons_with_log_line()
        target = self.root / "elsewhere.md"
        target.write_text("x\n", encoding="utf-8")
        (self.root / ".masflow" / "lessons_archive.md").symlink_to(target)
        code, output = self.run_cli("lessons-rotate", "--apply")
        self.assertEqual(code, masflow.EXIT_CODES["rejected"], output)
        envelope, _ = json.JSONDecoder().raw_decode(output[output.index("{"):])
        self.assertEqual(envelope["status"], "rejected")

    def test_new_modules_are_imported_lazily(self):
        source = (Path(masflow.__file__)).read_text(encoding="utf-8")
        for module in ("statebudget", "lessonsrotate", "areafiles", "areaglobs"):
            self.assertNotRegex(source, rf"(?m)^(import|from) {module}\b")

    def test_check_reports_bad_phases(self):
        for bad in (["a", "a"], "a", []):
            self._set_config(phases=bad)
            code, output = self.run_cli("check")
            self.assertEqual(code, 1, bad)
            self.assertIn("config.phases:", output)
        self._set_config(phases=["a", "b"])
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self._set_config(phases=None)
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertNotIn("config.phases", output)

    def test_board_set_phase_uses_config_phases(self):
        self._set_config(phases=["cut"])
        self.assertEqual(self.run_cli("board", "add", "C-1", "--title", "T")[0], 0)
        card = self.root / ".masflow" / "cards" / "C-1.md"
        code, output = self.run_cli("board", "set", "C-1", "phase=cut")
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads(output)["status"], "success")
        before = card.read_bytes()
        code, output = self.run_cli("board", "set", "C-1", "phase=polish")
        self.assertEqual(code, 2, output)
        self.assertEqual(json.loads(output)["status"], "rejected")
        self.assertEqual(card.read_bytes(), before)
        self._set_config(phases=None)
        code, output = self.run_cli("board", "set", "C-1", "phase=cut")
        self.assertEqual(code, 2, output)

    def test_intake_cli_unmigrated_needs_human(self):
        before = self._state_tree()
        code, output = self.run_cli("intake")
        self.assertEqual(code, 3, output)
        self.assertEqual(json.loads(output)["status"], "needs_human")
        self.assertEqual(self._state_tree(), before)
        self.assertFalse((self.root / ".masflow" / "cards").exists())

    def test_intake_cli_migrated_success_read_only(self):
        import cardstore
        cards = self.root / ".masflow" / "cards"
        cards.mkdir()
        (cards / "view.json").write_text("{}", encoding="utf-8")
        (cards / "C-1.md").write_text(cardstore.format_card("C-1", "T", "ready", {}), encoding="utf-8")
        before = self._state_tree()
        code, output = self.run_cli("intake")
        self.assertEqual(code, 0, output)
        envelope = json.loads(output)
        self.assertEqual(envelope["status"], "success")
        self.assertEqual([c["id"] for c in envelope["data"]["cards"]], ["C-1"])
        self.assertEqual(self._state_tree(), before)

    def test_template_config_phases_are_valid(self):
        import cardfields
        template = json.loads((Path(masflow.__file__).resolve().parent.parent / "templates" / "masflow.config.json")
                              .read_text(encoding="utf-8"))
        self.assertEqual(template["phases"], ["foundations", "cut", "polish"])
        self.assertEqual(cardfields.phases_problems(template["phases"]), [])

    def test_log_rejects_unknown_keys_and_statuses(self):
        self.assertEqual(self.run_cli("log", "--agent", "x", "--status", "success", "--message", "m", "--set", "colour=red")[0], 1)
        self.assertEqual(self.run_cli("log", "--agent", "x", "--status", "done", "--message", "m")[0], 2)

    def test_verify_writes_the_log_and_accepts_a_baseline(self):
        config_file = self.root / "masflow.config.json"
        config = json.loads(config_file.read_text(encoding="utf-8"))
        config["projects"][0]["tests"]["full"] = "echo '1) FooTest::test_red'; exit 1"
        config_file.write_text(json.dumps(config), encoding="utf-8")

        code, output = self.run_cli("verify")
        result = json.loads(output)
        self.assertEqual((code, result["status"]), (2, "rejected"))
        self.assertEqual(result["data"]["projects"][0]["regressions"], ["FooTest::test_red"])

        code, output = self.run_cli("verify", "--accept-baseline")
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads((self.root / ".masflow" / "baseline.json").read_text(encoding="utf-8")), {"app": ["FooTest::test_red"]})
        code, output = self.run_cli("verify")
        self.assertEqual((code, json.loads(output)["status"]), (0, "success"))
        log = (self.root / ".masflow" / "verify_log.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(log[0], "# Verify log")
        self.assertIn(" red — ", log[1])
        self.assertIn(" green — ", log[-1])
        self.assertIn("regressions: 0", log[-1])

    def test_verify_text_states_the_summary_count_and_the_unattributed_number(self):
        config_file = self.root / "masflow.config.json"
        config = json.loads(config_file.read_text(encoding="utf-8"))
        config["projects"][0]["tests"]["full"] = ("echo '   FAILED  Tests\\A > x…'; echo '   FAILED  Tests\\Hidden…'; "
                                                   "echo '  Tests:    2 failed, 3 passed'; exit 1")
        config_file.write_text(json.dumps(config), encoding="utf-8")
        (self.root / ".masflow" / "baseline.json").write_text(json.dumps({"app": ["Tests\\A > x…"]}), encoding="utf-8")

        code, output = self.run_cli("verify")
        result = json.loads(output)
        project = result["data"]["projects"][0]
        self.assertEqual((code, result["status"], project["result"]), (2, "rejected", "red"))
        self.assertEqual((project["summary_failed"], project["unattributed"], project["regressions"]), (2, 1, []))
        self.assertIn("failed 2 (parsed 1, unattributed 1, baseline 1,", result["handoff_log"])
        self.assertIn("1 unattributed failure(s)", result["summary"])
        log = (self.root / ".masflow" / "verify_log.md").read_text(encoding="utf-8").splitlines()
        self.assertIn(" red — ", log[-1])
        self.assertIn("unattributed 1", log[-1])

    def test_verify_text_shows_baseline_not_failing_next_to_unattributed(self):
        config_file = self.root / "masflow.config.json"
        config = json.loads(config_file.read_text(encoding="utf-8"))
        config["projects"][0]["tests"]["full"] = ("echo '   FAILED  Tests\\A > x…'; echo '   FAILED  Tests\\Hidden…'; "
                                                   "echo '  Tests:    2 failed, 3 passed'; exit 1")
        config_file.write_text(json.dumps(config), encoding="utf-8")
        (self.root / ".masflow" / "baseline.json").write_text(json.dumps({"app": ["Tests\\A > x…", "Tests\\B > gone"]}), encoding="utf-8")

        code, output = self.run_cli("verify")
        result = json.loads(output)
        self.assertEqual(result["data"]["projects"][0]["baseline_fixed"], ["Tests\\B > gone"])
        self.assertIn("failed 2 (parsed 1, unattributed 1, baseline 2, baseline not failing 1,", result["handoff_log"])


class RegressionTest(unittest.TestCase):
    """Bugs found reviewing the pipeline commands."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_commit_slice_leaves_what_the_human_had_staged_out_of_the_commit(self):
        repo = make_repo(self.root, with_origin=False)
        (repo / "old.txt").write_text("old\n", encoding="utf-8")
        sh(repo, "git", "add", "old.txt")
        sh(repo, "git", "commit", "-q", "-m", "old")
        gitops.create_branch(repo, "masflow/HU-1", "main")
        (repo / "human.txt").write_text("staged by the human\n", encoding="utf-8")
        sh(repo, "git", "add", "human.txt")
        (repo / "a.txt").write_text("a\n", encoding="utf-8")
        (repo / "old.txt").unlink()
        result = gitops.commit_slice(repo, "masflow/HU-1", "HU-1", "1", "slice", ["a.txt", "old.txt"])
        self.assertIn(result["status"], ("success", "warnings"), result)
        self.assertEqual(sorted(sh(repo, "git", "show", "--name-only", "--format=", "HEAD").split()), ["a.txt", "old.txt"])
        self.assertIn("human.txt", sh(repo, "git", "diff", "--cached", "--name-only"))

    def test_commit_slice_with_only_foreign_staged_changes_commits_nothing(self):
        repo = make_repo(self.root, with_origin=False)
        gitops.create_branch(repo, "masflow/HU-1", "main")
        (repo / "human.txt").write_text("x\n", encoding="utf-8")
        sh(repo, "git", "add", "human.txt")
        result = gitops.commit_slice(repo, "masflow/HU-1", "HU-1", "1", "slice", ["README.md"])
        self.assertEqual(result["status"], "error")

    def test_create_branch_starts_from_the_newest_main(self):
        repo = make_repo(self.root)
        other = self.root / "other"
        sh(self.root, "git", "clone", "-q", str(self.root / "origin.git"), "other")
        sh(other, "git", "config", "user.email", "o@example.com")
        sh(other, "git", "config", "user.name", "Other")
        (other / "new.txt").write_text("n\n", encoding="utf-8")
        sh(other, "git", "add", "new.txt")
        sh(other, "git", "commit", "-q", "-m", "someone else")
        sh(other, "git", "push", "-q", "origin", "main")
        self.assertEqual(gitops.create_branch(repo, "masflow/HU-2", "main")["status"], "success")
        self.assertTrue((repo / "new.txt").exists())

    def test_failed_merge_returns_to_the_story_branch(self):
        repo = make_repo(self.root, with_origin=False)
        gitops.create_branch(repo, "masflow/HU-1", "main")
        (repo / "a.txt").write_text("a\n", encoding="utf-8")
        gitops.commit_slice(repo, "masflow/HU-1", "HU-1", "1", "a", ["a.txt"])
        sh(repo, "git", "checkout", "-q", "main")
        (repo / "b.txt").write_text("b\n", encoding="utf-8")
        sh(repo, "git", "add", "b.txt")
        sh(repo, "git", "commit", "-q", "-m", "main moved")
        sh(repo, "git", "checkout", "-q", "masflow/HU-1")
        result = gitops.merge_story(repo, "masflow/HU-1", "main", "HU-1", "T", validated=True, use_gh=False)
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(gitops.current_branch(repo), "masflow/HU-1")

    def test_merge_story_through_a_pull_request(self):
        """The `gh` path, with a stand-in `gh` that merges the branch on the remote like GitHub would."""
        repo = make_repo(self.root)
        branch = "masflow/HU-9"
        gitops.create_branch(repo, branch, "main")
        (repo / "a.txt").write_text("a\n", encoding="utf-8")
        gitops.commit_slice(repo, branch, "HU-9", "1", "a", ["a.txt"])
        self.assertEqual(gitops.push_branch(repo, branch)["status"], "success")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        calls = self.root / "gh_calls"
        stub = bin_dir / "gh"
        stub.write_text(f"""#!/bin/sh
echo "$@" >> {calls}
case "$1 $2" in
  "auth status") exit 0 ;;
  "pr create") echo "https://example.test/pr/1" ;;
  "pr merge")
    work=$(mktemp -d) && git clone -q {self.root / "origin.git"} "$work/c" && cd "$work/c" \
      && git -c user.email=gh@example.com -c user.name=gh merge -q --no-ff "origin/$3" -m "Merge pull request" \
      && git push -q origin main && git push -q origin --delete "$3" ;;
  *) exit 1 ;;
esac
""", encoding="utf-8")
        stub.chmod(0o755)
        import os
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{old_path}"
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        result = gitops.merge_story(repo, branch, "main", "HU-9", "Title", body="summary", validated=True)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["data"]["pr_url"], "https://example.test/pr/1")
        self.assertEqual(gitops.current_branch(repo), "main")
        self.assertTrue((repo / "a.txt").exists())
        self.assertFalse(gitops.branch_exists(repo, branch))
        log = calls.read_text(encoding="utf-8")
        self.assertIn("pr create --base main --head masflow/HU-9 --title HU-9: Title --body summary", log)
        self.assertIn("pr merge masflow/HU-9 --merge --delete-branch", log)

    def test_merge_story_stops_when_the_pull_request_cannot_be_merged(self):
        repo = make_repo(self.root)
        branch = "masflow/HU-9"
        gitops.create_branch(repo, branch, "main")
        (repo / "a.txt").write_text("a\n", encoding="utf-8")
        gitops.commit_slice(repo, branch, "HU-9", "1", "a", ["a.txt"])
        gitops.push_branch(repo, branch)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "gh"
        stub.write_text('#!/bin/sh\ncase "$1 $2" in "auth status") exit 0;; "pr create") echo url;; *) echo "branch protection" >&2; exit 1;; esac\n', encoding="utf-8")
        stub.chmod(0o755)
        import os
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{old_path}"
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        result = gitops.merge_story(repo, branch, "main", "HU-9", "Title", validated=True)
        self.assertEqual(result["status"], "needs_human")
        self.assertIn("branch protection", result["data"]["git_output"])
        self.assertEqual(gitops.current_branch(repo), branch)
        self.assertFalse((repo / "a.txt").exists() and gitops.current_branch(repo) == "main")

    def test_shell_timeout_kills_the_whole_process_tree(self):
        marker = self.root / "survived"
        code, output = runs.shell(f"(sleep 2; touch {marker}) & sleep 30", 1)
        self.assertEqual(code, runs.TIMEOUT_CODE)
        self.assertIn("timed out", output)
        import time
        time.sleep(2.5)
        self.assertFalse(marker.exists(), "a child of the timed-out command kept running")

    def test_verify_timeout_is_an_error_even_when_failures_match_the_baseline(self):
        project = {"name": "app", "tests": {"full": "run"}}
        fake = lambda command, timeout: (runs.TIMEOUT_CODE, "FAILED tests/test_a.py::test_x - boom\n[masflow] timed out after 1s")
        result = runs.verify_project(project, lambda s: s, ["tests/test_a.py::test_x"], self.root / "log", run=fake)
        self.assertEqual(result["result"], "error")

    def test_verify_ignores_a_junit_report_left_by_an_earlier_run(self):
        report = self.root / "junit.xml"
        report.write_text('<testsuite><testcase classname="A" name="old"><failure/></testcase></testsuite>', encoding="utf-8")
        project = {"name": "app", "tests": {"full": "run", "junit": str(report)}}
        result = runs.verify_project(project, lambda s: s, [], self.root / "log", run=lambda c, t: (0, "ok"))
        self.assertEqual((result["result"], result["failed"]), ("green", []))

    def test_fix_slices_do_not_count_against_the_story_size(self):
        rows = "".join(f"| {i} | s | app | closed |\n" for i in range(1, 7)) + "| fix-1 | findings | app | pending |\n"
        handoff = "---\nstory: HU-1\n---\n## 3. Technical Plan\n| # | Title | Project | Status |\n|---|---|---|---|\n" + rows + "## 4. Execution Log\n"
        state_dir = self.root / ".masflow"
        state_dir.mkdir()
        (state_dir / "handoff.md").write_text(handoff, encoding="utf-8")
        self.assertEqual([p for p in state.budget_problems(state_dir, {}) if "slices in the story" in p], [])
        text, found = state.set_slice_row(handoff, "fix-1", {"Status": "closed"})
        self.assertTrue(found)

    def test_parallel_log_calls_do_not_lose_lines(self):
        ws_root = make_repo(self.root, with_origin=False)
        cli = [sys.executable, str(Path(masflow.__file__)), "--workspace", str(ws_root)]
        subprocess.run([*cli, "init", "--yes"], capture_output=True, check=True)
        subprocess.run([*cli, "log", "--agent", "planner", "--status", "success", "--message", "start", "--set", "story=HU-1"],
                       capture_output=True, check=True)
        procs = [subprocess.Popen([*cli, "log", "--agent", "guard", "--status", "success", "--message", f"parallel {i}"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for i in range(12)]
        self.assertEqual([p.wait() for p in procs], [0] * 12)
        handoff = (ws_root / ".masflow" / "handoff.md").read_text(encoding="utf-8")
        self.assertEqual(sum("parallel " in line for line in handoff.splitlines()), 12)
        self.assertEqual(len(state.read_events(ws_root / ".masflow")), 14)

    def test_checks_skip_files_the_slice_deleted(self):
        ws_root = make_repo(self.root, with_origin=False)
        cli = [sys.executable, str(Path(masflow.__file__)), "--workspace", str(ws_root)]
        subprocess.run([*cli, "init", "--yes"], capture_output=True, check=True)
        config_file = ws_root / "masflow.config.json"
        config = json.loads(config_file.read_text(encoding="utf-8"))
        config["projects"][0]["slice_checks"] = ["cd {project} && ls {files}"]
        config_file.write_text(json.dumps(config), encoding="utf-8")
        proc = subprocess.run([*cli, "checks", "--project", "app", "--files", "README.md", "deleted.txt"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["data"]["files"], ["README.md"])

    def test_executor_self_check_does_not_write_the_handoff(self):
        ws_root = make_repo(self.root, with_origin=False)
        cli = [sys.executable, str(Path(masflow.__file__)), "--workspace", str(ws_root)]
        subprocess.run([*cli, "init", "--yes"], capture_output=True, check=True)
        subprocess.run([*cli, "log", "--agent", "planner", "--status", "success", "--message", "start", "--set", "story=HU-1"],
                       capture_output=True, check=True)
        before = (ws_root / ".masflow" / "handoff.md").read_text(encoding="utf-8")
        subprocess.run([*cli, "checks", "--no-log", "--project", "app", "--files", "README.md"], capture_output=True)
        self.assertEqual((ws_root / ".masflow" / "handoff.md").read_text(encoding="utf-8"), before)
        self.assertEqual(len(state.read_events(ws_root / ".masflow")), 2)
        for name in ("executor.md", "fixer.md"):
            self.assertIn("checks --no-log", (masflow.CORE_DIR / name).read_text(encoding="utf-8"), name)


class HygieneCliMixin:
    """Helpers shared by the hygiene CLI test classes; mixed in before `CliCase`."""

    CARD = "- [HU-9] A card without a track"

    def setUp(self):
        super().setUp()
        self.state_dir = self.root / ".masflow"
        self.baseline = self.state_dir / hygiene.BASELINE_NAME

    @contextlib.contextmanager
    def typed(self, text: str):
        with mock.patch.object(masflow, "terminal_attached", return_value=True), \
                mock.patch.object(sys, "stdin", io.StringIO(text)):
            yield

    def events(self) -> list[dict]:
        return state.read_events(self.state_dir)

    def set_board(self, *cards: str) -> None:
        board = (masflow.TEMPLATES_DIR / "board.md").read_text(encoding="utf-8")
        (self.state_dir / "board.md").write_text(board.replace("## Inbox\n", "## Inbox\n" + "\n".join(cards) + "\n"), encoding="utf-8")

    def set_config(self, change) -> None:
        path = self.root / masflow.CONFIG_NAME
        config = json.loads(path.read_text(encoding="utf-8"))
        change(config)
        path.write_text(json.dumps(config), encoding="utf-8")

    def start_story(self) -> None:
        code, output = self.run_cli("log", "--agent", "planner", "--status", "success", "--message", "start",
                                    "--set", "story=HU-1", "--set", "track=standard", "--set", "status=in_progress")
        self.assertEqual(code, 0, output)

    def snapshot(self) -> tuple[bytes, int, str]:
        return self.baseline.read_bytes(), len(self.events()), self.handoff()

    def archived(self) -> bool:
        return (self.state_dir / "archive" / "HU-1").exists()


class HygieneCliTest(HygieneCliMixin, CliCase):
    """The closure gate through the CLI: `hygiene`, the Human-only commands and the gated archive."""

    # AC7
    def test_hygiene_shows_every_rule_and_json_matches(self):
        code, text = self.run_cli("hygiene")
        self.assertEqual(code, 0, text)
        for rule in hygiene.RULES:
            self.assertIn(f"{rule}: on", text)
        self.assertEqual(text.splitlines()[-1], "hygiene: green")
        code, output = self.run_cli("hygiene", "--json")
        envelope = json.loads(output)
        self.assertEqual((code, envelope["status"]), (0, "success"))
        report, _ = masflow.hygiene_gate(masflow.find_workspace(str(self.root)), None, False)
        self.assertEqual(envelope["data"]["rows"], report.to_dict()["rows"])
        self.assertEqual(list(envelope["data"]["rows"]), list(hygiene.RULES))
        self.assertEqual(envelope["data"]["baseline"], str(self.baseline))
        self.assertEqual(envelope["data"]["removed"], {})

    def test_hygiene_exit_code_zero_only_when_green(self):
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        self.set_board(self.CARD)
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 3, output)
        self.assertIn("new HU-9", output)
        self.assertEqual(output.splitlines()[-1], "hygiene: red")
        self.assertEqual(json.loads(self.run_cli("hygiene", "--json")[1])["status"], "needs_human")
        self.set_config(lambda config: config["git"].update(main_branch="no-such-branch"))
        code, output = self.run_cli("hygiene", "--json")
        self.assertEqual((code, json.loads(output)["status"]), (1, "error"))

    # AC9
    def test_green_run_shrinks_baseline_and_records_digest(self):
        archive = hygiene.card_archive_path(self.state_dir, "HU-9")
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_text(self.CARD + "\n", encoding="utf-8")
        self.set_board(self.CARD)
        with self.typed("1\n"):
            self.assertEqual(self.run_cli("hygiene-accept", "--reason", "known")[0], 0)
        self.assertEqual(json.loads(self.baseline.read_text(encoding="utf-8"))["findings"]["no_track"], ["HU-9"])
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        self.set_board()
        code, output = self.run_cli("hygiene", "--json")
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads(output)["data"]["removed"], {"no_track": ["HU-9"]})
        self.assertEqual(json.loads(self.baseline.read_text(encoding="utf-8"))["findings"]["no_track"], [])
        last = [e for e in self.events() if "baseline_sha256" in e][-1]
        self.assertEqual(last["mode"], "hygiene_ratchet")
        self.assertEqual(last["baseline_sha256"], hashlib.sha256(self.baseline.read_bytes()).hexdigest())

    # AC10
    def test_hygiene_red_names_missing_baseline(self):
        self.baseline.unlink()
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 1, output)
        self.assertIn("error:", output)
        self.assertIn(hygiene.BASELINE_NAME, output)
        self.assertEqual(output.splitlines()[-1], "hygiene: red")

    # AC16
    def test_option_like_config_value_exits_1_named(self):
        original = (self.root / masflow.CONFIG_NAME).read_text(encoding="utf-8")
        changes = {
            "path": lambda config: config["projects"][0].update(path="-x"),
            "prefix": lambda config: config["git"].update(branch_prefix="-x"),
            "main": lambda config: config["git"].update(main_branch="-x"),
        }
        for label, change in changes.items():
            with self.subTest(label):
                (self.root / masflow.CONFIG_NAME).write_text(original, encoding="utf-8")
                self.set_config(change)
                code, output = self.run_cli("hygiene")
                self.assertEqual(code, 1, output)
                self.assertIn("'-x'", output)

    # AC11
    def test_accept_without_terminal_writes_nothing(self):
        self.set_board(self.CARD)
        before = self.snapshot()
        for env in ({}, {"CI": "1"}):
            with mock.patch.dict(os.environ, env):
                code, output = self.run_cli("hygiene-accept", "--reason", "known")
            self.assertEqual(code, 1, output)
            self.assertEqual(json.loads(output)["status"], "error")
            self.assertEqual(self.snapshot(), before)

    def test_accept_wrong_confirmation_or_blank_reason_refused(self):
        self.set_board(self.CARD)
        before = self.snapshot()
        for typed, reason in (("5\n", "known"), ("", "known"), ("1\n", "   ")):
            with self.subTest(typed=typed, reason=reason), self.typed(typed):
                self.assertEqual(self.run_cli("hygiene-accept", "--reason", reason)[0], 1)
                self.assertEqual(self.snapshot(), before)

    def test_accept_with_terminal_and_typed_count(self):
        self.set_board(self.CARD)
        self.assertEqual(self.run_cli("hygiene")[0], 3)
        with self.typed("1\n"):
            code, output = self.run_cli("hygiene-accept", "--reason", "  legacy card  ")
        self.assertEqual(code, 0, output)
        self.assertIn("no_track: 1", output)
        event = self.events()[-1]
        self.assertEqual((event["mode"], event["agent"], event["reason"]), ("hygiene_accept", "human", "legacy card"))
        self.assertEqual(event["counts"]["no_track"], 1)
        self.assertIn("tool_commit", event)
        self.assertRegex(event["tool_commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(self.run_cli("hygiene")[0], 0)

    def test_abbreviated_flags_refused(self):
        self.set_board(self.CARD)
        before = self.snapshot()
        with self.typed("1\n"):
            self.assertEqual(self.run_cli("hygiene-accept", "--reas", "known")[0], 2)
            self.assertEqual(self.run_cli("hygiene-override", "--reas", "known")[0], 2)
        self.assertEqual(self.run_cli("hygiene", "--js")[0], 2)
        self.assertEqual(self.snapshot(), before)

    # AC12
    def test_check_fails_on_bad_hygiene_gate_config(self):
        self.assertEqual(self.run_cli("check")[0], 0)
        self.set_config(lambda config: config["gates"].update(hygiene={"no_such_rule": True, "no_track": "yes"}))
        code, output = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("config.gates.hygiene: gates.hygiene.no_such_rule", output)
        self.assertIn("config.gates.hygiene: gates.hygiene.no_track", output)

    def test_template_hygiene_gates_and_permissions(self):
        config = json.loads((masflow.TEMPLATES_DIR / masflow.CONFIG_NAME).read_text(encoding="utf-8"))
        self.assertEqual(config["gates"]["hygiene"], {rule: True for rule in hygiene.RULES})
        self.assertEqual(hygiene.config_problems(config), [])
        permissions = config["claude_code"]["permissions"]
        for rule in ("Bash({masflow} hygiene)", "Bash({masflow} hygiene --json)"):
            self.assertIn(rule, permissions["allow"])
        for rule in ("Bash(*masflow* hygiene-accept*)", "Bash(*masflow* hygiene-override*)",
                     "Edit(/{workspace}/.masflow/hygiene_baseline.json)", "Write(/{workspace}/.masflow/hygiene_baseline.json)",
                     "Edit(/{workspace}/.masflow/board_snapshot.json)", "Write(/{workspace}/.masflow/board_snapshot.json)"):
            self.assertIn(rule, permissions["deny"])

    def test_rule_switched_off_after_accept_is_red_everywhere(self):
        self.start_story()
        self.set_config(lambda config: config["gates"]["hygiene"].update(no_track=False))
        code, text = self.run_cli("hygiene")
        self.assertEqual(code, 3, text)
        self.assertIn("drift: rule no_track", text)
        code, output = self.run_cli("hygiene", "--json")
        self.assertEqual(code, 3)
        self.assertTrue(json.loads(output)["data"]["drift"])
        code, output = self.run_cli("archive-story")
        self.assertEqual(code, 3, output)
        self.assertTrue(json.loads(output)["data"]["drift"])
        self.assertIn("archive refused", self.handoff())
        self.assertFalse(self.archived())

    # AC14
    def test_archive_refuses_on_new_finding(self):
        self.start_story()
        self.set_board(self.CARD)
        before = self.snapshot()[0]
        code, output = self.run_cli("archive-story")
        envelope = json.loads(output)
        self.assertEqual((code, envelope["status"]), (3, "needs_human"))
        self.assertEqual(envelope["data"]["new"], {"no_track": ["HU-9"]})
        self.assertFalse(self.archived())
        self.assertEqual(masflow.split_front_matter(self.handoff())[0]["story"], "HU-1")
        self.assertEqual(self.handoff().count("archive refused"), 1)
        self.assertEqual(self.baseline.read_bytes(), before)

    def test_archive_refuses_on_each_leftover(self):
        self.start_story()
        root = self.root.resolve()
        sh(root, "git", "checkout", "-q", "-b", "masflow/HU-1")
        (root / "branch.txt").write_text("b\n", encoding="utf-8")
        sh(root, "git", "add", "branch.txt")
        sh(root, "git", "commit", "-q", "-m", "story work")
        sh(root, "git", "checkout", "-q", "main")
        (root / "feature.txt").write_text("dirty\n", encoding="utf-8")
        slices = self.state_dir / "slices"
        slices.mkdir()
        (slices / "slice-1.md").write_text(f"# Slice 1\n\n- **Create/modify:**\n  - `{root}/feature.txt`\n", encoding="utf-8")
        self.set_board("- [HU-9] Follow-up · track: full · from HU-1")
        (self.state_dir / "handoff.parked-HU-1.md").write_text("parked\n", encoding="utf-8")
        code, output = self.run_cli("archive-story")
        self.assertEqual(code, 3, output)
        rules = {item["rule"] for item in json.loads(output)["data"]["leftovers"]}
        self.assertEqual(rules, {"leftover_branch", "leftover_slice_file", "leftover_card", "leftover_parked"})
        self.assertFalse(self.archived())
        self.assertTrue((slices / "slice-1.md").exists())
        self.assertEqual(self.handoff().count("archive refused"), 1)

    # AC15
    def test_override_refused_without_terminal_reason_or_count(self):
        self.start_story()
        self.set_board(self.CARD)
        before = self.snapshot()
        code, output = self.run_cli("hygiene-override", "--reason", "ship it")
        self.assertEqual(code, 1, output)
        for typed, reason in (("1\n", "  "), ("9\n", "ship it"), ("", "ship it")):
            with self.subTest(typed=typed, reason=reason), self.typed(typed):
                self.assertEqual(self.run_cli("hygiene-override", "--reason", reason)[0], 1)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.archived())

    def test_override_with_terminal_archives_and_records(self):
        self.start_story()
        self.set_board(self.CARD)
        with self.typed("1\n"):
            code, output = self.run_cli("hygiene-override", "--reason", "owner accepted the risk")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.archived())
        self.assertEqual(masflow.split_front_matter(self.handoff())[0]["status"], "idle")
        event = next(e for e in self.events() if e["mode"] == "hygiene_override")
        self.assertEqual((event["agent"], event["status"], event["reason"]), ("human", "warnings", "owner accepted the risk"))
        self.assertEqual(event["findings"], {"no_track": ["HU-9"]})
        archived_handoff = (self.state_dir / "archive" / "HU-1" / "handoff.md").read_text(encoding="utf-8")
        self.assertIn("hygiene override: owner accepted the risk (1 findings)", archived_handoff)

    def test_override_question_escapes_the_story_id(self):
        self.start_story()
        self.set_board(self.CARD)
        before = self.snapshot()
        with self.typed("9\n"), mock.patch.object(masflow, "current_story", return_value="HU-1\x1b[2J\nfake"):
            code, output = self.run_cli("hygiene-override", "--reason", "ship it")
        self.assertEqual(code, 1, output)
        self.assertIn("archive HU-1\\x1b[2J\\x0afake despite", output)
        self.assertNotIn("\x1b", output)
        self.assertNotIn("\nfake", output)
        self.assertEqual(self.snapshot(), before)

    def test_terminal_attached_needs_stdin_and_stdout_terminals(self):
        for stdin_tty, stdout_tty, expected in ((True, False, False), (False, True, False),
                                                (False, False, False), (True, True, True)):
            with self.subTest(stdin=stdin_tty, stdout=stdout_tty):
                stdin, stdout = mock.Mock(), mock.Mock()
                stdin.isatty.return_value, stdout.isatty.return_value = stdin_tty, stdout_tty
                with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", stdout):
                    self.assertIs(masflow.terminal_attached(), expected)

    def test_archive_story_has_no_override_flag(self):
        self.start_story()
        self.set_board(self.CARD)
        for flag in ("--override", "--force", "--reason"):
            code, output = self.run_cli("archive-story", flag, "x")
            self.assertEqual(code, 2, output)
        self.assertFalse(self.archived())
        self.assertNotIn("override", self.handoff())

    def test_override_on_green_gate_refused(self):
        self.start_story()
        before = self.snapshot()
        with self.typed("0\n"):
            code, output = self.run_cli("hygiene-override", "--reason", "just because")
        self.assertEqual(code, 1, output)
        self.assertIn("green", output)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.archived())

    # AC18
    def test_hand_edited_baseline_reds_hygiene_and_archive(self):
        self.start_story()
        edited = json.loads(self.baseline.read_text(encoding="utf-8"))
        edited["findings"]["no_track"].append("SNEAKED")
        self.baseline.write_text(json.dumps(edited, indent=2) + "\n", encoding="utf-8")
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 1, output)
        self.assertIn("sha256", output)
        code, output = self.run_cli("archive-story")
        self.assertEqual(code, 1, output)
        self.assertEqual(json.loads(output)["status"], "error")
        self.assertFalse(self.archived())

    def test_init_seeds_empty_baseline_with_digest(self):
        data = json.loads(self.baseline.read_text(encoding="utf-8"))
        self.assertTrue(all(ids == [] for ids in data["findings"].values()))
        self.assertEqual(data["reason"], "init: new workspace")
        events = [e for e in self.events() if e.get("mode") == "hygiene_init"]
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["agent"], events[0]["story"]), ("masflow", None))
        self.assertEqual(events[0]["baseline_sha256"], hashlib.sha256(self.baseline.read_bytes()).hexdigest())
        before = len(self.events())
        self.run_cli("init", "--yes")
        self.assertEqual(len(self.events()), before)
        second = tempfile.TemporaryDirectory()
        self.addCleanup(second.cleanup)
        other = make_repo(Path(second.name), with_origin=False)
        (other / ".masflow").mkdir()
        (other / ".masflow" / "board.md").write_text("## Inbox\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            masflow.cmd_init(other, interactive=False)
        self.assertFalse((other / ".masflow" / hygiene.BASELINE_NAME).exists())

    def test_hygiene_columns_match_board_columns(self):
        self.assertEqual(set(hygiene.KNOWN_COLUMNS), set(masflow.BOARD_COLUMNS))


class BoardTextLossCliTest(HygieneCliMixin, CliCase):
    """The `board_text_loss` rule through the CLI: snapshot advance, refusal, accept, init and the rule-set drift."""

    KEPT = "- [HU-9] Kept text · track: full\n  - detail line that must survive"
    DONE = "- [HU-5] Done alpha · beta\n  - gamma line"

    def setUp(self):
        super().setUp()
        self.snap = self.state_dir / hygiene.SNAPSHOT_NAME

    def set_done(self, *cards: str) -> None:
        board = (masflow.TEMPLATES_DIR / "board.md").read_text(encoding="utf-8")
        (self.state_dir / "board.md").write_text(board.replace("## Done\n", "## Done\n" + "\n".join(cards) + "\n"), encoding="utf-8")

    def hygiene_json(self) -> tuple[int, dict]:
        code, output = self.run_cli("hygiene", "--json")
        return code, json.loads(output)

    def kept_then_lost(self) -> bytes:
        """A card the snapshot has seen, then removed from the board; returns the snapshot bytes."""
        self.set_board(self.KEPT)
        code, envelope = self.hygiene_json()
        self.assertEqual((code, envelope["data"]["snapshot_advanced"]), (0, True))
        self.set_board()
        return self.snap.read_bytes()

    def archive_card(self, key: str, text: str) -> Path:
        path = hygiene.card_archive_path(self.state_dir, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
        return path

    def rewrite_baseline(self, change) -> None:
        data = json.loads(self.baseline.read_text(encoding="utf-8"))
        change(data)
        raw = (json.dumps(data, indent=2) + "\n").encode("utf-8")
        self.baseline.write_bytes(raw)
        state.append_event(self.state_dir, {"baseline_sha256": hashlib.sha256(raw).hexdigest()})

    # AC1
    def test_unchanged_board_is_green_and_second_run_writes_nothing(self):
        code, envelope = self.hygiene_json()
        self.assertEqual((code, envelope["data"]["snapshot_advanced"]), (0, False))
        before = (self.snap.read_bytes(), self.baseline.read_bytes(), len(self.events()))
        code, envelope = self.hygiene_json()
        self.assertEqual((code, envelope["data"]["snapshot_advanced"]), (0, False))
        self.assertEqual((self.snap.read_bytes(), self.baseline.read_bytes(), len(self.events())), before)

    # AC2
    def test_added_text_advances_snapshot_then_its_removal_is_red(self):
        self.set_board(self.KEPT)
        code, envelope = self.hygiene_json()
        self.assertEqual((code, envelope["data"]["snapshot_advanced"]), (0, True))
        self.assertIn("detail line that must survive", self.snap.read_text(encoding="utf-8"))
        self.set_board()
        code, envelope = self.hygiene_json()
        self.assertEqual(code, 3)
        new = envelope["data"]["rows"]["board_text_loss"]["new"]
        self.assertEqual(len(new), 1)
        self.assertTrue(new[0].startswith("HU-9#"))

    # AC3
    def test_removed_text_is_red_exit_3_and_keeps_snapshot(self):
        kept = self.kept_then_lost()
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 3, output)
        self.assertRegex(output, r"(?m)^  new HU-9#")
        self.assertIn("board_snapshot.json", output)
        self.assertIn("board_archive/", output)
        code, envelope = self.hygiene_json()
        self.assertEqual((code, envelope["data"]["snapshot_advanced"]), (3, False))
        self.assertEqual(self.snap.read_bytes(), kept)

    # AC7
    def test_trimmed_done_card_red_until_fully_archived(self):
        self.set_done(self.DONE)
        self.assertEqual(self.hygiene_json()[1]["data"]["snapshot_advanced"], True)
        self.set_done("- [HU-5] Done alpha")
        self.assertEqual(self.run_cli("hygiene")[0], 3)
        self.archive_card("HU-5", "beta")
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 3, output)
        self.assertIn("HU-5#", output)
        self.archive_card("HU-5", "beta\n  - gamma line")
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 0, output)

    # AC10
    def test_restore_or_archive_clears_finding_and_advances(self):
        self.kept_then_lost()
        self.assertEqual(self.run_cli("hygiene")[0], 3)
        self.set_board(self.KEPT)
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        self.set_board()
        self.assertEqual(self.run_cli("hygiene")[0], 3)
        self.archive_card("HU-9", self.KEPT)
        code, envelope = self.hygiene_json()
        self.assertEqual((code, envelope["data"]["snapshot_advanced"]), (0, True))
        self.assertIn("HU-9.md", json.loads(self.snap.read_text(encoding="utf-8"))["archive"])
        self.assertEqual(self.run_cli("hygiene")[0], 0)

    # AC11
    def test_accept_takes_the_loss_and_reseeds_the_snapshot(self):
        self.kept_then_lost()
        self.assertEqual(self.run_cli("hygiene")[0], 3)
        with self.typed("1\n"):
            code, output = self.run_cli("hygiene-accept", "--reason", "dropped on purpose")
        self.assertEqual(code, 0, output)
        accepted = [e for e in self.events() if e.get("mode") == "hygiene_accept"]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]["baseline_sha256"], hashlib.sha256(self.baseline.read_bytes()).hexdigest())
        self.assertEqual(accepted[0]["board_snapshot_sha256"], hashlib.sha256(self.snap.read_bytes()).hexdigest())
        self.assertNotIn("HU-9", json.loads(self.snap.read_text(encoding="utf-8"))["cards"])
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        # a loss id already in the baseline is accepted: the snapshot advances past it on a green run
        self.kept_then_lost()
        lost = hygiene.text_loss(hygiene.load_snapshot(self.state_dir), hygiene.build_snapshot(
            self.state_dir, (self.state_dir / "board.md").read_text(encoding="utf-8")))
        self.rewrite_baseline(lambda data: data["findings"]["board_text_loss"].extend(item.id for item in lost))
        code, envelope = self.hygiene_json()
        self.assertEqual((code, envelope["data"]["snapshot_advanced"]), (0, True))

    # AC12
    def test_missing_or_altered_snapshot_is_error_and_not_recreated(self):
        self.start_story()
        altered = json.loads(self.snap.read_text(encoding="utf-8"))
        altered["cards"]["SNEAKED"] = ["x"]
        self.snap.write_text(json.dumps(altered), encoding="utf-8")
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 1, output)
        self.assertIn("board_text_loss:", output)
        with self.typed("0\n"):
            self.assertEqual(self.run_cli("hygiene-accept", "--reason", "re-seed")[0], 0)
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        self.snap.unlink()
        self.assertEqual(self.run_cli("hygiene")[0], 1)
        self.assertFalse(self.snap.exists())
        code, output = self.run_cli("archive-story")
        self.assertEqual(code, 1, output)
        self.assertFalse(self.snap.exists())
        self.assertFalse(self.archived())
        with self.typed("0\n"):
            self.assertEqual(self.run_cli("hygiene-accept", "--reason", "re-seed")[0], 0)
        self.assertTrue(self.snap.exists())
        self.assertEqual(self.run_cli("hygiene")[0], 0)

    # AC12
    def test_init_seeds_snapshot_only_for_a_new_workspace(self):
        events = [e for e in self.events() if e.get("mode") == "hygiene_init"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["baseline_sha256"], hashlib.sha256(self.baseline.read_bytes()).hexdigest())
        self.assertEqual(events[0]["board_snapshot_sha256"], hashlib.sha256(self.snap.read_bytes()).hexdigest())
        self.assertEqual(hygiene.load_snapshot(self.state_dir)["cards"], {})
        second = tempfile.TemporaryDirectory()
        self.addCleanup(second.cleanup)
        other = make_repo(Path(second.name), with_origin=False)
        (other / ".masflow").mkdir()
        (other / ".masflow" / "board.md").write_text("## Inbox\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            masflow.cmd_init(other, interactive=False)
        self.assertFalse((other / ".masflow" / hygiene.SNAPSHOT_NAME).exists())
        self.assertFalse(any("board_snapshot_sha256" in e for e in state.read_events(other / ".masflow")))

    # AC13
    def test_archive_story_refuses_on_text_loss(self):
        self.start_story()
        self.kept_then_lost()
        code, output = self.run_cli("archive-story")
        envelope = json.loads(output)
        self.assertEqual((code, envelope["status"]), (3, "needs_human"))
        self.assertIn("board_text_loss", envelope["data"]["new"])
        self.assertFalse(self.archived())

    # RC2
    def test_baseline_without_the_rule_is_drift_even_when_switched_off(self):
        self.start_story()
        self.rewrite_baseline(lambda data: data["rules"].pop(hygiene.TEXT_LOSS_RULE))
        self.set_config(lambda config: config["gates"]["hygiene"].update(board_text_loss=False))
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 3, output)
        self.assertIn("rule set changed", output)
        code, output = self.run_cli("archive-story")
        self.assertEqual(code, 3, output)
        self.assertTrue(any("rule set changed" in line for line in json.loads(output)["data"]["drift"]))
        self.assertFalse(self.archived())

    def test_rule_off_neither_reads_nor_writes_the_snapshot(self):
        self.rewrite_baseline(lambda data: data["rules"].update({hygiene.TEXT_LOSS_RULE: False}))
        self.set_config(lambda config: config["gates"]["hygiene"].update(board_text_loss=False))
        before = self.snap.read_bytes()
        self.set_board(self.KEPT)
        code, envelope = self.hygiene_json()
        self.assertEqual((code, envelope["data"]["snapshot_advanced"]), (0, False))
        self.assertEqual(self.snap.read_bytes(), before)
        self.snap.unlink()
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        with self.typed("0\n"):
            self.assertEqual(self.run_cli("hygiene-accept", "--reason", "rule off")[0], 0)
        self.assertFalse(self.snap.exists())


class BoardTextAcceptCliTest(HygieneCliMixin, CliCase):
    """`hygiene-accept` and the done-move / archive fixtures through the CLI."""

    GATES = ("- [SHOPIFY-1120-GATES] Gates before 1120 · cap: CAP-SHOPIFY-01 · track: full\n"
             "  - [ ] G1 run the sandbox scan\n"
             "  - [x] G2 billing dry-run · decision: keep plan B")
    BLOCKED = GATES.replace("track: full", "track: full · owner: ana · next: unblock · review: 2026-12-01")
    SHORT = "- [SHOPIFY-1120-GATES] Gates before 1120 · track: full · DONE 2026-11-29"
    KEPT = "- [HU-9] Kept text · track: full\n  - detail line that must survive"

    def setUp(self):
        super().setUp()
        self.snap = self.state_dir / hygiene.SNAPSHOT_NAME

    def place(self, **sections: str) -> None:
        board = (masflow.TEMPLATES_DIR / "board.md").read_text(encoding="utf-8")
        for name, text in sections.items():
            board = board.replace(f"## {name}\n", f"## {name}\n{text}\n", 1)
        (self.state_dir / "board.md").write_text(board, encoding="utf-8")

    def archive_card(self, key: str, text: str) -> Path:
        path = hygiene.card_archive_path(self.state_dir, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
        return path

    def accept(self, count: str, reason: str = "because") -> tuple[int, str]:
        with self.typed(count + "\n"):
            return self.run_cli("hygiene-accept", "--reason", reason)

    def last_accept(self) -> dict:
        return [e for e in self.events() if e.get("mode") == "hygiene_accept"][-1]

    def state_bytes(self) -> tuple[bytes | None, bytes, int]:
        return (self.snap.read_bytes() if self.snap.exists() else None, self.baseline.read_bytes(),
                sum("board_snapshot_sha256" in e for e in self.events()))

    # RC3. Mutation: print the warning after the question, or skip the event field.
    def test_accept_warns_on_missing_or_altered_snapshot_and_records_state(self):
        self.snap.unlink()
        code, output = self.accept("0")
        self.assertEqual(code, 0, output)
        lines = output.splitlines()
        warning = next(i for i, line in enumerate(lines) if line.startswith("warning: board snapshot is missing: text lost since "))
        self.assertLess(warning, next(i for i, line in enumerate(lines) if line.startswith("Type ")))
        self.assertNotIn("unknown", lines[warning])
        self.assertEqual(self.last_accept()["snapshot_state"], "missing")
        self.assertEqual(json.loads(lines[-1] if lines[-1].startswith("{") else output[output.index("{"):])["data"]["snapshot_state"], "missing")
        altered = json.loads(self.snap.read_text(encoding="utf-8"))
        altered["cards"]["SNEAKED"] = ["x"]
        self.snap.write_text(json.dumps(altered), encoding="utf-8")
        code, output = self.accept("0")
        self.assertEqual(code, 0, output)
        self.assertRegex(output, r"(?m)^warning: board snapshot is altered: text lost since \S+ cannot be checked$")
        self.assertLess(output.index("warning:"), output.index("Type "))
        self.assertEqual(self.last_accept()["snapshot_state"], "altered")
        self.snap.unlink()
        before = self.state_bytes()
        code, output = self.accept("7")
        self.assertEqual(code, 1, output)
        self.assertIn("warning: board snapshot is missing", output)
        self.assertEqual(self.state_bytes(), before)

    # RC3. Mutation: record the state after the snapshot is rewritten, or warn for first/verified/off.
    def test_accept_records_first_and_verified_states(self):
        self.snap.unlink()
        kept = [e for e in self.events() if "board_snapshot_sha256" not in e]
        (self.state_dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in kept), encoding="utf-8")
        state.append_event(self.state_dir, {"baseline_sha256": hashlib.sha256(self.baseline.read_bytes()).hexdigest()})
        code, output = self.accept("0")
        self.assertEqual(code, 0, output)
        self.assertNotIn("warning:", output)
        self.assertEqual(self.last_accept()["snapshot_state"], "first")
        self.assertTrue(self.snap.exists())
        code, output = self.accept("0")
        self.assertEqual(code, 0, output)
        self.assertNotIn("warning:", output)
        self.assertEqual(self.last_accept()["snapshot_state"], "verified")
        data = json.loads(self.baseline.read_text(encoding="utf-8"))
        data["rules"][hygiene.TEXT_LOSS_RULE] = False
        raw = (json.dumps(data, indent=2) + "\n").encode("utf-8")
        self.baseline.write_bytes(raw)
        state.append_event(self.state_dir, {"baseline_sha256": hashlib.sha256(raw).hexdigest()})
        self.set_config(lambda config: config["gates"]["hygiene"].update(board_text_loss=False))
        self.snap.unlink()
        code, output = self.accept("0")
        self.assertEqual(code, 0, output)
        self.assertNotIn("warning:", output)
        self.assertEqual(self.last_accept()["snapshot_state"], "off")

    # AC11. Mutation: let a no-terminal or wrong-count accept, or a red run, rewrite the snapshot.
    def test_no_terminal_accept_and_red_runs_never_write_the_snapshot(self):
        self.start_story()
        self.place(Ready=self.KEPT)
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        self.place()
        before = self.state_bytes()
        with mock.patch.object(masflow, "terminal_attached", return_value=False):
            self.assertNotEqual(self.run_cli("hygiene-accept", "--reason", "x")[0], 0)
        self.assertEqual(self.state_bytes(), before)
        self.assertEqual(self.accept("5")[0], 1)
        self.assertEqual(self.state_bytes(), before)
        self.assertEqual(self.run_cli("hygiene")[0], 3)
        self.assertEqual(self.run_cli("hygiene", "--json")[0], 3)
        self.assertEqual(self.run_cli("archive-story")[0], 3)
        self.assertEqual(self.state_bytes(), before)
        self.assertFalse(self.archived())

    def green_fixture(self) -> bytes:
        """The fixture card seen by the snapshot, moved with its full text, then shortened into Done."""
        self.place(Ready=self.GATES)
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        self.place(Blocked=self.BLOCKED)
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 0, output)
        self.place(Done=self.SHORT)
        return self.snap.read_bytes()

    # AC4, AC5, AC6. Mutation: ignore the archive, or compare only the first line.
    def test_done_move_fixture_red_then_green_with_archive_and_full_move_stays_green(self):
        kept = self.green_fixture()
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 3, output)
        self.assertIn("SHOPIFY-1120-GATES#", output)
        self.assertEqual(self.snap.read_bytes(), kept)
        self.archive_card("SHOPIFY-1120-GATES", self.GATES)
        code, output = self.run_cli("hygiene")
        self.assertEqual(code, 0, output)
        self.assertNotEqual(self.snap.read_bytes(), kept)
        self.assertIn("SHOPIFY-1120-GATES.md", json.loads(self.snap.read_text(encoding="utf-8"))["archive"])

    # AC17. Mutation: trust the archive file name instead of its content.
    def test_archive_truncated_overwritten_or_deleted_is_red_and_keeps_snapshot(self):
        self.green_fixture()
        path = self.archive_card("SHOPIFY-1120-GATES", self.GATES)
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        kept = self.snap.read_bytes()
        name = "board_archive/" + hygiene.card_archive_name("SHOPIFY-1120-GATES")
        for damage in (lambda: path.write_text("- [SHOPIFY-1120-GATES] Gates before 1120\n", encoding="utf-8"),
                       lambda: path.write_text("unrelated text\n", encoding="utf-8"),
                       path.unlink):
            damage()
            code, output = self.run_cli("hygiene")
            self.assertEqual(code, 3, output)
            self.assertIn("\n  new " + name + "#", output)
            self.assertEqual(self.snap.read_bytes(), kept)
        self.archive_card("SHOPIFY-1120-GATES", self.GATES)
        self.assertEqual(self.run_cli("hygiene")[0], 0)

    # AC14, RC4. Mutation: print ids or samples unescaped, or put the raw key in the archive path.
    def test_json_lists_rule_and_escaped_card_id_and_sample(self):
        esc_card = "- [E\x1bX] Escaping \x1b[31mred · track: full\n  - lost detail"
        slash_card = "- [A/B] Slash card · track: full\n  - slash detail"
        self.place(Ready=esc_card + "\n" + slash_card)
        self.assertEqual(self.run_cli("hygiene")[0], 0)
        self.place()
        code, output = self.run_cli("hygiene", "--json")
        self.assertEqual(code, 3, output)
        new = json.loads(output)["data"]["rows"]["board_text_loss"]["new"]
        self.assertTrue(any(i.startswith("E\x1bX#") for i in new), new)
        self.assertTrue(any(i.startswith("A/B#") for i in new), new)
        code, text = self.run_cli("hygiene")
        self.assertEqual(code, 3, text)
        self.assertNotIn("\x1b", text)
        self.assertIn("E\\x1bX#", text)
        self.assertIn("\\x1b[31mred", text)
        self.assertFalse(any(line.startswith("hygiene: green") for line in text.splitlines()))
        self.assertEqual(text.splitlines()[-1], "hygiene: red")
        self.assertIn("board_archive/" + hygiene.card_archive_name("A/B"), text)
        self.assertNotIn("board_archive/A/B", text)
        bad = self.state_dir / hygiene.CARD_ARCHIVE_DIR / "x\x1by.md"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text("odd\n", encoding="utf-8")
        code, text = self.run_cli("hygiene")
        self.assertEqual(code, 3, text)
        self.assertNotIn("\x1b", text)


if __name__ == "__main__":
    unittest.main()
