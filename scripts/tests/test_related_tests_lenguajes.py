from __future__ import annotations

import argparse
import contextlib
import io
import shlex
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import masflow  # noqa: E402
import related_tests as rt  # noqa: E402
from test_related_tests import CORE, ENTERPRISE, expand, make_repo, stub_runner  # noqa: E402

PY_TEMPLATE = "cd {project} && {workspace}/.venv/bin/python -m pytest -q {file}"
TS_TEMPLATE = "cd {project} && node scripts/ejecutar_tests.mjs {file}"


def run_cli(root: Path, project: dict, group: str) -> tuple[str, str, int]:
    args = argparse.Namespace(project=project["name"], base="origin/main", group=group, json=False, only=[])
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            masflow.cmd_related_tests(masflow.Workspace(root, {"projects": [project]}), args)
        except SystemExit as exc:
            code = exc.code or 0
    return out.getvalue(), err.getvalue(), code


def project_with(template: str, patterns: list[str]) -> dict:
    return {"name": "p", "path": "proj", "tests": {"file": template}, "test_groups": {"CAP-X-01": patterns}}


def all_words(commands: list[str]) -> list[str]:
    words: list[str] = []
    for command in commands:
        for word in shlex.split(command):
            words.append(word)
            if " && " in word:
                words.extend(shlex.split(word))
    return words


class LanguageCommandsTest(unittest.TestCase):
    def test_py_group_prints_pytest_command(self) -> None:
        root = make_repo({"proj/tests/test_a.py": "x", "proj/tests/b_test.py": "x"})
        project = project_with(PY_TEMPLATE, ["tests/*.py"])
        out, _, code = run_cli(root, project, "CAP-X-01")
        self.assertEqual(0, code)
        self.assertNotIn("no related tests", out)
        lines = out.strip().splitlines()
        self.assertEqual(1, len(lines))
        words = shlex.split(lines[0])
        self.assertEqual(["cd", str(root / "proj"), "&&", f"{root}/.venv/bin/python", "-m", "pytest", "-q"], words[:7])
        self.assertEqual(["tests/b_test.py", "tests/test_a.py"], words[7:])

    def test_ts_group_prints_file_runner_command(self) -> None:
        root = make_repo({"proj/tests/x.test.ts": "x", "proj/tests/y.test.tsx": "x"})
        project = project_with(TS_TEMPLATE, ["tests/*.ts", "tests/*.tsx"])
        out, _, code = run_cli(root, project, "CAP-X-01")
        self.assertEqual(0, code)
        lines = out.strip().splitlines()
        self.assertEqual(1, len(lines))
        self.assertTrue(lines[0].startswith(f"cd {root / 'proj'} && node scripts/ejecutar_tests.mjs"))
        self.assertEqual(["tests/x.test.ts", "tests/y.test.tsx"], shlex.split(lines[0])[-2:])

    def test_every_json_test_in_exactly_one_command(self) -> None:
        selections = {
            "php": ["tests/ATest.php", "tests/BTest.php"],
            "py": ["tests/test_a.py", "tests/b_test.py"],
            "ts": ["tests/a.test.ts", "tests/b.test.tsx"],
            "php_js": ["tests/ATest.php", "apps/shop/tests/cart.test.js"],
        }
        for name, tests in selections.items():
            with self.subTest(name):
                commands = rt.build_commands(CORE, expand, tests, [])
                words = all_words(commands)
                for test in tests:
                    expected = "tests/cart.test.js" if test.endswith(".js") else test
                    self.assertEqual(1, words.count(expected), (test, commands))

    def test_php_js_commands_unchanged_in_mixed_selection(self) -> None:
        cmds = rt.build_commands(ENTERPRISE, expand, ["tests/A/ATest.php", "apps/shop/tests/cart.test.js"], [])
        self.assertEqual(
            [
                "cd /ws/mudrais && ./vendor/bin/sail test /var/www/mudrais-enterprise/tests/A/ATest.php",
                "cd /ws/mudrais && ./vendor/bin/sail bash -c 'cd /var/www/mudrais-enterprise/apps/shop && npx jest tests/cart.test.js'",
            ],
            cmds,
        )

    def test_dash_leading_file_gets_dot_slash(self) -> None:
        root = make_repo({"proj/-rf.py": "x"})
        project = project_with(PY_TEMPLATE, ["-rf.py"])
        out, _, _ = run_cli(root, project, "CAP-X-01")
        words = shlex.split(out.strip())
        self.assertIn("./-rf.py", words)
        self.assertNotIn("-rf.py", words)
        self.assertEqual(["-q"], [w for w in words if w.startswith("-") and w != "-m"])

    def test_hostile_py_ts_names_quoted(self) -> None:
        names = ["tests/test_a b.py", "tests/test_a;x.py", "tests/test_$(x).py", "tests/a;b.test.ts"]
        commands = rt.build_commands(CORE, expand, [*names, "tests/test_n\nl.py"], [])
        self.assertEqual(1, len(commands))
        words = shlex.split(commands[0])
        for name in names:
            self.assertEqual(1, words.count(name))
        self.assertNotIn("tests/test_n\nl.py", words)
        for command in commands:
            self.assertNotIn("\n", command)
            self.assertNotIn("\r", command)


class NamingTest(unittest.TestCase):
    def test_is_test_file_py_ts_pairs(self) -> None:
        for path in ("tests/test_a.py", "tests/sub/a_test.py", "tests/a.test.ts", "apps/x/tests/a.test.tsx"):
            self.assertTrue(rt.is_test_file(path), path)
        for path in ("tests/conftest.py", "tests/herramientas/publicar_spot.py", "src/test_a.py", "tests/a.ts"):
            self.assertFalse(rt.is_test_file(path), path)

    def test_py_name_convention(self) -> None:
        tests = ["tests/test_foo.py", "tests/foo_test.py", "tests/test_foobar.py", "tests/test___init__.py"]
        self.assertEqual(["tests/foo_test.py", "tests/test_foo.py"], rt.map_tests(["src/foo.py"], tests, lambda p: ""))
        self.assertEqual([], rt.map_tests(["src/__init__.py"], tests, lambda p: ""))

    def test_ts_name_convention(self) -> None:
        tests = ["tests/foo.test.ts", "tests/foo.test.tsx", "tests/foobar.test.ts"]
        self.assertEqual(["tests/foo.test.ts", "tests/foo.test.tsx"], rt.map_tests(["src/foo.tsx"], tests, lambda p: ""))
        self.assertEqual(["tests/foo.test.ts", "tests/foo.test.tsx"], rt.map_tests(["src/foo.ts"], tests, lambda p: ""))

    def test_explicit_unchanged_py_test_included(self) -> None:
        repo = make_repo({"tests/test_a.py": "x"})
        result, _ = rt.related(CORE, repo, expand, "origin/main", runner=stub_runner({}), only=["tests/test_a.py"])
        self.assertEqual(["tests/test_a.py"], result["tests"])


class SafePathTest(unittest.TestCase):
    def test_is_safe_path_boundaries(self) -> None:
        pairs = [
            ("\u001f", " "), ("~", "\u007f"), ("\u2029", "\u202f"), ("\u202e", "\u202f"),
            ("\u2065", "\u2066"), ("\u2069", "\u206a"), ("\u200d", "\u200e"), ("\u200f", "\u2010"),
            ("\u0084", "\u0085"), ("\u0085", "\u0086"), ("\u2027", "\u2028"), ("\u2028", "\u202f"),
            ("\u061b", "\u061c"), ("\u061c", "\u061d"),
        ]
        unsafe_first = {"\u001f", "\u202e", "\u2069", "\u200f", "\u2029", "\u0085", "\u2028", "\u061c"}
        for first, second in pairs:
            safe, unsafe = (second, first) if first in unsafe_first else (first, second)
            self.assertTrue(rt.is_safe_path(f"a{safe}b"), repr(safe))
            self.assertFalse(rt.is_safe_path(f"a{unsafe}b"), repr(unsafe))

    def test_describe_path_is_ascii_and_bounded(self) -> None:
        text = rt.describe_path("tests/\u202e" + "x" * 300 + "tail.py")
        self.assertTrue(text.isascii())
        self.assertLessEqual(len(text), rt.DESCRIBE_LIMIT)
        self.assertTrue(text.endswith("tail.py"))

    def test_control_char_test_name_never_in_commands(self) -> None:
        bad_chars = ["\u0001", "\u000a", "\u007f", "\u202e", "\u2066", "\u200f"]
        for char in bad_chars:
            with self.subTest(char=repr(char)):
                name = f"tests/test_a{char}b.py"
                described = rt.describe_path(name)
                repo = make_repo({"tests/test_ok.py": "x", name: "x"})

                def runner(args: list[str], name: str = name) -> str:
                    return f"{name}\0" if args == ["diff", "--name-only", "-z"] else ""

                for kwargs in ({"runner": runner}, {"runner": stub_runner({}), "only": [name, "tests/test_ok.py"]}):
                    result, code = rt.related(CORE, repo, expand, "origin/main", detail=True, **kwargs)
                    self.assertEqual(0, code)
                    self.assertNotIn(name, result["tests"])
                    self.assertNotIn(name, result["files_changed"])
                    self.assertNotIn(char, "".join(result["commands"]))
                    self.assertIn(f"unsafe path ignored: {described}", result["warnings"])
                result, _ = rt.related(
                    {**CORE, "test_groups": {"G": ["tests/*.py"]}}, repo, expand, "origin/main", group="G", detail=True,
                )
                self.assertEqual(["tests/test_ok.py"], result["tests"])
                self.assertIn(f"unsafe path ignored: {described}", result["warnings"])

                root = make_repo({f"proj/{n}": "x" for n in ("tests/test_ok.py", name)})
                out, err, code = run_cli(root, project_with("t {file}", ["tests/*.py"]), "CAP-X-01")
                self.assertEqual(0, code)
                self.assertEqual("t tests/test_ok.py", out.strip())
                self.assertIn(described, err)
                self.assertNotIn(f"a{char}b", out + err)

    def test_normalize_only_keeps_unsafe_value_for_filtering(self) -> None:
        repo = make_repo({})
        normalized, ignored = rt.normalize_only(repo, ["/abs/\u202ex.py"])
        self.assertEqual(["/abs/\u202ex.py"], normalized)
        self.assertEqual([], ignored)
        with self.assertRaises(ValueError):
            rt.normalize_only(repo, ["/abs/\u0000x.py"])

    def test_detail_off_keeps_result_shape(self) -> None:
        result, _ = rt.related(CORE, make_repo({}), expand, "origin/main", runner=stub_runner({}))
        self.assertNotIn("warnings", result)


if __name__ == "__main__":
    unittest.main()
