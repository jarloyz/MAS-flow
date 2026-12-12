from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import masflow  # noqa: E402
import related_tests as rt  # noqa: E402
from test_related_tests import CORE, expand, make_repo, stub_runner  # noqa: E402

GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
TEMPLATE = "cd {project} && {workspace}/.venv/bin/python -m pytest -q {file}"


def git(root: Path, *args: str) -> str:
    cmd = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, check=True, capture_output=True, text=True, env=GIT_ENV).stdout


def write(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def make_git_repo(files: dict[str, str]) -> Path:
    root = Path(tempfile.mkdtemp()).resolve()
    git(root, "init", "-q", "-b", "main")
    write(root, files)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root


def config(path: str = "proj", groups: dict | None = None) -> dict:
    project: dict = {"name": "p", "path": path, "tests": {"file": TEMPLATE}}
    if groups:
        project["test_groups"] = groups
    return {"projects": [project]}


def run_cli(root: Path, cfg: dict, only: list[str] | None = None, group: str | None = None,
            as_json: bool = True, base: str = "main") -> tuple[str, str, int]:
    args = argparse.Namespace(project="p", base=base, group=group, json=as_json, only=only or [])
    out, err = io.StringIO(), io.StringIO()
    code = 0
    previous = {k: os.environ.get(k) for k in GIT_ENV if k.startswith("GIT_CONFIG")}
    os.environ.update({k: v for k, v in GIT_ENV.items() if k.startswith("GIT_CONFIG")})
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                masflow.cmd_related_tests(masflow.Workspace(root, cfg), args)
            except SystemExit as exc:
                code = exc.code or 0
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return out.getvalue(), err.getvalue(), code


def base_files() -> dict[str, str]:
    return {"proj/mod/foo.py": "x = 1\n", "proj/tests/test_foo.py": "pass\n", "proj/tests/test_bar.py": "pass\n",
            "proj/mod/bar.py": "y = 1\n", "proj/mod/baz.py": "z = 1\n", "proj/tests/test_baz.py": "pass\n"}


class SubfolderProjectTest(unittest.TestCase):
    def test_subfolder_project_only_three_forms_same_non_empty(self) -> None:
        root = make_git_repo(base_files())
        write(root, {"proj/mod/foo.py": "x = 2\n"})
        for form in (str(root / "proj/mod/foo.py"), "proj/mod/foo.py", "mod/foo.py"):
            with self.subTest(form=form):
                out, err, code = run_cli(root, config(), only=[form])
                self.assertEqual(0, code, err)
                self.assertEqual(["tests/test_foo.py"], json.loads(out)["tests"])

    def test_subfolder_project_every_diff_source_is_project_relative(self) -> None:
        root = make_git_repo(base_files())
        write(root, {"proj/mod/foo.py": "x = 2\n"})  # unstaged
        write(root, {"proj/mod/bar.py": "y = 2\n"})
        git(root, "add", "proj/mod/bar.py")  # staged
        write(root, {"proj/mod/new.py": "n = 1\n"})  # untracked
        git(root, "checkout", "-q", "-b", "feature")
        write(root, {"proj/mod/baz.py": "z = 2\n"})
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "baz")  # committed against main
        files, resolved = rt.changed_files(root / "proj", "main", rt.git_runner(root / "proj"))
        self.assertTrue(resolved)
        self.assertEqual(["mod/bar.py", "mod/baz.py", "mod/foo.py", "mod/new.py"], files)

    def test_changed_files_prefix_is_matched_by_component(self) -> None:
        root = make_git_repo({**base_files(), "proj2/mod/foo.py": "a", "other/x.py": "b", "root.py": "c"})
        write(root, {"proj2/mod/foo.py": "a2", "other/x.py": "b2", "root.py": "c2", "proj/proj/x.py": "n"})
        files, _ = rt.changed_files(root / "proj", "main", rt.git_runner(root / "proj"))
        self.assertEqual(["proj/x.py"], files)

    def test_nested_project_does_not_select_child_tests(self) -> None:
        root = make_git_repo({"prod/a.py": "a", "prod/tests/test_a.py": "t", "prod/app/b.py": "b", "prod/app/tests/test_b.py": "t"})
        write(root, {"prod/a.py": "a2", "prod/app/b.py": "b2"})
        out, _, code = run_cli(root, config("prod"))
        data = json.loads(out)
        self.assertEqual(0, code)
        self.assertEqual(["a.py", "app/b.py"], data["files_changed"])
        self.assertEqual(["tests/test_a.py"], data["tests"])

    def test_workspace_relative_vs_project_relative_ambiguity(self) -> None:
        root = make_git_repo({"proj/proj/x.py": "1", "proj/mod/y.py": "1", "proj/tests/test_x.py": "t", "proj/tests/test_y.py": "t"})
        write(root, {"proj/proj/x.py": "2", "proj/mod/y.py": "2"})
        repo = root / "proj"
        self.assertEqual((["proj/x.py"], []), rt.normalize_only(repo, ["proj/x.py"], root))
        self.assertEqual((["proj/x.py"], []), rt.normalize_only(repo, ["proj/proj/x.py"], root))
        self.assertEqual((["mod/y.py"], []), rt.normalize_only(repo, ["proj/mod/y.py"], root))
        self.assertEqual((["mod/y.py"], []), rt.normalize_only(repo, ["mod/y.py"], root))

    def test_only_existing_unchanged_module_selected(self) -> None:
        root = make_git_repo(base_files())
        out, _, code = run_cli(root, config(), only=["mod/foo.py"])
        data = json.loads(out)
        self.assertEqual(0, code)
        self.assertEqual(["mod/foo.py"], data["files_changed"])
        self.assertEqual(["tests/test_foo.py"], data["tests"])

    def test_only_fifo_or_directory_not_included_explicitly(self) -> None:
        root = make_git_repo(base_files())
        os.mkfifo(root / "proj/mod/x.py")
        (root / "proj/mod/y.py").mkdir()
        outcome: list = []

        def work() -> None:
            outcome.append(run_cli(root, config(), only=["mod/x.py", "mod/y.py"]))

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(10)
        self.assertFalse(thread.is_alive(), "blocked on a FIFO")
        out, _, code = outcome[0]
        self.assertEqual(0, code)
        self.assertEqual([], json.loads(out)["files_changed"])
        self.assertFalse(rt.regular_file_inside(root / "proj", "mod/x.py"))
        self.assertFalse(rt.regular_file_inside(root / "proj", "mod/y.py"))

    def test_only_unchanged_php_source_still_not_selected(self) -> None:
        root = make_git_repo({**base_files(), "proj/app/Foo.php": "<?php", "proj/tests/FooTest.php": "<?php"})
        out, _, _ = run_cli(root, config(), only=["app/Foo.php"])
        data = json.loads(out)
        self.assertEqual([], data["files_changed"])
        self.assertEqual([], data["tests"])

    def test_only_outside_project_ignored_with_warning(self) -> None:
        root = make_git_repo({**base_files(), "other/x.py": "1"})
        os.symlink(root / "other", root / "proj/link")
        out, err, code = run_cli(root, config(), only=["../other/x.py", "/etc/passwd", "link/x.py"])
        self.assertEqual(0, code)
        self.assertEqual([], json.loads(out)["files_changed"])
        self.assertEqual(3, err.count("is outside project 'p'; ignored"))

    def test_cli_only_empty_or_nul_exits_2_naming_only(self) -> None:
        root = make_git_repo(base_files())
        for value in ("", "a\u0000b"):
            with self.subTest(value=repr(value)):
                out, err, code = run_cli(root, config(), only=[value])
                self.assertEqual(2, code)
                self.assertIn("--only", err)
                self.assertEqual("", out)

    def test_group_union_diff_lists_once(self) -> None:
        root = make_git_repo(base_files())
        write(root, {"proj/mod/foo.py": "x = 2\n", "proj/mod/bar.py": "y = 2\n"})
        cfg = config(groups={"CAP-X-01": ["tests/test_foo.py"]})
        out, _, code = run_cli(root, cfg, group="CAP-X-01")
        data = json.loads(out)
        self.assertEqual(0, code)
        self.assertEqual(["tests/test_bar.py", "tests/test_foo.py"], data["tests"])
        self.assertEqual(1, len(data["commands"]))
        self.assertEqual(1, data["commands"][0].count("tests/test_foo.py"))

    def test_only_and_group_combined(self) -> None:
        root = make_git_repo(base_files())
        write(root, {"proj/mod/bar.py": "y = 2\n", "proj/mod/baz.py": "z = 2\n"})
        cfg = config(groups={"CAP-X-01": ["tests/test_foo.py"]})
        out, _, _ = run_cli(root, cfg, group="CAP-X-01", only=["mod/bar.py"])
        self.assertEqual(["tests/test_bar.py", "tests/test_foo.py"], json.loads(out)["tests"])

    def test_group_without_git_keeps_group_only(self) -> None:
        root = Path(tempfile.mkdtemp()).resolve()
        write(root, base_files())
        cfg = config(groups={"CAP-X-01": ["tests/test_foo.py"]})
        out, err, code = run_cli(root, cfg, group="CAP-X-01")
        data = json.loads(out)
        self.assertEqual(0, code)
        self.assertEqual(["tests/test_foo.py"], data["tests"])
        self.assertFalse(data["base_resolved"])
        self.assertIn("not resolved", err)

    def test_group_git_failure_keeps_group_via_runner(self) -> None:
        repo = make_repo({"tests/test_a.py": "x"})
        project = {**CORE, "test_groups": {"G": ["tests/test_a.py"]}}

        def run(args: list[str]) -> str:
            raise rt.GitError("boom")
        result, code = rt.related(project, repo, expand, "main", group="G", runner=run, detail=True)
        self.assertEqual(0, code)
        self.assertEqual(["tests/test_a.py"], result["tests"])
        self.assertFalse(result["base_resolved"])
        self.assertTrue(any("group only" in w for w in result["warnings"]))

    def test_group_and_diff_union_stub(self) -> None:
        repo = make_repo({"tests/Cap/ATest.php": "x", "tests/FooServiceTest.php": "x", "src/FooService.php": "y"})
        project = {**CORE, "test_groups": {"CAP-X-01": ["tests/Cap/*Test.php"]}}
        runner = stub_runner({"diff --name-only": "src/FooService.php\n"})
        result, code = rt.related(project, repo, expand, "origin/main", group="CAP-X-01", runner=runner)
        self.assertEqual(0, code)
        self.assertEqual(["tests/Cap/ATest.php", "tests/FooServiceTest.php"], result["tests"])
        self.assertEqual(["src/FooService.php"], result["files_changed"])
        self.assertTrue(result["base_resolved"])

    def test_group_and_diff_dedup_stub(self) -> None:
        repo = make_repo({"tests/Cap/ATest.php": "x"})
        project = {**CORE, "test_groups": {"CAP-X-01": ["tests/Cap/*Test.php"]}}
        runner = stub_runner({"diff --name-only": "tests/Cap/ATest.php\n"})
        result, _ = rt.related(project, repo, expand, "origin/main", group="CAP-X-01", runner=runner)
        self.assertEqual(["tests/Cap/ATest.php"], result["tests"])

    def test_group_base_unresolved_reported_stub(self) -> None:
        repo = make_repo({"tests/Cap/ATest.php": "x"})
        project = {**CORE, "test_groups": {"CAP-X-01": ["tests/Cap/*Test.php"]}}

        def run(args: list[str]) -> str:
            if args[-1].endswith("...HEAD"):
                raise rt.GitError("bad")
            return ""
        result, _ = rt.related(project, repo, expand, "nope", group="CAP-X-01", runner=run)
        self.assertFalse(result["base_resolved"])
        self.assertEqual(["tests/Cap/ATest.php"], result["tests"])

    def test_file_argument_dash_prefix_only_on_substituted_value(self) -> None:
        command = rt._file_command("cd {project} && run tests/{file}", expand, ["tests/-x.py"])
        self.assertIn("tests/./-x.py", command)
        self.assertIn("cd /ws/proj", command)

    def test_cli_no_related_tests_text_and_exit_0(self) -> None:
        root = make_git_repo(base_files())
        out, _, code = run_cli(root, config(), as_json=False)
        self.assertEqual(0, code)
        self.assertEqual("no related tests", out.strip())


if __name__ == "__main__":
    unittest.main()
