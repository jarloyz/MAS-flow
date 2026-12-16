"""METHOD-9c slice 2: which state files to read for a set of changed files (module level)."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import areafiles  # noqa: E402
import contextfiles  # noqa: E402

MARKER = areafiles.MARKER
DOCS = areafiles.DOCUMENTS


class ContextCase(unittest.TestCase):
    """Workspace `ws` with the project `app` at `ws/app` and the state directory `ws/.masflow`."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(os.path.realpath(self.tmp.name)) / "ws"
        self.state = self.ws / ".masflow"
        self.app = self.ws / "app"
        (self.app / "src").mkdir(parents=True)
        (self.app / "docs").mkdir()
        (self.app / "src" / "a.py").write_text("a\n", encoding="utf-8")
        (self.app / "docs" / "d.md").write_text("d\n", encoding="utf-8")
        self.state.mkdir()
        self.projects = {"app": self.app}

    def put(self, relative: str, text: str) -> Path:
        path = self.state / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def split(self, doc: str, areas: dict[str, str]) -> None:
        stem = doc[:-3]
        shutil.rmtree(self.state / "areas" / stem, ignore_errors=True)
        lines = "".join(f"- area: areas/{stem}/{name}.md\n" for name in areas)
        self.put(doc, f"{MARKER}\nSplit.\n\n{lines}")
        for name, covers in areas.items():
            self.put(f"areas/{stem}/{name}.md", f"---\ncovers: [{covers}]\n---\n### {name}\n")

    def run_ctx(self, *files: str, projects=None) -> dict:
        return contextfiles.run(self.state, self.ws, projects or self.projects, list(files))

    def doc(self, result: dict, name: str) -> dict:
        return next(d for d in result["data"]["documents"] if d["document"] == name)

    def split_one(self) -> None:
        self.split("product_map.md", {"code": "app:src/**/*", "docs": "app:docs/*.md", "misc": "app:misc/*"})


class SelectionTest(ContextCase):
    def test_realpath_resolves_a_missing_tail(self):
        (self.ws / "link").symlink_to(self.app / "src")
        resolved = os.path.realpath(self.ws / "link" / "missing" / "x.py")
        self.assertEqual(resolved, str(self.app / "src" / "missing" / "x.py"))

    def test_selects_index_and_matching_areas_only(self):
        self.split_one()
        result = self.run_ctx("app/src/a.py")
        self.assertEqual(result["status"], "success", result)
        doc = self.doc(result, "product_map.md")
        self.assertEqual(doc["mode"], "areas")
        self.assertEqual(doc["areas"], ["areas/product_map/code.md"])
        self.assertEqual(doc["read"], [str(self.state / "product_map.md"), str(self.state / "areas/product_map/code.md")])
        self.assertEqual(doc["matched"], ["app:src/a.py"])
        self.assertEqual(doc["unmatched"], [])
        self.assertEqual(result["data"]["files"], ["app:src/a.py"])

    def test_unmatched_file_selects_all_areas_of_that_document_only(self):
        self.split_one()
        self.split("functional_map.md", {"one": "app:src/*.py", "two": "app:other/*"})
        (self.app / "tools").mkdir()
        (self.app / "tools" / "t.sh").write_text("t\n", encoding="utf-8")
        result = self.run_ctx("app/src/a.py", "app/tools/t.sh")
        product = self.doc(result, "product_map.md")
        self.assertEqual(product["mode"], "all_areas")
        self.assertEqual(product["areas"], ["areas/product_map/code.md", "areas/product_map/docs.md", "areas/product_map/misc.md"])
        self.assertEqual(product["unmatched"], ["app:tools/t.sh"])
        self.assertEqual(product["matched"], ["app:src/a.py"])
        functional = self.doc(result, "functional_map.md")
        self.assertEqual(functional["mode"], "all_areas")
        self.assertEqual(len(functional["areas"]), 2)
        only = self.run_ctx("app/src/a.py")
        self.assertEqual(self.doc(only, "functional_map.md")["areas"], ["areas/functional_map/one.md"])

    def test_missing_file_selects_like_an_existing_one(self):
        self.split_one()
        existing = self.run_ctx("app/src/a.py")
        missing = self.run_ctx("app/src/never/there.py")
        self.assertEqual(self.doc(missing, "product_map.md")["areas"], self.doc(existing, "product_map.md")["areas"])
        self.assertEqual(missing["status"], "success")

    def test_unsplit_document_is_listed_whole(self):
        self.put("core_architecture.md", "# Core\nrules\n")
        result = self.run_ctx("app/src/a.py")
        doc = self.doc(result, "core_architecture.md")
        self.assertEqual((doc["mode"], doc["areas"], doc["bytes"]), ("whole", [], len("# Core\nrules\n")))
        self.assertEqual(doc["read"], [str(self.state / "core_architecture.md")])

    def test_absent_document_is_reported_absent(self):
        result = self.run_ctx("app/src/a.py")
        for name in DOCS:
            doc = self.doc(result, name)
            self.assertEqual((doc["mode"], doc["read"], doc["bytes"]), ("absent", [], 0))
        self.assertEqual(result["data"]["bytes"], 0)

    def test_bytes_are_the_files_to_read(self):
        self.split_one()
        self.put("core_architecture.md", "# Core\n")
        result = self.run_ctx("app/src/a.py", "app/docs/d.md")
        total = 0
        for doc in result["data"]["documents"]:
            expected = sum(os.stat(path).st_size for path in doc["read"])
            self.assertEqual(doc["bytes"], expected, doc["document"])
            total += expected
        self.assertEqual(result["data"]["bytes"], total)
        self.assertGreater(total, 0)

    def test_stale_areas_are_named(self):
        self.split_one()
        result = self.run_ctx("app/src/a.py")
        doc = self.doc(result, "product_map.md")
        self.assertEqual(doc["stale"], ["areas/product_map/misc.md"])
        self.assertEqual(result["data"]["check_warnings"], 1)

    def test_stale_is_every_unselected_area_when_the_warning_list_is_cut(self):
        areas = {f"a{i}": f"app:nothing{i}/*" for i in range(52)}
        areas["code"] = "app:src/**/*"
        self.split("product_map.md", areas)
        result = self.run_ctx("app/src/a.py")
        doc = self.doc(result, "product_map.md")
        self.assertEqual(doc["areas"], ["areas/product_map/code.md"])
        self.assertEqual(len(doc["stale"]), 52)


class StateRefusalTest(ContextCase):
    def test_broken_state_is_refused_without_selection(self):
        self.split_one()
        self.put("areas/product_map/code.md", "no header\n")
        result = self.run_ctx("app/src/a.py")
        self.assertEqual(result["status"], "needs_human")
        self.assertNotIn("documents", result["data"])
        self.assertEqual(result["data"]["problems"][0]["document"], "product_map.md")

        self.unsplit_product_with_area_lines()
        result = self.run_ctx("app/src/a.py")
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(result["data"]["problems"][0]["document"], "product_map.md")
        self.assertNotIn("documents", result["data"])

        missing = contextfiles.run(self.ws / "nostate", self.ws, self.projects, ["app/src/a.py"])
        self.assertEqual(missing["status"], "needs_human")
        self.assertEqual(missing["data"]["problems"], [{"document": None, "reason": "state directory is missing"}])

    def unsplit_product_with_area_lines(self) -> None:
        self.put("product_map.md", "# Map\n- area: areas/product_map/code.md\n")

    def test_one_broken_document_refuses_the_whole_run(self):
        self.split("product_map.md", {"code": "app:src/**/*"})
        self.put("repository_map.md", "# Repo\n- area: areas/repository_map/x.md\n")
        result = self.run_ctx("app/src/a.py")
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual({p["document"] for p in result["data"]["problems"]}, {"repository_map.md"})
        self.assertNotIn("documents", result["data"])

    def test_unsplit_refused_by_read_unsplit_stops_the_run(self):
        self.put("core_architecture.md", "x" * 10)
        with mock.patch.object(areafiles, "read_unsplit", return_value=areafiles.Unsplit("refused", 0, "is a FIFO, not read")):
            result = self.run_ctx("app/src/a.py")
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(result["data"]["problems"][0], {"document": "core_architecture.md", "reason": "is a FIFO, not read"})


class InputTest(ContextCase):
    def refused(self, *files: str, **kw) -> dict:
        result = self.run_ctx(*files, **kw)
        self.assertEqual(result["status"], "rejected", (files, result))
        self.assertNotIn("documents", result["data"])
        return result

    def test_bad_input_is_refused(self):
        self.split_one()
        outside = self.ws / "outside"
        outside.mkdir()
        (outside / "o.py").write_text("o\n", encoding="utf-8")
        (self.app / "leave").symlink_to(outside)
        (self.ws / "app2").mkdir()
        (self.ws / "app2" / "x.py").write_text("x\n", encoding="utf-8")
        cases = {
            "": "empty name", "app/src/../a.py": "'..' segment", "app/src/": "trailing slash",
            "app/src": "is a directory", "app": "is a project root", "outside/o.py": "is outside every project",
            "app/leave/o.py": "is outside every project", "app2/x.py": "is outside every project",
            "/etc/passwd": "is outside every project", "app/a\x00b": "contains a NUL character",
        }
        for name, reason in cases.items():
            result = self.refused(name)
            self.assertEqual(result["data"]["refused"][0]["reason"], reason, name)
        self.assertEqual(self.refused()["data"]["refused"][0]["reason"], "no files given")

    def test_main_checkout_is_refused_with_a_project_at_the_workspace_root(self):
        main = self.state / ".main" / "repo" / "f.py"
        main.parent.mkdir(parents=True)
        main.write_text("f\n", encoding="utf-8")
        (self.ws / "viewlink").symlink_to(main.parent)
        for projects in ({"app": self.ws}, {"app": self.app, "root": self.ws}):
            for name in (".masflow/.main/repo/f.py", str(main), "viewlink/f.py", ".masflow/.main/none.py"):
                result = self.refused(name, projects=projects)
                self.assertEqual(result["data"]["refused"][0]["reason"], "is under the .main checkout", name)
        self.assertEqual(self.run_ctx(".masflow/x.py", projects={"app": self.ws})["status"], "success")

    def test_many_bad_files_list_at_most_fifty(self):
        result = self.refused(*[f"bad{i}/" for i in range(51)])
        self.assertEqual(len(result["data"]["refused"]), 50)
        self.assertIn("51 bad file", result["summary"])

    def deep_name(self, total: int, tail: str = "x.py") -> str:
        """Relative name under `app` whose absolute path has `total` parts, file name included."""
        fill = total - (len(self.ws.parts) - 1) - 2
        return "/".join(["app", *["d"] * fill, tail])

    def test_path_depth_limit(self):
        self.split("product_map.md", {"all": "app:**/*"})
        name = self.deep_name(contextfiles.MAX_PARTS)
        self.assertEqual(len(Path(os.path.normpath(self.ws / name)).parts) - 1, 64)
        ok = self.run_ctx(name)
        self.assertEqual(ok["status"], "success", ok)
        self.assertEqual(len(ok["data"]["files"]), 1)
        too_deep = self.deep_name(65)
        real = os.path.realpath

        def guarded(path, *args, **kwargs):
            if "/d/d/d" in str(path):
                raise AssertionError("no disk call on the too deep path")
            return real(path, *args, **kwargs)

        with mock.patch("os.path.realpath", guarded), mock.patch("os.path.isdir", side_effect=AssertionError("no disk call")):
            result = contextfiles.run(self.state, self.ws, {"app": self.app}, [too_deep])
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["data"]["refused"][0]["reason"], "more than 64 path parts")
        self.assertNotIn("documents", result["data"])
        self.assertNotIn("files", result["data"])

    def test_link_to_a_target_over_the_depth_limit_is_refused(self):
        self.split("product_map.md", {"all": "app:**/*"})
        deep = self.app.joinpath(*["d"] * (contextfiles.MAX_PARTS + 1 - len(self.app.parts)))
        deep.mkdir(parents=True)
        (deep / "x.py").write_text("x\n", encoding="utf-8")
        self.assertEqual(len((deep / "x.py").parts) - 1, 65)
        (self.app / "short.py").symlink_to(deep / "x.py")
        result = self.refused("app/short.py")
        self.assertEqual(result["data"]["refused"][0]["reason"], "more than 64 path parts")
        self.assertNotIn("files", result["data"])
        self.assertEqual(self.run_ctx("app/src/a.py")["data"]["files"], ["app:src/a.py"])

    def test_relative_paths_use_the_workspace_root(self):
        self.split_one()
        elsewhere = Path(self.tmp.name) / "cwd"
        (elsewhere / "src").mkdir(parents=True)
        previous = os.getcwd()
        os.chdir(elsewhere)
        try:
            result = self.run_ctx("app/src/a.py")
            self.assertEqual(result["data"]["files"], ["app:src/a.py"])
            self.assertEqual(self.refused("src/a.py")["data"]["refused"][0]["reason"], "is outside every project")
        finally:
            os.chdir(previous)

    def test_absolute_path_inside_a_project_is_accepted(self):
        self.split_one()
        result = self.run_ctx(str(self.app / "docs" / "d.md"))
        self.assertEqual(self.doc(result, "product_map.md")["areas"], ["areas/product_map/docs.md"])

    def test_nested_project_files_match_both_projects(self):
        inner = self.app / "inner"
        inner.mkdir()
        (inner / "n.py").write_text("n\n", encoding="utf-8")
        projects = {"app": self.app, "inner": inner}
        self.split("product_map.md", {"outer": "app:inner/*.py", "nested": "inner:*.py", "none": "app:docs/*"})
        result = self.run_ctx("app/inner/n.py", projects=projects)
        self.assertEqual(result["data"]["files"], ["inner:n.py"])
        doc = self.doc(result, "product_map.md")
        self.assertEqual(doc["areas"], ["areas/product_map/outer.md", "areas/product_map/nested.md"])
        self.assertEqual(doc["mode"], "areas")

    def test_link_inside_a_project_counts_as_its_target(self):
        (self.app / "docs" / "alias.md").symlink_to(self.app / "src" / "a.py")
        self.split("product_map.md", {"code": "app:src/*.py", "docs": "app:docs/*.md", "misc": "app:misc/*"})
        result = self.run_ctx("app/docs/alias.md")
        doc = self.doc(result, "product_map.md")
        self.assertEqual((doc["mode"], doc["areas"]), ("areas", ["areas/product_map/code.md", "areas/product_map/docs.md"]))
        self.assertEqual(result["data"]["files"], ["app:src/a.py"])
        self.split("product_map.md", {"code": "app:src/*.py", "docs": "app:nowhere/*", "misc": "app:misc/*"})
        result = self.run_ctx("app/docs/alias.md")
        doc = self.doc(result, "product_map.md")
        self.assertEqual((doc["mode"], len(doc["areas"])), ("all_areas", 3))
        self.split("product_map.md", {"code": "app:nowhere/*", "docs": "app:docs/*.md"})
        doc = self.doc(self.run_ctx("app/docs/alias.md"), "product_map.md")
        self.assertEqual((doc["mode"], len(doc["areas"])), ("all_areas", 2))

    def test_linked_project_root_ancestor_gives_the_parts_below_it(self):
        (self.ws / "lnk").symlink_to(self.app)
        self.split_one()
        result = self.run_ctx("lnk/src/a.py")
        self.assertEqual(self.doc(result, "product_map.md")["areas"], ["areas/product_map/code.md"])


class BudgetTest(ContextCase):
    def setUp(self) -> None:
        super().setUp()
        (self.app / "README.md").write_text("r\n", encoding="utf-8")
        self.split("product_map.md", {"readme": "app:README.md"})

    def test_match_budget_refuses(self):
        # chars 9 * 9 + 4 * (1 + 4) * (1 + 1) = 121
        with mock.patch.object(contextfiles, "MATCH_BUDGET", 120):
            result = self.run_ctx("app/README.md")
        self.assertEqual(result["status"], "needs_human")
        self.assertEqual(result["data"], {"cost": 121, "budget": 120})
        self.assertNotIn("documents", result["data"])

    def test_same_path_in_both_forms_is_charged_once(self):
        with mock.patch.object(contextfiles, "MATCH_BUDGET", 121):
            self.assertEqual(self.run_ctx("app/README.md")["status"], "success")
            self.assertEqual(self.run_ctx("./app/./README.md", str(self.app / "README.md"))["status"], "success")

    def test_a_link_with_a_different_target_is_charged_twice(self):
        (self.app / "ALIAS.md").symlink_to(self.app / "README.md")
        # second form: 9 * 8 + 40 = 112
        with mock.patch.object(contextfiles, "MATCH_BUDGET", 232):
            self.assertEqual(self.run_ctx("app/ALIAS.md")["status"], "needs_human")
        with mock.patch.object(contextfiles, "MATCH_BUDGET", 233):
            self.assertEqual(self.run_ctx("app/ALIAS.md")["status"], "success")

    def test_globs_of_other_projects_are_charged(self):
        lib = self.ws / "lib"
        lib.mkdir()
        (lib / "x.py").write_text("x\n", encoding="utf-8")
        self.split("product_map.md", {"readme": "app:README.md", "other": "lib:x.py"})
        projects = {"app": self.app, "lib": lib}
        # 121 for the app glob plus 8 + 1 for the lib glob
        with mock.patch.object(contextfiles, "MATCH_BUDGET", 129):
            self.assertEqual(self.run_ctx("app/README.md", projects=projects)["status"], "needs_human")
        with mock.patch.object(contextfiles, "MATCH_BUDGET", 130):
            self.assertEqual(self.run_ctx("app/README.md", projects=projects)["status"], "success")

    def test_charge_bounds_the_matching_time(self):
        import time

        import areaglobs
        shapes = (
            ("**/" * 65 + "x", ["d"] * 2000 + ["x2"]),
            ("**/a/" * 32 + "x", ["a"] * 2000 + ["y"]),
            ("**/*/" * 32 + "x", ["a"] * 2000 + ["y"]),
            ("**/x", ["d"] * 2000 + ["y"]),
            ("x", ["y"]),
            ("*" + "a" * 60 + "b", ["a" * 5000]),
        )
        for text, names in shapes:
            glob = areaglobs.parse("app:" + text, {"app"})
            parts = tuple(names)
            cost = contextfiles.match_cost({("app", parts)}, [glob])
            reps = max(1, 2_000_000 // cost)
            best = float("inf")
            for _ in range(3):
                started = time.perf_counter()
                for _ in range(reps):
                    areaglobs.matches(glob, parts)
                best = min(best, time.perf_counter() - started)
            self.assertLess(best / (reps * cost) * 1e9, 150, text[:20])


if __name__ == "__main__":
    unittest.main()
