"""Slice spec front matter: parser and `check` validation (AC3, AC18, RC9)."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hygiene  # noqa: E402
import masflow  # noqa: E402
import specs  # noqa: E402
from tests.test_planlane import make_workspace  # noqa: E402

PLAN = "STORY-1"


def spec_text(root: Path, front: str | None = None, block: list[str] | None = None) -> str:
    front = front if front is not None else "project: alpha\nwrites: [a.py]\nreads: [b.py]"
    block = block if block is not None else ["a.py"]
    lines = "\n".join(f"  - `{root}/{path}`" for path in block)
    return f"---\n{front}\n---\n# Slice\n\n- **Create/modify:**\n{lines}\n- **Tests:** none\n"


class SpecCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        (self.root / "alpha").mkdir()
        (self.root / "beta").mkdir()
        self.projects = {"alpha": self.root / "alpha", "beta": self.root / "beta"}
        self.alpha = self.root / "alpha"

    def text(self, front=None, block=None) -> str:
        return spec_text(self.alpha, front, block)

    def assertMentions(self, found: list[str], *needles: str) -> None:
        joined = "\n".join(found)
        for needle in needles:
            self.assertIn(needle, joined)


class ParseTest(SpecCase):
    def test_parses_project_writes_reads_inline_lists(self):
        self.assertEqual(specs.parse(self.text("project: alpha\nwrites: [a.py, d/e.py]\nreads: []")),
                         {"project": "alpha", "writes": ["a.py", "d/e.py"], "reads": []})
        self.assertEqual(specs.parse("# no front matter"), {"project": None, "writes": None, "reads": None})

    def test_block_list_front_matter_is_refused(self):
        parsed = specs.parse(self.text("project: alpha\nwrites:\n  - a.py\nreads: []"))
        self.assertIsNone(parsed["writes"])
        self.assertMentions(specs.problems(self.text("project: alpha\nwrites:\n  - a.py\nreads: []"), self.projects),
                            "writes")

    def test_load_keeps_slice_ids_with_letters(self):
        slices = self.root / "slices"
        slices.mkdir()
        (slices / "slice-2b.md").write_text(self.text(), encoding="utf-8")
        (slices / "slice-fix-1.md").write_text(self.text("project: alpha\nwrites: [a.py]\nreads: [beta:c.py]"),
                                               encoding="utf-8")
        loaded = specs.load(slices)
        self.assertEqual(sorted(loaded), ["2b", "fix-1"])
        self.assertEqual(loaded["fix-1"], {"project": "alpha", "writes": ["alpha:a.py"], "reads": ["beta:c.py"]})
        (slices / "slice-bad.md").write_text("no front matter", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "slice-bad.md"):
            specs.load(slices)


class ProblemsTest(SpecCase):
    def test_abbreviated_or_unsafe_paths_are_refused(self):
        bad = ["", "/abs.py", "~/x.py", "-x", "./a.py", "a/./b.py", "a/../b.py", "a//b.py", "a/", "a…b",
               "a...b", "a*.py", "a?.py", "a[1].py", "a{b}.py", "a<b>.py", "a\\b.py", "a b.py", "a.py\n", "a,b.py",
               "a\x01.py"]
        for entry in bad:
            with self.subTest(entry=entry):
                self.assertIsNotNone(specs.path_problem(entry))
        for entry in ("a.py", "d/e-f_g.py", "x.tar.gz", "a:b.py"):
            with self.subTest(entry=entry):
                self.assertIsNone(specs.path_problem(entry))
        refused = specs.problems(self.text("project: alpha\nwrites: [a.py, a/]\nreads: []"), self.projects)
        self.assertMentions(refused, "'a/'")
        self.assertEqual(specs.problems(self.text(), self.projects), [])

    def test_writes_must_match_the_create_modify_block(self):
        self.assertMentions(specs.problems(self.text(block=["a.py", "z.py"]), self.projects),
                            "alpha:z.py", "not in writes")
        self.assertMentions(specs.problems(self.text("project: alpha\nwrites: [a.py, y.py]\nreads: []"), self.projects),
                            "alpha:y.py", "not in the Create/modify block")
        no_block = "---\nproject: alpha\nwrites: [a.py]\nreads: []\n---\n# Slice\n"
        self.assertMentions(specs.problems(no_block, self.projects), "no '**Create/modify:**' block")

    def test_block_path_outside_every_root_is_reported(self):
        slash_command = self.text().replace("- **Tests:**", "  - `/masflow next`\n- **Tests:**")
        self.assertMentions(specs.problems(slash_command, self.projects), "'/masflow next'", "outside every")
        close = {"a": self.root / "a", "ab": self.root / "ab"}  # adjacency: /ab/x is not under /a
        text = f"---\nproject: a\nwrites: [x.py]\nreads: []\n---\n- **Create/modify:**\n  - `{self.root}/ab/x.py`\n"
        found = specs.problems(text, close)
        self.assertNotIn("outside every", "\n".join(found))
        self.assertMentions(found, "ab:x.py")
        only_a = specs.problems(text, {"a": self.root / "a"})
        self.assertMentions(only_a, "outside every")

    def test_duplicated_front_matter_key_is_refused(self):
        found = specs.problems(self.text("project: alpha\nwrites: [a.py]\nwrites: [a.py]\nreads: []"), self.projects)
        self.assertMentions(found, "'writes' is duplicated")

    def test_unknown_project_is_refused(self):
        found = specs.problems(self.text("project: gamma\nwrites: [a.py]\nreads: []"), self.projects)
        self.assertMentions(found, "'gamma'")
        found = specs.problems(self.text("project: alpha\nwrites: [a.py]\nreads: [gamma:c.py]"), self.projects)
        self.assertMentions(found, "gamma:c.py", "unknown project")

    def test_cross_project_entry_is_accepted(self):
        text = (f"---\nproject: alpha\nwrites: [a.py, beta:b.py]\nreads: []\n---\n- **Create/modify:**\n"
                f"  - `{self.alpha}/a.py`\n  - `{self.root}/beta/b.py`\n")
        self.assertEqual(specs.problems(text, self.projects), [])
        self.assertEqual(specs.key_of("alpha", "beta:b.py", self.projects), "beta:b.py")
        self.assertEqual(specs.key_of("alpha", "b.py"), "alpha:b.py")

    def test_entry_in_writes_and_reads_is_refused(self):
        found = specs.problems(self.text("project: alpha\nwrites: [a.py]\nreads: [a.py]"), self.projects)
        self.assertMentions(found, "'a.py' is in both writes and reads")
        twin = specs.problems(self.text("project: alpha\nwrites: [a.py]\nreads: [alpha:a.py]"), self.projects)
        self.assertMentions(twin, "'a.py' is in both writes and reads")
        dup = specs.problems(self.text("project: alpha\nwrites: [a.py, alpha:a.py]\nreads: []"), self.projects)
        self.assertMentions(dup, "is duplicated")

    def test_block_path_with_dotdot_or_control_char_is_reported(self):
        for raw in (f"{self.alpha}/../etc/passwd", f"{self.alpha}/a\x01.py", "/root/../etc/passwd"):
            with self.subTest(raw=raw):
                text = self.text().replace("- **Tests:**", f"  - `{raw}`\n- **Tests:**")
                self.assertMentions(specs.problems(text, self.projects), "outside every", repr(raw))


    def add_line(self, line: str) -> str:
        return self.text().replace("- **Tests:**", f"  - {line}\n- **Tests:**")

    def test_slash_after_closing_backtick_is_not_a_path(self):
        for line in ("`a.py`/`scripts`", "`a`/`b`"):
            with self.subTest(line=line):
                found = specs.problems(self.add_line(line), self.projects)
                self.assertEqual(found, [])
                self.assertNotIn("'/'", "\n".join(found))

    def test_slash_after_backtick_at_line_end_or_before_text(self):
        for line in ("`word`/", "`word`/ plain text", "`word`/ plain text and `other`"):
            with self.subTest(line=line):
                text = self.add_line(line)
                self.assertEqual(specs.problems(text, self.projects), [])
                self.assertEqual(hygiene.spec_paths(text), [f"{self.alpha}/a.py"])

    def test_invalid_path_inside_paired_span_still_reported(self):
        for raw in ("/masflow next", "/elsewhere/x.py", f"{self.alpha}/../etc/passwd"):
            with self.subTest(raw=raw):
                text = self.add_line(f"`a`/ and `{raw}`")
                self.assertMentions(specs.problems(text, self.projects), "outside every configured project root", repr(raw))

    def test_stray_backtick_before_block_path_fails_closed(self):
        text = f"---\nproject: alpha\nwrites: [a.py]\nreads: []\n---\n- **Create/modify:**\n  - ` `{self.alpha}/a.py`\n"
        self.assertMentions(specs.problems(text, self.projects), "alpha:a.py", "is not in the Create/modify block")


class CheckTest(SpecCase):
    def setUp(self):
        super().setUp()
        self.ws = make_workspace(str(self.root / "ws"))
        self.ws.config["projects"] = [{"name": "alpha", "path": str(self.alpha)}]
        self.live = self.ws.state_dir / "slices"
        self.live.mkdir()

    def run_check(self) -> tuple[int, str]:
        out = io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out):
            try:
                masflow.cmd_check(self.ws)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue()

    def test_prepared_spec_without_front_matter_fails_check(self):
        prepared = self.ws.state_dir / "prepared" / PLAN / "slices"
        prepared.mkdir(parents=True)
        (prepared / "slice-1.md").write_text("# Slice 1\n", encoding="utf-8")
        code, output = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn(f"prepared/{PLAN}/slices/slice-1.md", output)

    def test_live_spec_without_front_matter_passes_check(self):
        (self.live / "slice-1.md").write_text("# Slice 1\n\nno keys here\n", encoding="utf-8")
        self.assertEqual(specs.check_problems(self.ws.state_dir, self.ws.config, self.ws.root), [])

    def test_live_spec_with_front_matter_is_validated(self):
        (self.live / "slice-1.md").write_text(self.text("project: alpha\nwrites: [a.py]"), encoding="utf-8")
        found = specs.check_problems(self.ws.state_dir, self.ws.config, self.ws.root)
        self.assertMentions(found, "slices/slice-1.md", "reads")
        (self.live / "slice-1.md").write_text(self.text(), encoding="utf-8")
        self.assertEqual(specs.check_problems(self.ws.state_dir, self.ws.config, self.ws.root), [])

    def test_check_accepts_slash_after_closing_backtick(self):
        text = self.text().replace("- **Tests:**", "  - `a.py`/`scripts`\n- **Tests:**")
        (self.live / "slice-1.md").write_text(text, encoding="utf-8")
        self.assertEqual(specs.check_problems(self.ws.state_dir, self.ws.config, self.ws.root), [])

    def test_check_still_fails_on_block_path_outside_roots(self):
        text = self.text().replace("- **Tests:**", "  - `a`/ then `/masflow next`\n- **Tests:**")
        (self.live / "slice-1.md").write_text(text, encoding="utf-8")
        code, output = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("'/masflow next'", output)


if __name__ == "__main__":
    unittest.main()
