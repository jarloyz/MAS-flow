"""promptbudget: the rendered orchestrator prompt against a budget, in the config block and in `masflow.py check`."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import promptbudget  # noqa: E402
from tests.test_pipeline import CliCase  # noqa: E402
from tests.test_prompts import workspace  # noqa: E402
from tests.test_shared_roles import SHARED_WITH_BLOCKS, core_copy  # noqa: E402

ADAPTERS = {"claude-code": masflow.CLAUDE_ORCHESTRATOR_ADAPTER, "opencode": masflow.OPENCODE_ORCHESTRATOR_ADAPTER}


def render_size(ws: masflow.Workspace, runtime: str) -> int:
    agents = masflow.resolve_agents(ws)
    values = masflow.placeholder_values(ws, agents)
    return len(masflow.full_prompt(agents["orchestrator"], values, ADAPTERS[runtime]).encode("utf-8"))


class PromptBudgetCase(CliCase):
    @property
    def config_path(self) -> Path:
        return self.root / "masflow.config.json"

    def set_config(self, **changes: object) -> None:
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config.update(changes)
        self.config_path.write_text(json.dumps(config), encoding="utf-8")

    def sized(self, runtimes: list[str]) -> dict[str, int]:
        self.set_config(runtimes=runtimes)
        ws = masflow.find_workspace(str(self.root))
        return {runtime: render_size(ws, runtime) for runtime in runtimes}

    def test_probe_die_is_caught_in_check(self) -> None:
        with self.assertRaises(SystemExit):
            masflow.substitute("{{NO_SUCH_KEY}}", {}, "probe")
        try:
            masflow.substitute("{{NO_SUCH_KEY}}", {}, "probe")
        except Exception:  # noqa: BLE001
            self.fail("die must raise SystemExit, not an Exception")
        except SystemExit:
            pass

    def test_check_reports_bytes_and_budget(self) -> None:
        sizes = self.sized(["claude-code", "opencode"])
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertIn("prompt budgets:", output)
        for runtime, size in sizes.items():
            self.assertIn(
                f"orchestrator prompt ({runtime}): {size} B, budget {promptbudget.DEFAULT_ORCHESTRATOR_BYTES} B (default)",
                output,
            )

    def test_over_budget_warns(self) -> None:
        size = self.sized(["claude-code"])["claude-code"]
        self.set_config(prompt_budgets={"orchestrator": size - 1})
        code, output = self.run_cli("check")
        self.assertEqual(code, masflow.EXIT_CODES["warnings"], output)
        self.assertIn(f"orchestrator prompt (claude-code): {size} B, budget {size - 1} B (config)", output)
        self.assertIn("1 orchestrator prompts over budget", output)
        self.assertIn("prompt_budgets.orchestrator", output)

    def test_strict_fails(self) -> None:
        size = self.sized(["claude-code"])["claude-code"]
        self.set_config(prompt_budgets={"orchestrator": size - 1, "strict": True})
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("problems found", output)
        self.assertIn(f"{size} B", output)
        self.set_config(prompt_budgets={"orchestrator": size, "strict": True})
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)

    def test_invalid_budget_fails(self) -> None:
        blocks = [
            {"orchestrator": True}, {"orchestrator": 0}, {"orchestrator": -1}, {"orchestrator": 1.5},
            {"orchestrator": "big"}, {"orchestrator": None}, [], {"nope": 1}, {"orchestrator": 10, "strict": "yes"},
        ]
        for block in blocks:
            with self.subTest(block=block):
                self.set_config(prompt_budgets=block)
                code, output = self.run_cli("check")
                self.assertEqual(code, 1, output)
                self.assertIn("config.prompt_budgets", output)
                self.assertNotIn("orchestrator prompt (", output)

    def test_old_config_uses_the_default(self) -> None:
        template = json.loads((masflow.TEMPLATES_DIR / masflow.CONFIG_NAME).read_text(encoding="utf-8"))
        self.assertNotIn("prompt_budgets", template)
        self.assertNotIn("prompt_budgets", json.loads(self.config_path.read_text(encoding="utf-8")))
        code, output = self.run_cli("sync")
        self.assertEqual(code, 0, output)
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertRegex(output, r"orchestrator prompt \(claude-code\): \d+ B, budget \d+ B \(default\)")

    def test_default_is_not_exceeded_by_the_template(self) -> None:
        packs = sorted(p.name for p in masflow.PACKS_DIR.iterdir() if p.is_dir())
        ws = workspace(packs, ["claude-code", "opencode"])
        for runtime in ADAPTERS:
            with self.subTest(runtime=runtime):
                self.assertLessEqual(render_size(ws, runtime), promptbudget.DEFAULT_ORCHESTRATOR_BYTES)

    def test_unrenderable_prompt_is_a_problem(self) -> None:
        agents = self.root / ".masflow" / "agents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "orchestrator.md").write_text(
            "---\nname: orchestrator\nkind: orchestrator\nextends: orchestrator\n---\n\nUses {{NO_SUCH_KEY}}.\n",
            encoding="utf-8",
        )
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("orchestrator prompt: cannot be measured: masflow: orchestrator: unknown placeholder {{NO_SUCH_KEY}}", output)
        self.assertNotIn("0 B", output)

    def test_unexpected_render_error_shows_its_reason(self) -> None:
        with mock.patch.object(masflow, "full_prompt", side_effect=KeyError("boom\nline")):
            code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        problem = next(line for line in output.splitlines() if "orchestrator prompt: cannot be measured" in line)
        self.assertIn("KeyError", problem)
        self.assertIn("boom", problem)
        self.assertEqual(output.count("orchestrator prompt: cannot be measured"), 1)

    def test_shared_protocol_failure_points_to_its_problem_line(self) -> None:
        bad = SHARED_WITH_BLOCKS.replace("<!-- @end -->\n", "")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(masflow, "CORE_DIR", core_copy(Path(tmp), bad)):
            code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("orchestrator prompt: cannot be measured: the shared protocol problem above", output)
        self.assertEqual(sum("_shared.md" in line for line in output.splitlines()), 1, output)

    def test_unrelated_failure_keeps_its_reason_with_a_shared_problem(self) -> None:
        bad = SHARED_WITH_BLOCKS.replace("<!-- @end -->\n", "")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(masflow, "CORE_DIR", core_copy(Path(tmp), bad)), \
                mock.patch.object(masflow, "full_prompt", side_effect=KeyError("boom")):
            code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        problem = next(line for line in output.splitlines() if "orchestrator prompt: cannot be measured" in line)
        self.assertIn("KeyError", problem)
        self.assertNotIn("the shared protocol problem above", output)

    def test_no_orchestrator_or_runtime_is_a_problem(self) -> None:
        for label, changes in (("no orchestrator", {"disabled_agents": ["orchestrator"]}), ("no known runtime", {"runtimes": ["nonesuch"]})):
            with self.subTest(label):
                self.set_config(**changes)
                code, output = self.run_cli("check")
                self.assertEqual(code, 1, output)
                self.assertIn("orchestrator prompt: cannot be measured", output)
                self.assertNotIn("orchestrator prompt (", output)

    def test_import_failure_is_one_problem(self) -> None:
        with mock.patch.dict(sys.modules, {"promptbudget": None}):
            code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertEqual(output.count("promptbudget import failed"), 1, output)

    def test_state_and_prompt_warnings_are_both_shown(self) -> None:
        size = self.sized(["claude-code"])["claude-code"]
        self.set_config(prompt_budgets={"orchestrator": size - 1}, state_budgets={"lessons.md": 1})
        code, output = self.run_cli("check")
        self.assertEqual(code, masflow.EXIT_CODES["warnings"], output)
        self.assertIn("1 state files over budget", output)
        self.assertIn("1 orchestrator prompts over budget", output)


class PromptBudgetUnitTest(unittest.TestCase):
    def test_check_without_block_uses_default(self) -> None:
        report = promptbudget.check({}, {"claude-code": 10})
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["warnings"], [])
        self.assertIn("(default)", report["lines"][0])

    def test_unknown_key_is_escaped(self) -> None:
        problems = promptbudget.config_problems({"prompt_budgets": {"bad\x1b[0m": 1}})
        self.assertEqual(len(problems), 1)
        self.assertNotIn("\x1b", problems[0])


if __name__ == "__main__":
    unittest.main()
