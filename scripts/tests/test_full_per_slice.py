"""METHOD-2 slice 1: full suite per slice in `checks`, its config validation and the guard policy render."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import masflow
import runs
from tests.test_pipeline import make_repo
from tests.test_prompts import workspace

SLICE_CHECK = {"run": "stan {files}", "ext": [".php"]}


def project(**tests) -> dict:
    return {"name": "app", "tests": {"full": "FULL {project}", **tests}}


def expand(text: str) -> str:
    return text.replace("{project}", "/p")


class Recorder:
    def __init__(self, code: int = 0, output: str = ""):
        self.calls: list[tuple[str, int]] = []
        self.code, self.output = code, output

    def __call__(self, command: str, timeout: int):
        self.calls.append((command, timeout))
        return self.code, self.output


class RunChecksFullSuiteTest(unittest.TestCase):
    def test_full_suite_runs_whatever_files_touched(self):
        for files in ([], ["unmatched.txt"]):
            run = Recorder()
            result = runs.run_checks({**project(full_per_slice=True), "slice_checks": [SLICE_CHECK]}, expand, files, run)
            self.assertEqual([c for c, _ in run.calls], ["FULL /p"])
            self.assertEqual(result["status"], "success")
            self.assertEqual([c["result"] for c in result["data"]["checks"]], ["skipped", "pass"])
            self.assertTrue(result["data"]["checks"][-1]["full_suite"])

    def test_failing_full_suite_rejects(self):
        result = runs.run_checks(project(full_per_slice=True), expand, ["a.py"], Recorder(1, "boom"))
        self.assertEqual(result["status"], "rejected")
        entry = result["data"]["checks"][0]
        self.assertEqual((entry["result"], entry["output"], entry["full_suite"]), ("fail", "boom", True))
        self.assertIn("1 of 1", result["summary"])

    def test_full_suite_runs_without_slice_checks(self):
        result = runs.run_checks(project(full_per_slice=True), expand, ["a.py"], Recorder())
        self.assertEqual(result["status"], "success")
        self.assertNotIn("not_configured", result["data"])

    def test_off_or_absent_keeps_old_behaviour(self):
        for tests in ({}, {"full_per_slice": False}):
            run = Recorder()
            result = runs.run_checks(project(**tests), expand, ["a.py"], run)
            self.assertEqual(run.calls, [])
            self.assertEqual((result["status"], result["data"]["not_configured"]), ("warnings", True))
            with_checks = runs.run_checks({**project(**tests), "slice_checks": ["fmt {files}"]}, expand, ["a.py"], run)
            self.assertEqual([c for c, _ in run.calls], ["fmt a.py"])
            self.assertEqual(len(with_checks["data"]["checks"]), 1)

    def test_no_full_command_fails_closed(self):
        for tests in ({"full_per_slice": True}, {"full_per_slice": True, "full": ""}):
            run = Recorder()
            result = runs.run_checks({"name": "app", "tests": tests}, expand, ["a.py"], run)
            self.assertEqual(run.calls, [])
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["data"]["checks"][0]["result"], "fail")

    def test_truthy_non_bool_does_not_turn_it_on(self):
        for value in ("yes", 1):
            run = Recorder()
            result = runs.run_checks(project(full_per_slice=value), expand, ["a.py"], run)
            self.assertEqual(run.calls, [])
            self.assertTrue(result["data"]["not_configured"])

    def test_full_suite_uses_bounded_timeout(self):
        run = Recorder()
        runs.run_checks(project(full_per_slice=True), expand, [], run)
        self.assertEqual(run.calls[0][1], 540)
        run = Recorder()
        runs.run_checks(project(full_per_slice=True, full_timeout=60), expand, [], run)
        self.assertEqual(run.calls[0][1], 60)
        run = Recorder()
        runs.run_checks(project(full_per_slice=True, full_timeout=99999), expand, [], run)
        self.assertEqual(run.calls[0][1], 3600)

    def test_timeout_is_a_fail_entry(self):
        run = Recorder(runs.TIMEOUT_CODE, "...\n[masflow] timed out after 540s")
        result = runs.run_checks(project(full_per_slice=True), expand, [], run)
        self.assertEqual(result["status"], "rejected")
        entry = result["data"]["checks"][0]
        self.assertEqual(entry["result"], "fail")
        self.assertIn("timed out after 540s", entry["output"])

    def test_file_names_never_reach_full_command(self):
        run = Recorder()
        configured = project(full_per_slice=True)
        configured["tests"]["full"] = "FULL {project} {files}"
        runs.run_checks(configured, expand, ["$(touch pwned).py", "a b.py"], run)
        self.assertEqual([c for c, _ in run.calls], [expand(configured["tests"]["full"])])
        self.assertIn("{files}", run.calls[0][0])
        for name in ("pwned", "a b.py"):
            self.assertNotIn(name, run.calls[0][0])


class ConfigCheckTest(unittest.TestCase):
    def test_config_problems_rejects_bad_values(self):
        for value in ("yes", 1, None):
            problems = runs.config_problems(project(full_per_slice=value))
            self.assertEqual(problems, ["project app: tests.full_per_slice must be true or false"])
        for value in (0, 3601, "60", True):
            problems = runs.config_problems(project(full_per_slice=True, full_timeout=value))
            self.assertEqual(problems, ["project app: tests.full_timeout must be an integer from 1 to 3600"])
        for tests in ({}, {"full_per_slice": True, "full_timeout": 1}, {"full_per_slice": False, "full_timeout": 3600}):
            self.assertEqual(runs.config_problems(project(**tests)), [])

    def test_check_cli_rejects_invalid_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli, config_file, config = init_workspace(Path(tmp))
            config["projects"][0]["tests"]["full_per_slice"] = "yes"
            config_file.write_text(json.dumps(config), encoding="utf-8")
            bad = subprocess.run([*cli, "check"], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("tests.full_per_slice must be true or false", bad.stdout + bad.stderr)
            config["projects"][0]["tests"]["full_per_slice"] = False
            config_file.write_text(json.dumps(config), encoding="utf-8")
            good = subprocess.run([*cli, "check"], capture_output=True, text=True)
            self.assertNotIn("tests.full_per_slice must be", good.stdout + good.stderr)


def init_workspace(root: Path):
    ws_root = make_repo(root, with_origin=False)
    cli = [sys.executable, str(Path(masflow.__file__)), "--workspace", str(ws_root)]
    subprocess.run([*cli, "init", "--yes"], capture_output=True, check=True)
    config_file = ws_root / "masflow.config.json"
    return cli, config_file, json.loads(config_file.read_text(encoding="utf-8"))


class ChecksCliTest(unittest.TestCase):
    def run_checks(self, tests_update: dict, slice_checks: list):
        with tempfile.TemporaryDirectory() as tmp:
            cli, config_file, config = init_workspace(Path(tmp))
            config["projects"][0]["tests"].update(tests_update)
            config["projects"][0]["slice_checks"] = slice_checks
            config_file.write_text(json.dumps(config), encoding="utf-8")
            proc = subprocess.run([*cli, "checks", "--no-log", "--project", "app", "--files", "README.md"], capture_output=True, text=True)
            return json.loads(proc.stdout)

    def test_checks_cli_runs_full_suite_when_on(self):
        result = self.run_checks({"full_per_slice": True, "full": "cd {project} && exit 3"}, [])
        self.assertEqual(result["status"], "rejected")
        entry = result["data"]["checks"][-1]
        self.assertEqual((entry["full_suite"], entry["result"]), (True, "fail"))

    def test_checks_cli_unchanged_when_off(self):
        result = self.run_checks({"full_per_slice": False, "full": "cd {project} && exit 3"}, [])
        self.assertTrue(result["data"]["not_configured"])


class GuardPolicyTest(unittest.TestCase):
    def render(self, name: str, full_per_slice, mode: str) -> str:
        ws = workspace([], ["claude-code"])
        ws.config["projects"][0]["tests"]["full_per_slice"] = full_per_slice
        ws.config.setdefault("gates", {})["guard_code_audit"] = mode
        agents = masflow.resolve_agents(ws)
        values = masflow.placeholder_values(ws, agents)
        agent = agents[name]
        adapter = masflow.CLAUDE_ORCHESTRATOR_ADAPTER if agent.is_orchestrator else masflow.CLAUDE_AGENT_ADAPTER.format(shell="")
        return masflow.full_prompt(agent, values, adapter)

    def test_rendered_orchestrator_and_guard_limit_code_audit(self):
        for name in ("orchestrator", "guard"):
            text = self.render(name, True, "risk")
            self.assertIn("whose title starts with `[security]`", text, name)
            self.assertIn("`tests.full_per_slice`: `app`)", text, name)

    def test_policy_unchanged_without_opt_in_or_always(self):
        risk = ("`guard` `code_audit` runs only on slices the plan marks `Risk: high`, or when the executor reports `extra_files` or a "
                "deviation from the plan (`gates.guard_code_audit = risk`). Every other slice closes on a green self-check plus green "
                "`checks`; the guard reads it once, in the story-close `story_audit`.")
        always = "`guard` `code_audit` runs on **every** slice (`gates.guard_code_audit = always`)."
        for value in (False, None):
            ws = workspace([], ["claude-code"])
            ws.config["projects"][0]["tests"]["full_per_slice"] = value
            self.assertEqual(masflow.render_guard_policy(ws), risk)
        ws = workspace([], ["claude-code"])
        ws.config["projects"][0]["tests"]["full_per_slice"] = True
        ws.config["gates"] = {"guard_code_audit": "always"}
        self.assertEqual(masflow.render_guard_policy(ws), always)


if __name__ == "__main__":
    unittest.main()
