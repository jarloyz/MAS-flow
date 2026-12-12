from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import related_imports as ri  # noqa: E402
import related_tests as rt  # noqa: E402
from test_related_tests import CORE, expand  # noqa: E402
from test_related_tests_subproyecto import GIT_ENV, config, git, make_git_repo, run_cli, write  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
WORKSPACE = Path(__file__).resolve().parents[3]


def cli_subprocess(root: Path, args: list[str], flags: list[str] | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    (root / "masflow.config.json").write_text(json.dumps(config()), encoding="utf-8")
    cmd = [sys.executable, *(flags or []), str(SCRIPTS / "masflow.py"), "--workspace", str(root), "related-tests",
           "--project", "p", "--base", "main", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**os.environ, **GIT_ENV})


def reasons_of(root: Path, **kwargs) -> dict:
    out, err, code = run_cli(root, config(), **kwargs)
    assert code == 0, err
    return json.loads(out)


class PythonImportTest(unittest.TestCase):
    def test_python_import_forms(self) -> None:
        source = (
            "import os, pkg.alias as al\n"
            "from pkg import (\n    a,\n    b as bee,\n)\n"
            "from prod.verticales import publicacion_animatic\n"
            "from . import helper\n"
            "from .sibling import thing\n"
            "def late():\n    import deep.mod\n"
            "# import commented\n"
            "text = 'import in_string'\n"
        )
        names = ri.python_modules(source, "tests/test_x.py")
        for expected in ("pkg.alias", "pkg", "pkg.a", "pkg.b", "prod.verticales.publicacion_animatic", "tests",
                         "tests.helper", "tests.sibling", "tests.sibling.thing", "deep.mod"):
            self.assertIn(expected, names)
        self.assertNotIn("commented", names)
        self.assertNotIn("in_string", names)
        self.assertTrue(ri.python_matches(names, "verticales/publicacion_animatic.py"))
        self.assertTrue(ri.python_matches(names, "pkg/a.py"))
        self.assertTrue(ri.python_matches(names, "pkg/__init__.py"))
        self.assertTrue(ri.python_matches(names, "tests/sibling.py"))
        self.assertTrue(ri.python_matches(names, "deep/mod.py"))

    def test_python_non_matches(self) -> None:
        self.assertFalse(ri.python_matches({"a.bc"}, "a/b.py"))
        self.assertFalse(ri.python_matches({"xa.b"}, "a/b.py"))
        self.assertFalse(ri.python_matches({"a"}, "a/c.py"))
        self.assertFalse(ri.python_matches({"a"}, "__init__.py"))
        self.assertFalse(ri.python_matches({"a"}, "a/b.ts"))
        names = ri.python_modules("x = 'import a.b'\n# from a import b\n", "tests/test_x.py")
        self.assertEqual(set(), names)

    def test_relative_import_levels(self) -> None:
        self.assertEqual({"x"}, ri.python_modules("from .. import x\n", "tests/test_a.py"))
        self.assertEqual({"pkg.tests.m"}, ri.python_modules("from .m import *\n", "pkg/tests/test_a.py"))
        self.assertEqual(set(), ri.python_modules("from ... import x\n", "tests/test_a.py"))

    def test_related_import_reason_in_json(self) -> None:
        root = make_git_repo({
            "proj/mod/foo.py": "x = 1\n", "proj/tests/test_alpha.py": "from mod import foo\n",
            "proj/tests/test_other.py": "import mod.other\n",
        })
        write(root, {"proj/mod/foo.py": "x = 2\n"})
        data = reasons_of(root)
        self.assertEqual(["tests/test_alpha.py"], data["tests"])
        self.assertEqual({"tests/test_alpha.py": ["import"]}, data["reasons"])

    def test_unreadable_python_raises(self) -> None:
        for source in ("def (:\n", "x = 1\0\n", "(" * 100000):
            with self.subTest(source=source[:10]):
                with self.assertRaises(ri.Unreadable) as ctx:
                    ri.python_modules(source, "tests/test_x.py")
                self.assertNotIn("def", str(ctx.exception))


class TypeScriptImportTest(unittest.TestCase):
    def test_ts_specifier_forms(self) -> None:
        source = (
            "import { a, type B,\n  c } from '../src/mod';\n"
            "import type { T } from \"../src/types\";\n"
            "export * from './reexport';\n"
            "import './side';\n"
            "const lazy = await import('../src/lazy');\n"
            "const r = require('./cjs');\n"
            "import react from 'react';\n"
        )
        specs = ri.ts_specifiers(source)
        self.assertEqual({"../src/mod", "../src/types", "./reexport", "./side", "../src/lazy", "./cjs", "react"}, specs)
        self.assertIn("src/mod.ts", ri.ts_targets("tests/a.test.ts", "../src/mod"))
        self.assertIn("src/mod/index.tsx", ri.ts_targets("tests/a.test.ts", "../src/mod"))
        self.assertIn("src/mod.ts", ri.ts_targets("tests/a.test.ts", "../src/mod.js"))
        self.assertIn("src/mod.tsx", ri.ts_targets("tests/a.test.ts", "../src/mod.jsx"))
        self.assertEqual(set(), ri.ts_targets("tests/a.test.ts", "react"))
        self.assertEqual(set(), ri.ts_targets("tests/a.test.ts", "../../../fuera"))

    def test_related_ts_import_selected(self) -> None:
        root = make_git_repo({
            "proj/src/mod.ts": "export const a = 1;\n", "proj/src/dir/index.ts": "export const d = 1;\n",
            "proj/src/types.ts": "export type T = 1;\n",
            "proj/tests/uno.test.ts": "import { a,\n type B } from '../src/mod';\n",
            "proj/tests/dos.test.ts": "import type { T } from '../src/types.js';\nimport d from '../src/dir';\n",
            "proj/tests/ajeno.test.ts": "import react from 'react';\nimport x from '../../../fuera';\n",
        })
        write(root, {"proj/src/mod.ts": "export const a = 2;\n"})
        data = reasons_of(root)
        self.assertEqual(["tests/uno.test.ts"], data["tests"])
        self.assertEqual(["import"], data["reasons"]["tests/uno.test.ts"])
        write(root, {"proj/src/types.ts": "export type T = 2;\n", "proj/src/dir/index.ts": "export const d = 2;\n"})
        data = reasons_of(root)
        self.assertEqual(["tests/dos.test.ts", "tests/uno.test.ts"], data["tests"])

    def test_hostile_ts_text_is_linear(self) -> None:
        for text in ("import {" * (ri.MAX_SOURCE_BYTES // 8), "from " + " " * ri.MAX_SOURCE_BYTES, "require(" * (ri.MAX_SOURCE_BYTES // 8)):
            started = time.monotonic()
            ri.ts_specifiers(text)
            self.assertLess(time.monotonic() - started, 5.0)


class SafeReadingTest(unittest.TestCase):
    def test_syntax_error_test_skipped_with_warning_exit_0(self) -> None:
        root = make_git_repo({"proj/mod/foo.py": "x = 1\n", "proj/tests/test_broken.py": "def (:\n"})
        write(root, {"proj/mod/foo.py": "x = 2\n"})
        out, err, code = run_cli(root, config())
        self.assertEqual(0, code)
        self.assertIn("test_broken.py", err)
        self.assertEqual([], json.loads(out)["tests"])

    def test_analysis_never_executes_test_code(self) -> None:
        sentinel = Path(tempfile.mkdtemp()) / "ran"
        root = make_git_repo({
            "proj/mod/foo.py": "x = 1\n",
            "proj/tests/test_evil.py": f"from mod import foo\nopen({str(sentinel)!r}, 'w').write('x')\n",
        })
        write(root, {"proj/mod/foo.py": "x = 2\n"})
        before = set(sys.modules)
        data = reasons_of(root)
        self.assertEqual(["tests/test_evil.py"], data["tests"])
        self.assertFalse(sentinel.exists())
        self.assertEqual(set(), set(sys.modules) - before)

    def test_analyzer_source_has_no_dynamic_loading(self) -> None:
        banned = {"importlib", "runpy", "subprocess", "os", "sys", "exec", "eval", "compile", "__import__"}
        tree = ast.parse((SCRIPTS / "related_imports.py").read_text(encoding="utf-8"))
        seen: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                seen.add(node.id)
            elif isinstance(node, ast.Attribute):
                seen.add(node.attr)
            elif isinstance(node, ast.Import):
                seen.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                seen.add((node.module or "").split(".")[0])
        self.assertEqual(set(), seen & banned)

    def test_fifo_named_like_test_is_skipped_without_blocking(self) -> None:
        root = make_git_repo({"proj/mod/foo.py": "x = 1\n", "proj/tests/test_ok.py": "from mod import foo\n"})
        write(root, {"proj/mod/foo.py": "x = 2\n"})
        os.mkfifo(root / "proj/tests/test_x.py")
        os.symlink("/dev/zero", root / "proj/tests/test_zero.py")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "links")
        write(root, {"proj/mod/foo.py": "x = 3\n"})
        proc = cli_subprocess(root, ["--json"], timeout=30)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual(["tests/test_ok.py"], json.loads(proc.stdout)["tests"])
        self.assertIn("test_x.py", proc.stderr)
        self.assertIn("test_zero.py", proc.stderr)

    def test_unreadable_sources_skipped_with_warning(self) -> None:
        cap = ri.MAX_SOURCE_BYTES
        head = "from mod import foo\n"
        inside = head + "#" * (cap - len(head))
        outside = inside + "#"
        self.assertEqual(cap, len(inside.encode()))
        outer = Path(tempfile.mkdtemp()) / "fuera.py"
        outer.write_text("from mod import foo\n", encoding="utf-8")
        root = make_git_repo({"proj/mod/foo.py": "x = 1\n", "proj/tests/test_fit.py": inside,
                              "proj/tests/test_big.py": outside, "proj/tests/test_deep.py": "(" * 100000})
        (root / "proj/tests/test_bin.py").write_bytes(b"from mod import foo\n# \xff\xfe\n")
        os.symlink(outer, root / "proj/tests/test_link.py")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "sources")
        write(root, {"proj/mod/foo.py": "x = 2\n"})
        out, err, code = run_cli(root, config())
        self.assertEqual(0, code, err)
        self.assertEqual(["tests/test_fit.py"], json.loads(out)["tests"])
        for name in ("test_big", "test_bin", "test_link", "test_deep"):
            self.assertIn(f"{name}.py", err)

    def test_read_source_rejects_swap_to_fifo_after_check(self) -> None:
        root = Path(tempfile.mkdtemp()).resolve()
        os.mkfifo(root / "f.py")
        warnings: set[str] = set()
        with mock.patch.object(rt, "regular_file_inside", return_value=True):
            self.assertIsNone(rt.read_source(root, "f.py", warnings))
        self.assertEqual(1, len(warnings))

    def test_stderr_holds_only_escaped_masflow_warnings(self) -> None:
        root = make_git_repo({"proj/mod/foo.py": "x = 1\n"})
        name = "proj/tests/test_a b$c.py"
        write(root, {name: "from mod import foo\nx = '\\d'\ny = 1 is 1\n", "proj/mod/foo.py": "x = 2\n"})
        os.mkfifo(root / "proj/tests/test_f$ x.py")
        proc = cli_subprocess(root, ["--json"], flags=["-W", "default"])
        self.assertEqual(0, proc.returncode, proc.stderr)
        lines = [line for line in proc.stderr.splitlines() if line]
        self.assertTrue(lines)
        for line in lines:
            self.assertTrue(line.startswith("masflow: warning: "), line)
        self.assertEqual(["tests/test_a b$c.py"], json.loads(proc.stdout)["tests"])


class DetailTest(unittest.TestCase):
    def test_name_import_group_listed_once_and_stable(self) -> None:
        files = {"proj/mod/foo.py": "x = 1\n", "proj/tests/test_foo.py": "from mod import foo\n"}
        root = make_git_repo(files)
        write(root, {"proj/mod/foo.py": "x = 2\n"})
        cfg = config(groups={"CAP-X": ["tests/test_foo.py"]})
        first = run_cli(root, cfg, group="CAP-X")
        second = run_cli(root, cfg, group="CAP-X")
        self.assertEqual(first, second)
        data = json.loads(first[0])
        self.assertEqual(["tests/test_foo.py"], data["tests"])
        self.assertEqual({"tests/test_foo.py": ["group", "import", "name"]}, data["reasons"])
        self.assertEqual(1, len(data["commands"]))

    def test_reference_and_changed_reasons(self) -> None:
        repo = Path(tempfile.mkdtemp())
        write(repo, {"src/Foo.php": "<?php", "tests/UsesTest.php": "new Foo();", "tests/OtherTest.php": "x"})
        result, _ = rt.related(CORE, repo, expand, "main", runner=lambda args: "src/Foo.php\0tests/OtherTest.php\0"
                               if args[:2] == ["diff", "--name-only"] and "main...HEAD" in args[-1] else "", detail=True)
        self.assertEqual(["reference"], result["reasons"]["tests/UsesTest.php"])
        self.assertEqual(["changed"], result["reasons"]["tests/OtherTest.php"])

    def test_missing_file_template_warns(self) -> None:
        root = make_git_repo({"proj/mod/foo.py": "x = 1\n", "proj/tests/test_foo.py": "pass\n"})
        write(root, {"proj/mod/foo.py": "x = 2\n"})
        cfg = {"projects": [{"name": "p", "path": "proj", "tests": {}}]}
        out, err, code = run_cli(root, cfg)
        self.assertEqual(0, code)
        self.assertIn("no tests.file template", err)
        self.assertEqual([], json.loads(out)["commands"])

    def test_missing_git_binary_degrades_group_mode(self) -> None:
        repo = Path(tempfile.mkdtemp())
        write(repo, {"tests/test_g.py": "pass\n"})
        project = {**CORE, "test_groups": {"CAP-G": ["tests/test_g.py"]}}
        with mock.patch.object(rt.subprocess, "run", side_effect=FileNotFoundError("git")):
            with self.assertRaises(rt.GitError):
                rt.git_runner(repo)(["status"])
            result, code = rt.related(project, repo, expand, "main", group="CAP-G", detail=True)
            self.assertEqual(0, code)
            self.assertEqual(["tests/test_g.py"], result["tests"])
            self.assertFalse(result["base_resolved"])
            self.assertTrue(any("git changes unavailable" in w for w in result["warnings"]))
            with self.assertRaises(rt.GitError):
                rt.related(project, repo, expand, "main")

    @unittest.skipUnless(
        (WORKSPACE / "masflow.config.json").is_file()
        and {"sobrecarga_video", "remotion"} <= {p.get("name") for p in json.loads((WORKSPACE / "masflow.config.json").read_text(encoding="utf-8")).get("projects", [])},
        "needs the estudio_video workspace config (projects sobrecarga_video and remotion)",
    )
    def test_synthetic_workspace_shape(self) -> None:
        cfg = json.loads((WORKSPACE / "masflow.config.json").read_text(encoding="utf-8"))
        by_name = {p["name"]: p for p in cfg["projects"]}
        group = "CAP-ANIMATIC-01"
        root = make_git_repo({
            "prod/verticales/publicacion_animatic.py": "x = 1\n",
            "prod/tests/test_g.py": "pass\n",
            "prod/tests/test_pub.py": "from prod.verticales import publicacion_animatic\n",
            "prod/app/src/a.ts": "export const a = 1;\n",
            "prod/app/tests/g.test.ts": "import { a } from '../src/a';\n",
        })
        py_cfg = {"name": "p", "path": "prod", "tests": {"file": by_name["sobrecarga_video"]["tests"]["file"]},
                  "test_groups": {group: ["tests/test_g.py"]}}
        ts_cfg = {"name": "p", "path": "prod/app", "tests": {"file": by_name["remotion"]["tests"]["file"]},
                  "test_groups": {group: ["tests/g.test.ts"]}}
        for project, expected_cmd, expected_tests in (
            (py_cfg, "pytest", ["tests/test_g.py"]), (ts_cfg, "ejecutar_tests.mjs", ["tests/g.test.ts"]),
        ):
            out, err, code = run_cli(root, {"projects": [project]}, group=group)
            data = json.loads(out)
            self.assertEqual(0, code, err)
            self.assertEqual(expected_tests, data["tests"])
            self.assertIn(expected_cmd, data["commands"][0])
        out, err, code = run_cli(root, {"projects": [py_cfg]}, only=["verticales/publicacion_animatic.py"])
        self.assertEqual(["tests/test_pub.py"], json.loads(out)["tests"], err)
        self.assertEqual(["import"], json.loads(out)["reasons"]["tests/test_pub.py"])
        out, err, code = run_cli(root, {"projects": [ts_cfg]}, only=["src/a.ts"])
        self.assertEqual(["tests/g.test.ts"], json.loads(out)["tests"], err)


if __name__ == "__main__":
    unittest.main()
