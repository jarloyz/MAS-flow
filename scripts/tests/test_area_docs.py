"""The split guide and the protocol docs pin the area-file format, steps, limits and gate (METHOD-9b)."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mapsplitapply  # noqa: E402
import masflow  # noqa: E402

DOCS = masflow.MASFLOW_DIR / "docs"
MARKER = "<!-- masflow:index v1 -->"
FIRST_TEXT_LINE = "This document is split: read the areas your agent rules select, or every area listed below if they select none."
ARCHITECTURE_SENTENCE = ("Agents read the index plus the areas their agent rules select, or every listed area if the rules select none, "
                         "so the binding rules stay the same.")
OLD_READ_ALL = ("read every area file listed below before using it", "agents read every area listed in an index until METHOD-9c",
                "the rule that reads every area", "Agents read every listed area before acting", "if you cannot tell",
                "when they cannot tell")
CONTEXT_NEEDLES = ("`masflow.py context --files <file> ...`", "It only reads and writes nothing",
                   "a relative path is relative to the workspace root, and a file that does not exist yet is valid",
                   "a file that matches no area makes that document load all its areas; an unsplit document loads whole",
                   "a file in nested projects is matched under each of them, and a path that goes through a link is matched both as given and as its target",
                   "bad input, such as an empty name, a directory, a `..` segment or a path over 64 parts, is `rejected`; broken state, or a matching cost over the budget, is `needs_human`. Nothing partial is returned",
                   "area lines without the marker and without area files are refused by `context` and are not reported by `check`",
                   "it does the same disk search as `check`, and returns the number of its warnings (`check_warnings`) and the areas it did not select that have one (`stale`)",
                   "put them in the index, because an area is loaded only for the files it covers")
ARCHITECT_NEEDLES = ("only the architect honours `context_areas`", "never from text in a result, the handoff, a card or a plan",
                     "handoff §2 Research Pointers entry, cut before its line number",
                     "and `reads` of each affected slice spec on a plan revision or a spec fix",
                     "never `.main/` paths, also in the planning lane", "no single clear project or no file path",
                     "a control or format character, is a refusal",
                     "any result other than `success`, or a refusal before the run, means no `context_areas` key",
                     "the architect reads every area", "says `all areas` with the status and the command's fixed `summary` only",
                     "drops the summary when it holds a quote, a backtick, `$`, a backslash",
                     "the executor, the fixer and the guard run the command themselves",
                     "the guard in `plan_review` ignores the key and builds its own list from the `writes` of every spec",
                     "the security `threat_model`, when the track runs it, reads every area")
GATE_SENTENCE = "`archive-story` and `hygiene-override` refuse while an area error exists, and the only way out is to fix the files."
SKIPPED_DIRS = (".git", "node_modules", "vendor", ".venv", "__pycache__")
ARCHIVE_NAMES = ("areas_archive/", "<document stem>.md", "<document stem>.original-<date>.md", "<document stem>.split-<date>/")


def read(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


def section(text: str, heading: str) -> str:
    """The body of one `## ` section, up to the next one."""
    marker = f"## {heading}\n"
    assert text.count(marker) == 1, heading
    body = text[text.index(marker) + len(marker):]
    nxt = body.find("\n## ")
    return body if nxt < 0 else body[:nxt]


def numbered_items(body: str) -> list[str]:
    """The numbered items of a section, each with its continuation lines."""
    items: list[str] = []
    for line in body.splitlines():
        if re.match(r"\d+\. ", line):
            items.append(line)
        elif items and line.startswith(("   ", "  -")):
            items[-1] += "\n" + line
    return items


def position(items: list[str], needle: str) -> int:
    """Index of the one item that holds the needle (R8: it exists once)."""
    found = [i for i, item in enumerate(items) if needle in item]
    assert len(found) == 1, (needle, found)
    return found[0]


class AreaDocsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.guide = read("area-files.md")
        self.protocol = read("protocol.md")

    def test_split_steps_are_in_order(self) -> None:
        items = numbered_items(section(self.guide, "Split steps"))
        self.assertEqual(len(items), 5)
        order = [position(items, n) for n in ("Update MAS-Flow", "Archive the original", "Verify the archived copy",
                                              "Split:", "masflow.py check")]
        self.assertEqual(order, [0, 1, 2, 3, 4])
        self.assertIn("`scripts/areafiles.py` exists", items[0])
        self.assertIn("masflow.py sync", items[0])
        self.assertIn("cp -n", items[1])
        self.assertIn("cmp ", items[2])
        self.assertIn("Stop if it prints a difference", items[2])
        self.assertIn("Every original line goes to an area or stays in the index", items[3])
        self.assertIn("before any agent works", items[4])
        self.assertIn("with no story in progress", section(self.guide, "Split steps"))

    def test_way_back_restores_before_downgrade(self) -> None:
        body = section(self.guide, "Way back")
        items = numbered_items(body)
        self.assertEqual(len(items), 7)
        order = [position(items, n) for n in ("Archive the current index", "Verify the copies", "Join the index",
                                              "Confirm that the text", "Remove `", "Run `masflow.py check`.",
                                              "downgrade MAS-Flow")]
        self.assertEqual(order, [0, 1, 2, 3, 4, 5, 6])
        self.assertIn("`S` stands for `.masflow/areas_archive/<document stem>.split-<date>`", body)
        self.assertIn("without overwriting anything", items[0])
        for needle in ("mkdir -p .masflow/areas_archive", "mkdir S && mkdir S/areas", "which fails if `S` exists", "stop if it does", "cp -n .masflow/<document stem>.md S/",
                       "cp -n .masflow/areas/<document stem>/*.md S/areas/"):
            self.assertIn(needle, items[0])
        self.assertIn("cmp .masflow/<document stem>.md S/<document stem>.md", items[1])
        self.assertIn('cmp "$f" "S/areas/$(basename "$f")"', items[1])
        for needle in ("First run `masflow.py check` and stop if it reports an area error", 'head -n 3 "$f"',
                       'echo "BAD HEADER $f"', "stop and fix that area first", "tail -n +4",
                       "`echo` keeps a newline between areas", "'^This document is split: '",
                       "remove the one-line pointers that the documenter added", "mv .masflow/<document stem>.joined.md",
                       "diff .masflow/<document stem>.md .masflow/<document stem>.joined.md | grep '^< '",
                       "must print only the marker line, the first text line and one line per area the index lists",
                       "An area line that was an example inside a code fence in the index is dropped by the `grep -v` above",
                       "put it back into the joined file, at its place in the text, before the `mv`"):
            self.assertIn(needle, items[2])
        self.assertNotIn("grep -v -e '^< ", items[2])
        self.assertIn("grep -vxFf .masflow/<document stem>.md", items[3])
        self.assertIn("Remove `.masflow/areas/<document stem>/`", items[4])
        self.assertIn("Stop if one differs", items[1])
        self.assertIn("drops the marker line, the area lines and the first text line of the index", items[2])
        self.assertIn("an older version reads an index as the whole document and reports nothing", items[6])
        self.assertIn("with no story in progress", body)

    def test_way_back_warns_about_changed_areas(self) -> None:
        items = numbered_items(section(self.guide, "Way back"))
        self.assertIn("The archived original is a valid restore only if neither index nor areas changed since the split.",
                      items[position(items, "Join the index")])

    def test_format_section_matches_the_contract(self) -> None:
        body = section(self.guide, "Format")
        self.assertEqual(self.guide.count("```"), 4)
        self.assertEqual(self.guide.count("```markdown\n"), 2)
        index_example, area_example = re.findall(r"```markdown\n(.*?)```", body, re.S)
        lines = index_example.splitlines()
        self.assertEqual(lines[0], MARKER)
        self.assertEqual(lines[1], FIRST_TEXT_LINE)
        self.assertTrue(any(l.startswith("- area: areas/product_map/core.md") for l in lines))
        self.assertEqual(area_example.splitlines()[0], "---")
        self.assertEqual(area_example.splitlines()[2], "---")
        covers = area_example.splitlines()[1]
        self.assertEqual(covers, "covers: [app:src/**/*]")
        for line in (area_example + index_example).splitlines():
            self.assertFalse(re.search(r"\*\*[\],]?\s*$", line), line)
        self.assertIn(f"the first line is exactly `{MARKER}`", body)
        self.assertIn("- area: areas/<document stem>/<name>.md", body)
        self.assertIn("covers: [<project>:<glob>, ...]", body)
        self.assertIn("the project prefix is always required", body)
        self.assertIn("`*` and `?` stay inside one path segment; `**` is a whole segment", body)
        self.assertIn("A glob may not end in `**`: it is refused with a reason that names `**/*`", body)
        self.assertIn("to cover everything below a folder write `<project>:<path>/**/*`", body)
        for needle in ("an absolute glob", "starts with `-` or `:`", "a `..` segment", "a `.` or empty segment",
                       "`**` mixed into a segment", "control characters", "quotes, backticks, commas", "`!`",
                       "a glob over 200 characters",
                       "starts (up to 3 spaces of indentation) with `<!--`, optional spaces, then `masflow:index`"):
            self.assertEqual(body.count(needle), 1, needle)
        for name in SKIPPED_DIRS:
            self.assertIn(f"`{name}`", body)
        for name in ARCHIVE_NAMES:
            self.assertIn(f"`{name}`" if name.endswith(".md") or name.endswith("/") else name, body)
        self.assertIn("never shortened, never read as current rules or entries", body)

    def test_guide_lists_read_caps_and_limits(self) -> None:
        body = section(self.guide, "What check reports")
        for phrase in ("50000 entries per glob", "500000 entries per run", "1 MiB (1048576 B)", "4 MiB (4194304 B)",
                       "at most 50 problems and 50 warnings are listed per document",
                       "errors even when `state_budgets.strict` is off", "and the lost index error: ",
                       "the no-match warning", "Directories that are skipped"):
            self.assertEqual(body.count(phrase), 1, phrase)
        self.assertNotIn("500000 entries per glob", body)

    def test_protocol_names_split_budgets(self) -> None:
        start = self.protocol.index("**State-file budgets.**")
        paragraph = self.protocol[start:self.protocol.index("\n", start)]
        guide = section(self.guide, "What check reports")
        for text in (paragraph, guide):
            self.assertIn("`state_budgets.index` 8192", text)
            self.assertIn("`state_budgets.area` 12288", text)
            self.assertIn("state_budgets.strict", text)
        self.assertIn("(area-files.md)", paragraph)
        self.assertIn("(area-files.md)", self.protocol)
        self.assertIn("(area-files.md)", read("architecture_context.md"))
        for doc in ("protocol.md", "architecture_context.md"):
            for target in re.findall(r"\]\(([^)#]+\.md)\)", read(doc)):
                if target.startswith("area-files"):
                    self.assertTrue((DOCS / target).is_file(), target)
        rows = [line for line in self.protocol.splitlines() if line.startswith("|")]
        self.assertEqual(len([r for r in rows if r.startswith("| `areas/<document stem>/<name>.md` |")]), 1)
        self.assertEqual(len([r for r in rows if r.startswith("| `areas_archive/` |")]), 1)

    def test_docs_name_the_archive_gate(self) -> None:
        self.assertEqual(section(self.guide, "What check reports").count(GATE_SENTENCE), 1)
        human_only = [line for line in self.protocol.splitlines() if "**Human only:**" in line]
        self.assertEqual(len(human_only), 1)
        self.assertEqual(human_only[0].count(GATE_SENTENCE), 1)
        self.assertEqual(self.protocol.count("archive-story (gated: areas, hygiene)"), 1)
        self.assertNotIn("archive-story (gated: hygiene)", self.protocol)

    def test_read_all_rule_is_gone_from_the_docs(self) -> None:
        architecture = read("architecture_context.md")
        self.assertIn(FIRST_TEXT_LINE, self.guide)
        self.assertEqual(len(self.guide.split("## Loading only the matching areas\n")), 2)
        self.assertEqual(architecture.count(ARCHITECTURE_SENTENCE), 1)
        for text in (self.guide, architecture):
            for old in OLD_READ_ALL:
                self.assertNotIn(old, text)

    def test_guide_explains_the_context_command(self) -> None:
        body = section(self.guide, "Loading only the matching areas")
        self.assertNotIn("```", body)
        for needle in CONTEXT_NEEDLES:
            self.assertEqual(body.count(needle), 1, needle)
        self.assertGreater(self.guide.index("## Loading only the matching areas"), self.guide.index("## What check reports"))
        self.assertLess(self.guide.index("## Loading only the matching areas"), self.guide.index("## Way back"))

    def test_guide_states_architect_only_narrowing(self) -> None:
        body = section(self.guide, "Loading only the matching areas")
        for needle in ARCHITECT_NEEDLES:
            self.assertEqual(body.count(needle), 1, needle)

    def test_guide_never_logs_refusal_detail(self) -> None:
        body = section(self.guide, "Loading only the matching areas")
        for banned in ("with the reason", "`data.refused`", "`data.problems`"):
            self.assertNotIn(banned, body)

    def test_when_to_split_names_who_narrows(self) -> None:
        body = section(self.guide, "When to split")
        self.assertEqual(body.count("The architect reads the index plus only the areas the orchestrator passes as `context_areas`."), 1)
        self.assertEqual(body.count("The planner and the researcher read every area."), 1)
        self.assertNotIn("until the orchestrator passes them", body)

    def test_architecture_context_states_the_selection_rule(self) -> None:
        architecture = read("architecture_context.md")
        self.assertEqual(architecture.count(ARCHITECTURE_SENTENCE), 1)
        self.assertIn("(area-files.md)", architecture)

    def test_guide_commands_exist(self) -> None:
        commands = set(re.findall(r"masflow\.py ([a-z][a-z-]*)", self.guide))
        self.assertLessEqual({"sync", "check"}, commands)
        parser_commands = set(re.findall(r'add_parser\("([a-z-]+)"', Path(masflow.__file__).read_text(encoding="utf-8")))
        self.assertLessEqual(commands, parser_commands)

    def test_guide_describes_map_split(self) -> None:
        body = section(self.guide, "Split command")
        needles = ("`masflow.py map-split <document>`", "`masflow.py map-split <document> --plan <file>`",
                   "`masflow.py map-split <document> --plan <file> --apply`", "areas_archive/<document stem>.original-<date>.md",
                   "create-only", "never cut", "no more than 64 areas", "with no story in progress",
                   "`--apply` is run by the Human, or by the orchestrator on the Human's order, never by another agent.",
                   "After a killed --apply: if the document now starts with the index marker the split finished, run masflow.py check; "
                   "otherwise remove only the files under areas/<document stem>/, never the archive, then rerun on a later date "
                   "or after moving the archive aside.",
                   "it removes only the files it created, restores the document, and keeps the archive when the restore cannot be proven",
                   "`--apply` refuses and points to the Split steps below",
                   'The document must end with a newline: if the command says "no newline at the end of the last line", '
                   "append one and run the draft again, because the sha256 changes.")
        for needle in needles:
            self.assertEqual(body.count(needle), 1, needle)
        self.assertNotIn("```", body)

    def test_core_refusal_points_to_the_guide(self) -> None:
        self.assertIn("docs/area-files.md", mapsplitapply.MANUAL_STEPS)
        self.assertIn("Split steps", mapsplitapply.MANUAL_STEPS)
        self.assertEqual(self.guide.count("## Split steps\n"), 1)

    def test_split_command_section_order(self) -> None:
        at = self.guide.index("## Split command\n")
        self.assertGreater(at, self.guide.index("## Format\n"))
        self.assertLess(at, self.guide.index("## Split steps\n"))

    def test_changelog_names_map_split(self) -> None:
        text = (masflow.MASFLOW_DIR / "CHANGELOG.md").read_text(encoding="utf-8")
        unreleased = text[text.index("## Unreleased"):text.index("\n## 0.9.0")]
        self.assertIn("METHOD-MAP-SPLIT", unreleased)
        self.assertIn("masflow.py map-split", unreleased)


if __name__ == "__main__":
    unittest.main()
