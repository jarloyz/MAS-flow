"""areafiles: recognising an index, validating its area files, lost indexes and listing limits."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import areafiles  # noqa: E402
import areaglobs  # noqa: E402

DOCS = areafiles.DOCUMENTS
PLAIN = "# Plain document\n\nNothing split here.\n"


def put(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


def index_text(stem: str, extra: str = "") -> str:
    return (
        f"{areafiles.MARKER}\nThis document is split: read every area file listed below before using it.\n\n# T\n\n"
        f"- area: areas/{stem}/core.md \u2014 core\n- area: areas/{stem}/extra.md\n{extra}"
    )


def area_text(covers: str) -> str:
    return f"---\ncovers: [{covers}]\n---\n### body\n"


class AreaFilesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.count = 0
        self.new_split()

    def new_split(self) -> None:
        self.count += 1
        root = self.dir / f"w{self.count}"
        self.state = root / "state"
        self.projects = {"a": root / "a", "b": root / "b"}
        put(root / "a" / "src" / "x.py", "x")
        put(root / "a" / "lib" / "y.py", "y")
        put(root / "b" / "lib" / "z.py", "z")
        for doc in DOCS:
            stem = doc[:-3]
            put(self.state / doc, index_text(stem))
            put(self.state / "areas" / stem / "core.md", area_text("a:src/**/*"))
            put(self.state / "areas" / stem / "extra.md", area_text("b:lib/*.py"))

    def run_inspect(self) -> dict:
        return areafiles.inspect(self.state, self.projects)

    def only_product_map(self) -> None:
        for doc in DOCS:
            if doc != "product_map.md":
                put(self.state / doc, PLAIN)
                shutil.rmtree(self.state / "areas" / doc[:-3])
        put(self.state / "areas" / "product_map" / "extra.md", area_text("b:lib/z.py"))

    def assert_problem(self, report: dict, expected: str) -> None:
        self.assertTrue(any(expected in p for p in report["problems"]), f"{expected!r} not in {report['problems']}")

    def area(self, name: str = "core") -> Path:
        return self.state / "areas" / "product_map" / f"{name}.md"

    def test_probe_directory_open_refuses_a_symlink(self) -> None:
        (self.dir / "real").mkdir()
        os.symlink(self.dir / "real", self.dir / "link")
        parent = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, parent)
        with self.assertRaises(OSError):
            os.open("link", areafiles._DIR_FLAGS, dir_fd=parent)
        os.close(os.open("real", areafiles._DIR_FLAGS, dir_fd=parent))

    def test_unsplit_documents_are_never_an_index(self) -> None:
        cases: dict[str, str | bytes] = {
            "plain": PLAIN,
            "lone area line": "# T\n\n- area: areas/product_map/core.md\n",
            "marker in a fence": f"# T\n```\n{areafiles.MARKER}\n```\n",
            "marker inline": f"# T\n\nUse `{areafiles.MARKER}` as the first line.\n",
            "marker mid sentence": f"# T\n\nthe line {areafiles.MARKER} starts a split\n",
            "areas table": "# T\n\n## Areas\n\n| area | file |\n|---|---|\n| core | core.md |\n",
            "over 4 MiB": b"x" * (areafiles.INDEX_CAP + 10),
            "not UTF-8": b"# T\n\xff\xfe\n",
            "unclosed fence": "# T\n```\nnever closed\n",
        }
        for label, content in cases.items():
            with self.subTest(label):
                for doc in DOCS:
                    put(self.state / doc, content)
                    (self.state / "areas" / doc[:-3]).mkdir(parents=True, exist_ok=True)
                    for leftover in (self.state / "areas" / doc[:-3]).iterdir():
                        leftover.unlink()
                report = self.run_inspect()
                self.assertEqual(
                    report, {"indexes": [], "areas": [], "problems": [], "warnings": [], "texts": {}}
                )

    def test_read_unsplit_accepts_plain_documents(self) -> None:
        fenced = "# T\n```\n- area: areas/product_map/core.md\n```\n"
        cases: dict[str, bytes] = {
            "plain": PLAIN.encode(),
            "fenced area line": fenced.encode(),
            "inline marker": f"# T\n\nUse `{areafiles.MARKER}` first.\n".encode(),
            "not UTF-8": b"# T\n\xff\xfe\n",
            "unclosed fence without area line": b"# T\n```\nnever closed\n",
        }
        for label, content in cases.items():
            with self.subTest(label):
                put(self.state / "product_map.md", content)
                self.assertEqual(areafiles.read_unsplit(self.state, "product_map.md"), areafiles.Unsplit("ok", len(content), ""))
        self.assertEqual(areafiles.read_unsplit(self.state, "nothing.md"), areafiles.Unsplit("absent", 0, ""))

    def test_read_unsplit_refuses_area_lines_without_the_marker(self) -> None:
        cases = {
            "no areas folder": "# T\n- area: areas/product_map/core.md\n",
            "indented": "# T\n  - area: areas/product_map/core.md\n",
            "upper case": "# T\n- AREA: areas/product_map/core.md\n",
            "unclosed fence then area line": "# T\n```\n- area: areas/product_map/core.md\n",
        }
        reasons = set()
        for label, content in cases.items():
            with self.subTest(label):
                self.new_split()
                put(self.state / "product_map.md", content)
                if label == "no areas folder":
                    shutil.rmtree(self.state / "areas" / "product_map")
                if label == "indented":
                    shutil.rmtree(self.state / "areas" / "product_map")
                    (self.state / "areas" / "product_map").mkdir()
                result = areafiles.read_unsplit(self.state, "product_map.md")
                self.assertEqual((result.state, result.bytes), ("refused", len(content)))
                self.assertTrue(result.reason)
                reasons.add(result.reason)
                report = self.run_inspect()
                if label in ("no areas folder", "indented"):
                    self.assertEqual([p for p in report["problems"] if "product_map" in p], [])
        self.assertEqual(len(reasons), 2)

    def test_read_unsplit_refuses_what_it_cannot_prove(self) -> None:
        target = self.dir / "target.md"
        put(target, PLAIN)
        link = self.state / "link.md"
        os.symlink(target, link)
        os.mkfifo(self.state / "fifo.md")
        (self.state / "dir.md").mkdir()
        put(self.state / "big.md", b"x" * (areafiles.INDEX_CAP + 10))
        put(self.state / "exact.md", index_text("exact"))
        put(self.state / "malformed.md", "<!-- masflow:index v2 -->\n# T\n")
        reasons = set()
        for name in ("link.md", "fifo.md", "dir.md", "big.md", "exact.md", "malformed.md"):
            with self.subTest(name):
                result = areafiles.read_unsplit(self.state, name)
                self.assertEqual(result.state, "refused")
                self.assertTrue(result.reason)
                reasons.add(result.reason)
        self.assertEqual(len(reasons), 6)
        self.assertEqual(areafiles.read_unsplit(self.state, "big.md").bytes, areafiles.INDEX_CAP + 10)

    def test_lost_index_is_a_problem(self) -> None:
        cases = {
            "lost marker": (PLAIN, "its first line is not exactly"),
            "lost marker, area lines remain": ("# T\n- area: areas/product_map/core.md\n", "while area lines remain"),
            "lost area lines": (f"{areafiles.MARKER}\n# T\n", "index lists no area"),
            "both lost": ("# T\n", "and it lists no area"),
        }
        for label, (content, expected) in cases.items():
            with self.subTest(label):
                self.new_split()
                put(self.state / "product_map.md", content)
                self.assert_problem(self.run_inspect(), expected)
        for kind in ("regular", "link", "fifo", "mode000"):
            with self.subTest(kind):
                if kind == "mode000" and os.geteuid() == 0:
                    self.skipTest("root reads mode 000 files")
                self.new_split()
                put(self.state / "product_map.md", PLAIN)
                (self.area()).unlink()
                (self.area("extra")).unlink()
                if kind == "regular":
                    put(self.area(), area_text("a:src/x.py"))
                elif kind == "link":
                    os.symlink(self.dir / "nowhere", self.area())
                elif kind == "fifo":
                    os.mkfifo(self.area())
                else:
                    put(self.area(), area_text("a:src/x.py"))
                    self.area().chmod(0)
                    self.addCleanup(self.area().chmod, 0o600)
                report = self.run_inspect()
                self.assert_problem(report, "product_map.md: areas/product_map/ holds 1 area file(s) but product_map.md is not a valid index")
        self.new_split()
        (self.state / "product_map.md").unlink()
        report = self.run_inspect()
        self.assert_problem(report, "the document is absent")
        self.assertEqual(report["texts"]["product_map.md"], [])
        self.new_split()
        (self.state / "product_map.md").unlink()
        (self.state / "product_map.md").mkdir()
        report = self.run_inspect()
        self.assert_problem(report, "the document cannot be read")
        self.assertEqual(report["texts"]["product_map.md"], [])

    def test_valid_split_has_no_findings(self) -> None:
        for newline in ("\n", "\r\n"):
            with self.subTest(repr(newline)):
                self.new_split()
                if newline != "\n":
                    for path in self.state.rglob("*.md"):
                        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
                report = self.run_inspect()
                self.assertEqual(report["problems"], [])
                self.assertEqual(report["warnings"], [])
                self.assertEqual(report["indexes"], list(DOCS))
                self.assertEqual(len(report["areas"]), 8)
                first = report["areas"][0]
                self.assertEqual(
                    (first["file"], first["document"], len(first["covers"])),
                    ("areas/core_architecture/core.md", "core_architecture.md", 1),
                )
                self.assertEqual(first["bytes"], len(first["text"].encode("utf-8")))
                for doc in DOCS:
                    labels = [label for label, _ in report["texts"][doc]]
                    self.assertEqual(labels, [doc, f"areas/{doc[:-3]}/core.md", f"areas/{doc[:-3]}/extra.md"])

    def test_malformed_index_is_a_problem(self) -> None:
        core = "- area: areas/product_map/core.md\n"
        cases: dict[str, tuple[str | bytes, str]] = {
            "marker on line 2": (f"# T\n{areafiles.MARKER}\n{core}", "not on the first line"),
            "version misspelled": (f"<!-- masflow:index v2 -->\n{core}", "line 1 looks like the index marker"),
            "letter case": (f"<!-- MASFLOW:INDEX v1 -->\n{core}", "line 1 looks like the index marker"),
            "BOM": (f"\ufeff{areafiles.MARKER}\n{core}", "line 1 looks like the index marker"),
            "marker repeated": (f"{areafiles.MARKER}\n{areafiles.MARKER}\n{core}", "marker repeated on line 2"),
            "misspelled later": (f"{areafiles.MARKER}\n<!--masflow:Index-->\n{core}", "misspelled index marker on line 2"),
            "absolute": (f"{areafiles.MARKER}\n- area: /etc/core.md\n", "absolute path"),
            "dot dot": (f"{areafiles.MARKER}\n- area: areas/product_map/../x.md\n", "'..' segment"),
            "other stem": (f"{areafiles.MARKER}\n- area: areas/lessons/core.md\n", "is not under areas/product_map/"),
            "bad name": (f"{areafiles.MARKER}\n- area: areas/product_map/Core.md\n", "bad area name"),
            "repeated": (f"{areafiles.MARKER}\n{core}{core}", "is listed more than once"),
            "none listed": (f"{areafiles.MARKER}\n# T\n", "index lists no area"),
            "too many": (
                f"{areafiles.MARKER}\n" + "".join(f"- area: areas/product_map/a{i}.md\n" for i in range(65)),
                "index lists 65 areas, more than 64",
            ),
            "not UTF-8": (f"{areafiles.MARKER}\n{core}".encode() + b"\xff\n", "index is not valid UTF-8"),
            "unclosed fence": (f"{areafiles.MARKER}\n{core}```\nopen\n", "code fence that is never closed"),
            "indented": (f"{areafiles.MARKER}\n  - area: areas/product_map/core.md\n", "must start exactly with '- area: '"),
            "upper case": (f"{areafiles.MARKER}\n- AREA: areas/product_map/core.md\n", "must start exactly with '- area: '"),
            "backtick": (f"{areafiles.MARKER}\n- area: `areas/product_map/core.md`\n", "backtick in an area line"),
            "trailing text": (f"{areafiles.MARKER}\n- area: areas/product_map/core.md and more\n", "must start with"),
        }
        for label, (content, expected) in cases.items():
            with self.subTest(label):
                self.new_split()
                put(self.state / "product_map.md", content)
                report = self.run_inspect()
                self.assertIn("product_map.md", report["indexes"])
                self.assert_problem(report, expected)

    def test_malformed_covers_is_a_problem(self) -> None:
        many = ", ".join(f"a:src/f{i}.py" for i in range(33))
        cases = {
            "no opening": ("covers: [a:src/x.py]\n---\n", "header has no opening '---'"),
            "no closing": ("---\ncovers: [a:src/x.py]\n", "header has no closing '---'"),
            "no covers line": ("---\n---\n", "header has no covers line"),
            "unknown key": ("---\ncoverz: [a:src/x.py]\n---\n", "header has an unknown key: 'coverz'"),
            "second key": ("---\ncovers: [a:src/x.py]\ncovers: [a:x]\n---\n", "header has a second key or line"),
            "not a list": ("---\ncovers: a:src/x.py\n---\n", "covers is not an inline list"),
            "empty list": ("---\ncovers: []\n---\n", "covers list is empty"),
            "empty entry": ("---\ncovers: [a:src/x.py, ]\n---\n", "covers list has an empty entry"),
            "repeated entry": ("---\ncovers: [a:src/x.py, a:src/x.py]\n---\n", "covers entry repeated"),
            "too many": (f"---\ncovers: [{many}]\n---\n", "covers has 33 entries, more than 32"),
            "no prefix": ("---\ncovers: [src/x.py]\n---\n", "no project prefix"),
            "unknown project": ("---\ncovers: [zz:src/x.py]\n---\n", "unknown project prefix"),
            "absolute glob": ("---\ncovers: [a:/etc/x]\n---\n", "absolute glob"),
            "dot dot glob": ("---\ncovers: [a:../x]\n---\n", "'..' segment"),
            "ends in double star": ("---\ncovers: [a:src/**]\n---\n", "**/*"),
            "mixed double star": ("---\ncovers: [a:src/a**]\n---\n", "'**' mixed into a segment"),
        }
        for label, (content, expected) in cases.items():
            with self.subTest(label):
                self.new_split()
                put(self.area(), content)
                self.assert_problem(self.run_inspect(), expected)
        with self.subTest("symlinked glob"):
            self.new_split()
            os.symlink(self.projects["a"] / "src", self.projects["a"] / "linked")
            put(self.area(), area_text("a:linked/x.py"))
            self.assert_problem(self.run_inspect(), "goes through a symbolic link")
        with self.subTest("problem names the file first"):
            self.new_split()
            put(self.area(), "---\n---\n")
            self.assertTrue(any(p.startswith("areas/product_map/core.md: ") for p in self.run_inspect()["problems"]))

    def test_missing_and_unlisted_areas_are_problems(self) -> None:
        put(self.state / "areas" / "product_map" / ".hidden.md", "x")
        put(self.state / "areas" / "product_map" / "notes.txt", "x")
        put(self.state / "areas" / ".cache", "x")
        put(self.state / "areas" / "README.txt", "x")
        self.assertEqual(self.run_inspect()["problems"], [])
        self.area().unlink()
        self.assert_problem(self.run_inspect(), "areas/product_map/core.md: listed but the file is missing")
        put(self.area(), area_text("a:src/x.py"))
        put(self.state / "areas" / "product_map" / "stray.md", "x")
        (self.state / "areas" / "product_map" / "sub").mkdir()
        os.symlink(self.dir, self.state / "areas" / "product_map" / "ln")
        (self.state / "areas" / "unknown_doc").mkdir()
        report = self.run_inspect()
        self.assert_problem(report, "areas/product_map/stray.md: an area file that product_map.md does not list")
        self.assert_problem(report, "areas/product_map/sub: a subdirectory that product_map.md does not list")
        self.assert_problem(report, "areas/product_map/ln: a symbolic link that product_map.md does not list")
        self.assert_problem(report, "areas/unknown_doc: a subdirectory that is not the folder of a state document")
        self.assertEqual(len(report["problems"]), 4)

    def test_symlinked_area_directories_are_refused(self) -> None:
        real = self.dir / "elsewhere"
        real.mkdir()
        with self.subTest("stem level with an index"):
            shutil.rmtree(self.state / "areas" / "product_map")
            os.symlink(real, self.state / "areas" / "product_map")
            report = self.run_inspect()
            self.assertEqual(
                report["problems"], ["areas/product_map: is a symbolic link; its area files are not read"]
            )
            self.assertEqual(len(report["areas"]), 6)
        with self.subTest("areas level with an index"):
            self.new_split()
            shutil.rmtree(self.state / "areas")
            os.symlink(real, self.state / "areas")
            report = self.run_inspect()
            self.assertEqual(report["problems"], ["areas: is a symbolic link; no area file is read"])
            self.assertEqual(report["areas"], [])
        with self.subTest("areas level without an index"):
            self.new_split()
            for doc in DOCS:
                put(self.state / doc, PLAIN)
            shutil.rmtree(self.state / "areas")
            os.symlink(real, self.state / "areas")
            self.assertEqual(self.run_inspect()["problems"], ["areas: is a symbolic link; no area file is read"])
        with self.subTest("stem level without an index"):
            self.new_split()
            for doc in DOCS:
                put(self.state / doc, PLAIN)
            shutil.rmtree(self.state / "areas" / "product_map")
            os.symlink(real, self.state / "areas" / "product_map")
            problems = self.run_inspect()["problems"]
            self.assertIn("areas/product_map: is a symbolic link; its area files are not read", problems)

    def test_all_problems_are_reported_together(self) -> None:
        put(self.state / "product_map.md", index_text("product_map", "- area: areas/product_map/Bad.md\n"))
        put(self.area(), "---\n---\n")
        put(self.state / "areas" / "product_map" / "stray.md", "x")
        put(self.state / "functional_map.md", PLAIN)
        report = self.run_inspect()
        for expected in (
            "bad area name",
            "areas/product_map/core.md: header has no covers line",
            "stray.md: an area file",
            "functional_map.md: areas/functional_map/ holds 2 area file(s)",
        ):
            self.assert_problem(report, expected)

    def test_long_lists_are_cut_with_a_count(self) -> None:
        for index in range(51):
            put(self.state / "areas" / "product_map" / f"stray{index:02d}.md", "x")
        report = self.run_inspect()
        self.assertEqual(len(report["problems"]), 51)
        self.assertEqual(report["problems"][-1], "product_map.md: 1 more problems not listed")
        self.new_split()
        entries = lambda start: ", ".join(f"a:none{i}.py" for i in range(start, start + 26))  # noqa: E731
        put(self.area(), area_text(entries(0)))
        put(self.area("extra"), area_text(entries(26)))
        report = self.run_inspect()
        self.assertEqual(report["problems"], [])
        self.assertEqual(len(report["warnings"]), 51)
        self.assertEqual(report["warnings"][-1], "product_map.md: 2 more warnings not listed")

    def test_unmatched_glob_is_a_warning(self) -> None:
        self.projects["c"] = self.dir / "missing_project"
        put(self.area(), area_text("a:nothing/*.py, c:src/*.py"))
        report = self.run_inspect()
        self.assertEqual(report["problems"], [])
        self.assertEqual(len([w for w in report["warnings"] if "matches no file" in w]), 2)
        self.assertIn("areas/product_map/core.md: covers entry 'a:nothing/*.py' matches no file", report["warnings"])
        self.new_split()
        put(self.area(), area_text("a:**/*.nomatch"))
        with mock.patch.object(areaglobs, "MAX_ENTRIES", 1):
            report = self.run_inspect()
        self.assertEqual(report["problems"], [])
        self.assertTrue(any("search stopped" in w and "a:**/*.nomatch" in w for w in report["warnings"]))

    def test_total_entries_are_shared_by_all_globs(self) -> None:
        self.only_product_map()
        os.symlink(self.projects["a"] / "src", self.projects["a"] / "linkdir")
        put(self.area(), area_text("a:**/*.n1, a:**/*.n2, a:src/**/*.n3, a:linkdir/x.py"))
        with mock.patch.object(areafiles, "TOTAL_ENTRIES", 3):
            report = self.run_inspect()
        stopped = [w for w in report["warnings"] if "search stopped" in w]
        self.assertEqual(len(stopped), 3)
        self.assertFalse(any("a:linkdir/x.py" in w for w in stopped))
        self.assertEqual(len(report["problems"]), 1)
        self.assertIn("covers entry 'a:linkdir/x.py' goes through a symbolic link", report["problems"][0])

    def test_unopenable_state_directory_is_a_run_problem(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can open any directory")
        os.chmod(self.state, 0o311)
        self.addCleanup(os.chmod, self.state, 0o755)
        report = self.run_inspect()
        self.assertEqual(report["problems"], ["state directory: cannot be opened or listed; no area file is read"])
        self.assertEqual(report["areas"], [])

    def test_missing_state_directory_has_no_problem(self) -> None:
        report = areafiles.inspect(self.dir / "no-such-state", self.projects)
        self.assertEqual((report["problems"], report["warnings"], report["areas"]), ([], [], []))

    def test_unsafe_area_files_are_problems_without_blocking(self) -> None:
        secret = self.dir / "secret.txt"
        put(secret, "SECRETTEXT")
        self.area().unlink()
        os.symlink(secret, self.area())
        self.area("extra").unlink()
        os.mkfifo(self.area("extra"))
        shutil.rmtree(self.state / "areas" / "functional_map" / "core.md", ignore_errors=True)
        (self.state / "areas" / "functional_map" / "core.md").unlink()
        (self.state / "areas" / "functional_map" / "core.md").mkdir()
        report = self.run_inspect()
        self.assert_problem(report, "areas/product_map/core.md: is a symbolic link, not read")
        self.assert_problem(report, "areas/product_map/extra.md: is a FIFO, not read")
        self.assert_problem(report, "areas/functional_map/core.md: is a directory, not a file")
        self.assertEqual(len(report["areas"]), 5)
        self.assertNotIn("SECRETTEXT", json.dumps(report))
        if os.geteuid() != 0:
            self.new_split()
            self.area().chmod(0)
            self.addCleanup(self.area().chmod, 0o600)
            self.assert_problem(self.run_inspect(), "areas/product_map/core.md: cannot be read")

    def test_read_caps_are_problems(self) -> None:
        header = area_text("a:src/x.py")
        put(self.area(), header + "x" * (areafiles.AREA_CAP - len(header.encode())))
        report = self.run_inspect()
        self.assertEqual(report["problems"], [])
        product = next(a for a in report["areas"] if a["file"] == "areas/product_map/core.md")
        self.assertEqual(product["bytes"], areafiles.AREA_CAP)
        put(self.area(), header + "x" * (areafiles.AREA_CAP - len(header.encode()) + 1))
        report = self.run_inspect()
        self.assert_problem(report, f"area is {areafiles.AREA_CAP + 1} bytes, over the read cap of {areafiles.AREA_CAP} bytes")
        self.assertNotIn("areas/product_map/core.md", [a["file"] for a in report["areas"] if a["document"] == "product_map.md"])
        put(self.area(), header)
        base = index_text("product_map")
        put(self.state / "product_map.md", base + "x" * (areafiles.INDEX_CAP - len(base.encode())))
        self.assertEqual(
            [p for p in self.run_inspect()["problems"] if "over the read cap" in p], []
        )
        put(self.state / "product_map.md", base + "x" * (areafiles.INDEX_CAP - len(base.encode()) + 1))
        put(self.state / "areas" / "product_map" / "stray.md", "x")
        report = self.run_inspect()
        self.assertEqual(
            report["problems"],
            [f"product_map.md: index is {areafiles.INDEX_CAP + 1} bytes, over the read cap of {areafiles.INDEX_CAP} bytes; it is not validated"],
        )
        self.assertEqual(report["texts"]["product_map.md"], [])

    def test_unreadable_document_with_areas_fails_closed(self) -> None:
        (self.state / "product_map.md").unlink()
        os.mkfifo(self.state / "product_map.md")
        report = self.run_inspect()
        self.assert_problem(report, "product_map.md: areas/product_map/ holds 2 area file(s)")
        self.assert_problem(report, "the document cannot be read")
        (self.state / "product_map.md").unlink()
        report = self.run_inspect()
        self.assert_problem(report, "the document is absent")
        self.assertNotIn("product_map.md", report["indexes"])

    def test_untrusted_text_is_escaped(self) -> None:
        put(self.state / "product_map.md", f"{areafiles.MARKER}\n- area: areas/product_map/\u202ex.md\n- area: areas/product_map/core.md\n- area: areas/product_map/extra.md\n")
        put(self.area(), "---\n\x1bkey: [a:src/x.py]\n---\n")
        put(self.area("extra"), "---\ncovers: [a:\x85foo, a:" + "q" * 300 + "]\n---\n")
        report = self.run_inspect()
        joined = "\n".join(report["problems"] + report["warnings"])
        for raw in ("\u202e", "\x85", "\x1b"):
            self.assertNotIn(raw, joined)
        for escaped in ("\\u202e", "\\x85", "\\x1b"):
            self.assertIn(escaped, joined)
        self.assertTrue(all(len(p) < 450 for p in report["problems"]))


if __name__ == "__main__":
    unittest.main()
