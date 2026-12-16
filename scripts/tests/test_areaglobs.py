"""areaglobs: covers entry parsing and the no-follow, capped search for one matching file."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import areaglobs  # noqa: E402

PROJECTS = ("app", "lib")


class AreaGlobsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "root"
        self.root.mkdir()
        self.outside = Path(self._tmp.name) / "outside"
        self.outside.mkdir()
        (self.outside / "f.py").write_text("x", encoding="utf-8")

    def touch(self, rel: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")

    def find(self, text: str, limit: int = areaglobs.MAX_ENTRIES) -> areaglobs.Found:
        return areaglobs.search(self.root, areaglobs.parse(f"app:{text}", PROJECTS), limit)

    def test_bad_entries_are_refused(self) -> None:
        cases = [
            ("src/*.py", "no project prefix"),
            ("other:src/*.py", "unknown project prefix"),
            ("app:", "empty glob"),
            ("app:/etc/*", "absolute glob"),
            ("app:a/../b", "'..' segment"),
            ("app:a//b", "empty or '.' segment"),
            ("app:./a", "empty or '.' segment"),
            ("app:a/", "empty or '.' segment"),
            ("app:-rf", "glob starts with '-'"),
            ("app::x", "glob starts with ':'"),
            ("app:a[1].py", "forbidden character"),
            ("app:{a,b}", "forbidden character"),
            ("app:!a", "forbidden character"),
            ("app:a\\b", "forbidden character"),
            ("app:'a'", "forbidden character"),
            ("app:a\x00b", "forbidden character"),
            ("app:a\u202eb", "forbidden character"),
            ("app:a\ud800b", "forbidden character"),
            ("app:a**/b", "'**' mixed into a segment"),
            ("app:" + "a" * 201, "longer than 200 characters"),
            ("app:src/**", "glob ends in '**', which matches no file; use '**/*'"),
            ("app:**", "glob ends in '**', which matches no file; use '**/*'"),
        ]
        for entry, reason in cases:
            with self.subTest(entry=entry):
                with self.assertRaises(areaglobs.GlobError) as raised:
                    areaglobs.parse(entry, PROJECTS)
                self.assertIn(reason, str(raised.exception))
        self.assertEqual(len({reason for _, reason in cases}), 12)
        glob = areaglobs.parse("lib:src/**/*.py", PROJECTS)
        self.assertEqual((glob.project, glob.segments, glob.text), ("lib", ("src", "**", "*.py"), "src/**/*.py"))
        self.assertEqual(areaglobs.parse("app:a:b", PROJECTS).text, "a:b")

    def test_wildcards_stay_in_one_segment(self) -> None:
        self.touch("a/b/c.py")
        self.touch(".hidden.py")
        self.assertEqual(self.find("*/c.py").outcome, "none")
        self.assertEqual(self.find("a/*/c.py").outcome, "matched")
        self.assertEqual(self.find("a/**/c.py").outcome, "matched")
        self.assertEqual(self.find("**/c.py").outcome, "matched")
        self.assertEqual(self.find("a/b/**/c.py").outcome, "matched")
        self.assertEqual(self.find("a/?/c.py").outcome, "matched")
        self.assertEqual(self.find("a/??/c.py").outcome, "none")
        self.assertEqual(self.find("*.py").outcome, "matched")
        self.assertEqual(self.find("a/b/C.py").outcome, "none")
        self.assertEqual(self.find("a/b").outcome, "none")
        with self.assertRaises(areaglobs.GlobError):
            areaglobs.parse("app:a/**", PROJECTS)
        self.touch("a/direct.py")
        self.touch("a/x/y/z/deep.py")
        self.assertEqual(self.find("a/**/*").outcome, "matched")
        self.assertEqual(self.find("a/**/direct.py").outcome, "matched")
        self.assertEqual(self.find("a/**/deep.py").outcome, "matched")
        self.assertEqual(self.find("a/**/*.js").outcome, "none")

    def test_literal_symlink_is_reported(self) -> None:
        os.symlink(self.outside, self.root / "dirlink")
        os.symlink(self.outside / "f.py", self.root / "filelink.py")
        self.touch("real/f.py")
        os.symlink(self.root / "real", self.root / "inner")
        os.symlink(self.root / "real" / "f.py", self.root / "real" / "g.py")
        self.assertEqual(self.find("dirlink/f.py").outcome, "symlink")
        self.assertEqual(self.find("dirlink/*.py").outcome, "symlink")
        self.assertEqual(self.find("filelink.py").outcome, "symlink")
        self.assertEqual(self.find("inner/f.py").outcome, "symlink")
        self.assertEqual(self.find("real/g.py").outcome, "symlink")
        self.assertEqual(self.find("real/f.py").outcome, "matched")
        self.assertEqual(self.find("missing/f.py").outcome, "none")
        self.assertEqual(self.find("missing/*.py").outcome, "none")

    def test_wildcards_never_follow_symlinks(self) -> None:
        os.symlink(self.outside, self.root / "dirlink")
        os.symlink(self.outside / "f.py", self.root / "filelink.py")
        self.assertEqual(self.find("*/f.py").outcome, "none")
        self.assertEqual(self.find("**/f.py").outcome, "none")
        self.assertEqual(self.find("*.py").outcome, "none")
        self.touch("real/only_here.py")
        os.symlink(self.root / "real", self.root / "inner")
        # The file is reachable as real/only_here.py and as inner/only_here.py: only the real path may match.
        self.assertEqual(self.find("in*/only_here.py").outcome, "none")
        self.assertEqual(self.find("inner*/*.py").outcome, "none")
        self.assertEqual(self.find("**/inner/only_here.py").outcome, "none")
        self.assertEqual(self.find("re*/only_here.py").outcome, "matched")
        self.assertEqual(self.find("inner/*.py").outcome, "symlink")

    def test_skipped_directories_need_a_literal_segment(self) -> None:
        for name in sorted(areaglobs.SKIPPED_DIRS):
            self.touch(f"{name}/f.py")
            self.assertEqual(self.find("**/f.py").outcome, "none", name)
            self.assertEqual(self.find("*/f.py").outcome, "none", name)
            self.assertEqual(self.find(f"{name}/f.py").outcome, "matched", name)
            self.assertEqual(self.find(f"{name}/*.py").outcome, "matched", name)
            self.assertEqual(self.find(f"{name}/**/f.py").outcome, "matched", name)
        self.touch("a/node_modules/deep/f.py")
        self.assertEqual(self.find("a/**/f.py").outcome, "none")
        self.assertEqual(self.find("a/node_modules/**/f.py").outcome, "matched")

    def test_no_match_and_cap_are_told_apart(self) -> None:
        self.touch("a/one.txt")
        self.assertEqual(self.find("a/*.py").outcome, "none")
        flat = self.root / "flat"
        flat.mkdir()
        for index in range(30):
            (flat / f"n{index:02d}.txt").write_text("x", encoding="utf-8")
        self.assertEqual(self.find("flat/*.py", 100).outcome, "none")
        capped = self.find("flat/*.py", 10)
        self.assertEqual(capped, areaglobs.Found("capped", 10))
        self.assertEqual(self.find("flat/*.py", 30).outcome, "none")
        self.assertEqual(self.find("flat/*.py", 29).outcome, "capped")
        self.assertEqual(self.find("a/**/*.py", 1).outcome, "none")

    def test_entries_used_are_reported(self) -> None:
        self.touch("a/one.py")
        self.touch("a/two.py")
        self.assertEqual(self.find("a/one.py"), areaglobs.Found("matched", 0))
        self.assertEqual(self.find("a/none.py"), areaglobs.Found("none", 0))
        self.assertEqual(self.find("a/*.py"), areaglobs.Found("matched", 2))
        self.assertEqual(self.find("*/*.txt"), areaglobs.Found("none", 3))
        self.assertEqual(self.find("a/*.py", 1), areaglobs.Found("capped", 1))
        os.symlink(self.outside, self.root / "dirlink")
        self.assertEqual(self.find("dirlink/f.py", 0), areaglobs.Found("symlink", 0))
        self.assertEqual(self.find("dirlink/*.py", 0), areaglobs.Found("symlink", 0))
        self.assertEqual(self.find("gone/*.py", 0), areaglobs.Found("none", 0))
        self.assertEqual(self.find("a/one.py", 0), areaglobs.Found("matched", 0))
        self.assertEqual(self.find("a/none.py", 0), areaglobs.Found("none", 0))
        self.assertEqual(self.find("a/*.py", 0), areaglobs.Found("capped", 0))
        self.assertEqual(self.find("**/one.py", 0), areaglobs.Found("capped", 0))

    def test_many_double_stars_stay_linear(self) -> None:
        deep = self.root
        for level in range(14):
            deep = deep / f"d{level}"
            deep.mkdir()
            (deep / "x.txt").write_text("x", encoding="utf-8")
        text = "/".join(["**"] * 12) + "/nomatch.py"
        started = time.monotonic()
        result = self.find(text)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result.outcome, "none")
        self.assertEqual(self.find("/".join(["**"] * 12) + "/x.txt").outcome, "matched")

    def test_wildcard_heavy_globs_do_not_backtrack(self) -> None:
        (self.root / ("a" * 40)).write_text("x", encoding="utf-8")
        script = (
            "import sys, pathlib\n"
            f"sys.path.insert(0, {str(Path(areaglobs.__file__).resolve().parent)!r})\n"
            "import areaglobs\n"
            "for text in (sys.argv[2], sys.argv[3]):\n"
            "    glob = areaglobs.parse('app:' + text, ['app'])\n"
            "    print(areaglobs.search(pathlib.Path(sys.argv[1]), glob).outcome)\n"
        )
        heavy = "*?" * 12 + "*Z"
        same = "*a" * 20 + "*Z"
        done = subprocess.run([sys.executable, "-c", script, str(self.root), heavy, same], capture_output=True,
                              text=True, timeout=20, check=True)
        self.assertEqual(done.stdout.split(), ["none", "none"])
        self.assertEqual(self.find("*?" * 12 + "*").outcome, "matched")


if __name__ == "__main__":
    unittest.main()
