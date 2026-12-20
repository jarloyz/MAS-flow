"""The read-only map split model: outline, draft, plan parsing and validation, layout, proof and dry run (METHOD-MAP-SPLIT)."""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import areafiles  # noqa: E402
import mapsplit  # noqa: E402

BUDGETS = {"index": 8192, "area": 12288, "strict": False}
PROJECTS = {"p"}
DOC = "# Title\n\nintro\n\n## A\nbody a\n\n## B\nbody b\n\n## C\nbody c\n"
COVERS = "covers: [p:src/**/*]"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan_text(text: str, areas: str, document: str = "product_map.md", level: int | None = None) -> str:
    out = mapsplit.outline(text.encode("utf-8"), document, level)
    return f"{mapsplit.PLAN_HEADER}\ndocument: {document}\nsha256: {out.sha256}\nlevel: {out.level}\n{areas}"


def three_areas() -> str:
    return f"area: one -- first\n{COVERS}\nsections: 1\narea: two\n{COVERS}\nsections: 2-3\n"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, name: str, text: str | bytes) -> Path:
        path = self.dir / name
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return path

    def parse_problems(self, text: str) -> list[str]:
        with self.assertRaises(mapsplit.MapSplitError) as caught:
            mapsplit.parse_plan(text.encode("utf-8"), PROJECTS)
        return caught.exception.problems


class OutlineAndDraftTest(Base):
    def test_draft_lists_every_section_with_bytes_and_sha(self) -> None:
        out = mapsplit.outline(DOC.encode(), "product_map.md")
        text = mapsplit.draft(out, BUDGETS)
        self.assertEqual(out.level, 2)
        self.assertEqual(text.split("\n")[0], mapsplit.PLAN_HEADER)
        self.assertIn(f"sha256: {sha(DOC)}", text)
        self.assertIn("document: product_map.md", text)
        self.assertIn("level: 2", text)
        for section in out.sections:
            self.assertIn(f"# s{section.ordinal} L{section.start} {section.bytes} B {section.heading}", text)
        self.assertEqual([s.bytes for s in out.sections], [len(b.encode()) for b in ("## A\nbody a\n\n", "## B\nbody b\n\n", "## C\nbody c\n")])
        self.assertIn("# index L1-L4 ", text)

    def test_default_level_is_shallowest_with_two_headings(self) -> None:
        text = "# T\n## Only\n### a\nx\n### b\ny\n#### d\nz\n#### e\nw\n"
        self.assertEqual(mapsplit.outline(text.encode(), "history.md").level, 3)
        self.assertEqual(mapsplit.outline(text.encode(), "history.md", 4).level, 4)
        with self.assertRaises(mapsplit.MapSplitError):
            mapsplit.outline(b"# T\n## Only\ntext\n", "history.md")
        with self.assertRaises(mapsplit.MapSplitError):
            mapsplit.outline(text.encode(), "history.md", 5)

    def test_headings_inside_fences_are_not_sections(self) -> None:
        text = "## A\n```\n## fake\n```\ntext\n## B\n~~~\n## fake\n~~~\n"
        out = mapsplit.outline(text.encode(), "history.md")
        self.assertEqual([s.heading for s in out.sections], ["A", "B"])
        self.assertEqual((out.sections[0].start, out.sections[0].end), (1, 5))
        text = "## A\n####### seven\n##B\n  ## indented\n## B\n"
        self.assertEqual([s.heading for s in mapsplit.outline(text.encode(), "history.md").sections], ["A", "B"])

    def test_default_areas_follow_groups_and_pack_by_budget(self) -> None:
        text = "# T\n## G1\n### a\n" + "x" * 50 + "\n### b\n" + "y" * 50 + "\n### c\nz\n## G2\n### d\nw\n"
        out = mapsplit.outline(text.encode(), "history.md", 3)
        names = [(n, o) for n, o in mapsplit._default_areas(out, 70)]
        self.assertEqual(names, [("g1-01", [1]), ("g1-02", [2, 3]), ("g2", [4])])
        self.assertEqual(mapsplit._default_areas(out, 10000), [("g1", [1, 2, 3]), ("g2", [4])])
        big = mapsplit._default_areas(out, 5)
        self.assertEqual([o for _, o in big], [[1], [2], [3], [4]])
        flat = mapsplit.outline(DOC.encode(), "history.md")
        self.assertEqual(mapsplit._default_areas(flat, 12288), [("title", [1, 2, 3])])
        headless = mapsplit.outline(b"## A\nx\n## B\ny\n", "history.md")
        self.assertEqual(mapsplit._default_areas(headless, 12288), [("part", [1, 2])])
        self.assertEqual(mapsplit._slug("\ufdfa \u00c9t\u00e9 ## 1"), "ete-1")

    def test_draft_is_ascii_for_accented_and_bidi_headings(self) -> None:
        text = "## Caf\u00e9 \u202eevil\n\nx\n## \ufdfa \u2028 b\\n\ny\n"
        out = mapsplit.outline(text.encode(), "history.md")
        draft = mapsplit.draft(out, BUDGETS)
        self.assertTrue(draft.isascii())
        self.assertIn("\\u202e", draft)
        self.assertNotIn("\u202e", draft)
        self.assertEqual(len(mapsplit._shown("a" * 500)), 120)

    def test_empty_draft_covers_refused(self) -> None:
        draft = mapsplit.draft(mapsplit.outline(DOC.encode(), "product_map.md"), BUDGETS)
        areas = draft.count("\narea: ")
        problems = self.parse_problems(draft)
        self.assertEqual(len(problems), areas)
        lines = draft.split("\n")
        for problem in problems:
            number = int(problem.split(":")[0].split(" ")[1])
            self.assertEqual(lines[number - 1], "covers: []")
            self.assertIn("covers: covers list is empty", problem)

    def test_filled_draft_parses_as_plan(self) -> None:
        draft = mapsplit.draft(mapsplit.outline(DOC.encode(), "product_map.md"), BUDGETS)
        plan = mapsplit.parse_plan(draft.replace("covers: []", COVERS).encode(), PROJECTS)
        self.assertEqual((plan.document, plan.sha256, plan.level), ("product_map.md", sha(DOC), 2))
        self.assertEqual([a.name for a in plan.areas], ["title"])
        self.assertEqual(plan.areas[0].ranges, ((1, 3),))
        self.assertEqual(plan.areas[0].covers, ("p:src/**/*",))

    def test_many_default_areas_get_a_comment(self) -> None:
        text = "".join(f"## s{i}\n" + "x" * 40 + "\n" for i in range(70))
        out = mapsplit.outline(text.encode(), "history.md")
        self.assertIn("# NOTE: 70 default areas", mapsplit.draft(out, {**BUDGETS, "area": 40}))


class PlanTest(Base):
    def test_plan_problems_one_reason_each(self) -> None:
        good = plan_text(DOC, three_areas())
        self.assertEqual(mapsplit.parse_plan(good.encode(), PROJECTS).areas[0].text, "first")
        cases = {
            "area: Bad\n": "area: not a valid area name",
            "area: ok -- bad `tick`\n": "area: text has a backtick",
            "area: ok -- " + "x" * 201 + "\n": "area: text is longer than 200",
            "area: ok -- a\u202eb\n": "area: text has a backtick, a control or format character",
            "area: ok -- a\u2028b\n": "area: text has a backtick, a control or format character",
            "area: ok --  \n": "",
            "area: ok\ncovers: [q:src/*]\n": "covers: <entry>: unknown project prefix",
            "area: ok\ncovers: [p:/abs]\n": "covers: <entry>: absolute glob",
            "area: ok\ncovers: []\n": "covers: covers list is empty",
            "area: ok\ncovers: [p:a/**]\n": "covers: <entry>:",
            "area: ok\ncovers: [p:a, p:a]\n": "covers: covers entry repeated",
            "area: ok\ncovers: [p:a]\nsections: 0\n": "sections: item 1 is not N or N-M",
            "area: ok\ncovers: [p:a]\nsections: 3-1\n": "sections: item 1",
            "area: ok\ncovers: [p:a]\nsections: 99999999\n": "sections: item 1",
            "area: ok\ncovers: [p:a]\nsections: \n": "sections: empty",
            "area: ok\nsections: 1\n": "covers: missing",
            "area: ok\ncovers: [p:a]\n": "sections: missing",
            "area: ok\ncovers: [p:a]\nsections: \u00b2-\u00b3\n": "sections: item 1",
            "area: ok\ncovers: [p:a]\nsections: \u0661\n": "sections: item 1",
            "weird: 1\n": "unknown key 'weird'",
            "no colon here\n": "not a 'key: value' line",
            "area: a\narea: a\n": "area: name repeated",
            "sha256: " + "0" * 64 + "\n": "sha256: repeated",
        }
        for body, expected in cases.items():
            problems = self.parse_problems(good + body)
            self.assertTrue(any(expected in p for p in problems), (body, problems))
            self.assertTrue(all(p.startswith("line ") or p.startswith("line") for p in problems), problems)
        self.assertIn("line 5: covers: outside an area block", self.parse_problems(plan_text(DOC, "") .replace("\n", "\n", 1) + f"{COVERS}\n"))
        many = "".join(f"area: a{i}\n{COVERS}\nsections: 1\n" for i in range(65))
        problems = self.parse_problems(plan_text(DOC, many))
        self.assertEqual([p for p in problems if "more than 64 areas" in p], ["line 197: area: more than 64 areas"])
        self.assertIn("sha256: not 64 lowercase hex digits", " ".join(self.parse_problems(good.replace(sha(DOC), "xyz"))))
        self.assertIn("level: not one of", " ".join(self.parse_problems(good.replace("level: 2", "level: 7"))))
        for odd in ("\u00b2", "\u0662"):
            odd_problems = self.parse_problems(good.replace("level: 2", f"level: {odd}"))
            self.assertEqual([p for p in odd_problems if "level:" in p], [p for p in odd_problems if "level: not one of" in p])
            self.assertTrue(any("level: not one of" in p for p in odd_problems), odd_problems)
        self.assertIn("document: not one of", " ".join(self.parse_problems(good.replace("product_map.md", "other.md"))))
        self.assertIn("area: no area block", " ".join(self.parse_problems(plan_text(DOC, ""))))
        self.assertTrue(any("must come before" in p for p in self.parse_problems(good.replace("level: 2\n", "") + "level: 2\n")))
        self.assertTrue(any("level: repeated" in p for p in self.parse_problems(good + "level: 2\n")))

    def test_area_name_refusals(self) -> None:
        before = sorted(os.listdir(self.dir))
        for name in ("../x", "a/b", "A", "x\\n", "x.md", "a" * 65, "\u0663", ""):
            problems = self.parse_problems(plan_text(DOC, f"area: {name}\n{COVERS}\nsections: 1-3\n"))
            self.assertTrue(any("area: not a valid area name" in p for p in problems), name)
        self.assertFalse(areafiles.valid_area_name("x\n"))
        self.assertEqual(sorted(os.listdir(self.dir)), before)

    def test_plan_problems_never_echo_values(self) -> None:
        problems = self.parse_problems("SECRET=abc123\narea: abc123\n")
        self.assertEqual(problems, ["line 1: header: the first line is not the plan header"])
        good = plan_text(DOC, three_areas())
        body = ("secretkey: abc123\narea: abc123X\ncovers: [p:abc123/**, q:abc123, p:abc123/..]\nsections: abc123\n"
                "area: Abc123 -- `abc123`\ndocument: abc123\nsha256: abc123\nlevel: abc123\n")
        problems = self.parse_problems(good + body)
        self.assertTrue(problems)
        self.assertNotIn("abc123", "\n".join(problems))
        self.assertIn("unknown key 'secretkey'", "\n".join(problems))
        self.assertEqual(self.parse_problems(good + f"{'k' * 100}: v\n")[0], "line 11: unknown key '" + "k" * 40 + "'")
        self.assertIn("unknown key 'a\\x01\\u202e'", "\n".join(self.parse_problems(good + "a\x01\u202e: v\n")))

    def test_unassigned_and_double_sections_named(self) -> None:
        out = mapsplit.outline(DOC.encode(), "product_map.md")
        text = plan_text(DOC, f"area: one\n{COVERS}\nsections: 1\narea: two\n{COVERS}\nsections: 1, 3\n")
        with self.assertRaises(mapsplit.MapSplitError) as caught:
            mapsplit.build(out, mapsplit.parse_plan(text.encode(), PROJECTS), BUDGETS)
        problems = caught.exception.problems
        self.assertIn("section s2 L8 is in no area", problems)
        self.assertIn("section s1 L5 is in areas one and two", problems)
        text = plan_text(DOC, f"area: one\n{COVERS}\nsections: 1-9\n")
        with self.assertRaises(mapsplit.MapSplitError) as caught:
            mapsplit.build(out, mapsplit.parse_plan(text.encode(), PROJECTS), BUDGETS)
        self.assertIn("line 7: sections: ordinal beyond the last section (3)", caught.exception.problems)
        other = plan_text(DOC + "## D\nx\n", three_areas())
        with self.assertRaises(mapsplit.MapSplitError) as caught:
            mapsplit.build(out, mapsplit.parse_plan(other.encode(), PROJECTS), BUDGETS)
        self.assertTrue(any(p.endswith("sha256: does not match the document being split") for p in caught.exception.problems))
        wide = "## s\n" * 200
        many = plan_text(wide, f"area: one\n{COVERS}\nsections: 1\n", level=2)
        with self.assertRaises(mapsplit.MapSplitError) as caught:
            mapsplit.build(mapsplit.outline(wide.encode(), "product_map.md"), mapsplit.parse_plan(many.encode(), PROJECTS), BUDGETS)
        self.assertIn("149 more sections in no area not listed", caught.exception.problems)
        self.assertEqual(len(caught.exception.problems), 51)


class LayoutTest(Base):
    def prepared(self, text: str = DOC, areas: str | None = None, config: dict | None = None, level: int | None = None) -> mapsplit.Prepared:
        self.write("product_map.md", text)
        plan = self.write("plan.txt", plan_text(text, areas or three_areas(), level=level))
        return mapsplit.prepare(self.dir, "product_map.md", plan, PROJECTS, config or {})

    def test_dry_run_reports_index_and_area_budgets(self) -> None:
        self.write("product_map.md", DOC)
        plan = self.write("plan.txt", plan_text(DOC, three_areas()))
        result = mapsplit.dry_run(self.dir, "product_map.md", plan, PROJECTS, {})
        self.assertEqual(result["status"], "success", result)
        data = result["data"]
        self.assertEqual(data["index"]["budget"], 8192)
        self.assertEqual(data["index"]["bytes"], len(mapsplit.prepare(self.dir, "product_map.md", plan, PROJECTS, {}).layout.index_text.encode()))
        self.assertEqual([(a["name"], a["sections"], a["budget"]) for a in data["areas"]], [("one", 1, 12288), ("two", 2, 12288)])
        self.assertEqual(data["sha256"], sha(DOC))
        small = mapsplit.dry_run(self.dir, "product_map.md", plan, PROJECTS, {"state_budgets": {"index": 50, "area": 40}})
        self.assertEqual(small["status"], "warnings")
        self.assertEqual(small["data"]["index"]["budget"], 50)
        self.assertTrue(any(line.startswith("index: ") for line in small["data"]["over_budget"]))
        self.assertTrue(any(line.startswith("area two: ") for line in small["data"]["over_budget"]))
        bad = mapsplit.dry_run(self.dir, "product_map.md", plan, PROJECTS, {"state_budgets": {"index": 0}})
        self.assertEqual(bad["status"], "rejected")
        self.assertIn("config.state_budgets.index must be a positive integer", bad["data"]["problems"])
        broken = self.write("broken.txt", "nope\n")
        refused = mapsplit.dry_run(self.dir, "product_map.md", broken, PROJECTS, {})
        self.assertEqual((refused["status"], refused["data"]["problems"]), ("rejected", ["line 1: header: the first line is not the plan header"]))

    def test_layout_follows_the_index_and_area_format(self) -> None:
        prepared = self.prepared()
        layout = prepared.layout
        self.assertEqual(layout.index_text.split("\n")[:3], [areafiles.MARKER, areafiles.FIRST_TEXT_LINE, ""])
        self.assertIn("# Title\n\nintro\n\n", layout.index_text)
        self.assertTrue(layout.index_text.endswith("- area: areas/product_map/one.md \u2014 first\n- area: areas/product_map/two.md\n"))
        self.assertEqual(layout.areas[0].text, f"---\n{COVERS}\n---\n## A\nbody a\n\n")
        self.assertEqual(layout.areas[1].text, f"---\n{COVERS}\n---\n## B\nbody b\n\n## C\nbody c\n")
        self.assertEqual(prepared.status, "success")
        self.assertEqual(prepared.identity, (os.lstat(self.dir / "product_map.md").st_dev, os.lstat(self.dir / "product_map.md").st_ino))
        state = self.dir / "out"
        (state / "areas" / "product_map").mkdir(parents=True)
        (state / "product_map.md").write_text(layout.index_text, encoding="utf-8")
        for area in layout.areas:
            (state / "areas" / "product_map" / f"{area.name}.md").write_text(area.text, encoding="utf-8")
        (state / "src").mkdir()
        (state / "src" / "f.txt").write_text("x", encoding="utf-8")
        result = areafiles.inspect(state, {"p": state})
        self.assertEqual(result["problems"], [])

    def test_prove_fails_on_dropped_or_duplicated_piece(self) -> None:
        prepared = self.prepared()
        out, layout = prepared.outline, prepared.layout
        self.assertTrue(mapsplit.prove(out, layout))
        second = layout.areas[1]
        dropped = second._replace(pieces=second.pieces[:1], text=mapsplit._area_text(second.covers, second.pieces[:1]))
        self.assertFalse(mapsplit.prove(out, layout._replace(areas=(layout.areas[0], dropped))))
        doubled_pieces = second.pieces + second.pieces[:1]
        doubled = second._replace(pieces=doubled_pieces, text=mapsplit._area_text(second.covers, doubled_pieces))
        self.assertFalse(mapsplit.prove(out, layout._replace(areas=(layout.areas[0], doubled))))
        self.assertFalse(mapsplit.prove(out, layout._replace(areas=(layout.areas[0], second._replace(pieces=second.pieces[:1])))))
        self.assertFalse(mapsplit.prove(out, layout._replace(index_pieces=())))
        self.assertFalse(mapsplit.prove(out, layout._replace(index_text=layout.index_text + "x")))
        changed = mapsplit.outline((DOC + "\n").encode(), "product_map.md")
        self.assertFalse(mapsplit.prove(changed, layout))

    def test_section_over_area_budget_reported_not_cut(self) -> None:
        text = "## A\n" + "x" * 300 + "\n## B\nsmall\n"
        prepared = self.prepared(text, f"area: big\n{COVERS}\nsections: 1\narea: small\n{COVERS}\nsections: 2\n",
                                 {"state_budgets": {"area": 100}})
        self.assertEqual(prepared.status, "warnings")
        report = prepared.layout.report
        self.assertEqual(report["oversize_sections"], [{"ordinal": 1, "bytes": 306}])
        self.assertIn("x" * 300, prepared.layout.areas[0].text)
        self.assertTrue(any(line.startswith("area big: ") for line in report["over_budget"]))
        self.assertFalse(any(line.startswith("area small") for line in report["over_budget"]))

    def test_strict_budgets_reject(self) -> None:
        text = "## A\n" + "x" * 300 + "\n## B\nsmall\n"
        prepared = self.prepared(text, f"area: all\n{COVERS}\nsections: 1-2\n", {"state_budgets": {"area": 100, "strict": True}})
        self.assertEqual(prepared.status, "rejected")
        result = mapsplit.dry_run(self.dir, "product_map.md", self.dir / "plan.txt", PROJECTS, {"state_budgets": {"area": 100, "strict": True}})
        self.assertEqual(result["status"], "rejected")
        self.assertTrue(result["data"]["problems"][0].startswith("area all: "))

    def test_plan_level_selects_the_outline_level(self) -> None:
        text = "# T\n## G\n### a\nx\n### b\ny\n## H\n### c\nz\n"
        prepared = self.prepared(text, f"area: all\n{COVERS}\nsections: 1-3\n", level=3)
        self.assertEqual((prepared.outline.level, len(prepared.layout.areas)), (3, 1))
        self.assertIn("## G\n", prepared.layout.index_text)
        self.assertTrue(prepared.layout.areas[0].text.startswith(f"---\n{COVERS}\n---\n### a\n"))

    def test_document_refusals(self) -> None:
        def refused(reason: str, name: str = "product_map.md") -> None:
            with self.assertRaises(mapsplit.MapSplitError) as caught:
                mapsplit.read_document(self.dir, name)
            self.assertTrue(any(reason in p for p in caught.exception.problems), caught.exception.problems)

        refused("not one of the split documents", "../x.md")
        refused("No such file")
        for label, content, reason in (
            ("empty", b"", "empty"),
            ("no newline", b"## A\nx", "no newline at the end of the last line; append one and run the draft again"),
            ("utf8", b"## A\n\xff\n", "not valid UTF-8"),
            ("fence", b"## A\n```\nx\n", "never closed"),
            ("index", f"{areafiles.MARKER}\n{areafiles.FIRST_TEXT_LINE}\n- area: areas/product_map/a.md\n".encode(), "it is an index"),
            ("area line", b"## A\n- area: areas/product_map/a.md\n", "area lines"),
            ("cap", b"x" * (mapsplit.statebudget.READ_CAP + 1) + b"\n", "over the read cap"),
        ):
            self.write("product_map.md", content)
            refused(reason)
        os.unlink(self.dir / "product_map.md")
        self.write("target.md", DOC)
        os.symlink(self.dir / "target.md", self.dir / "product_map.md")
        refused("not a regular file")
        os.unlink(self.dir / "product_map.md")
        os.mkfifo(self.dir / "product_map.md")
        refused("not a regular file")
        os.unlink(self.dir / "product_map.md")
        self.write("product_map.md", DOC)
        raw, identity = mapsplit.read_document(self.dir, "product_map.md")
        self.assertEqual((raw, identity), (DOC.encode(), (os.lstat(self.dir / "product_map.md").st_dev, os.lstat(self.dir / "product_map.md").st_ino)))

    def test_plan_file_refusals(self) -> None:
        def refused(reason: str, path: Path) -> None:
            with self.assertRaises(mapsplit.MapSplitError) as caught:
                mapsplit.read_plan(path)
            self.assertTrue(any(reason in p for p in caught.exception.problems), caught.exception.problems)

        target = self.write("target.txt", "x\n")
        os.symlink(target, self.dir / "link.txt")
        refused("not a regular file", self.dir / "link.txt")
        os.mkfifo(self.dir / "fifo.txt")
        refused("not a regular file", self.dir / "fifo.txt")
        refused("over the cap", self.write("big.txt", b"#" * (mapsplit.PLAN_CAP + 1)))
        refused("not valid UTF-8", self.write("bad.txt", b"\xff\xfe\n"))
        refused("No such file", self.dir / "none.txt")
        self.assertEqual(mapsplit.read_plan(self.write("ok.txt", b"#" * mapsplit.PLAN_CAP)), b"#" * mapsplit.PLAN_CAP)
        self.assertEqual(self.parse_problems("\xff"), ["line 1: header: the first line is not the plan header"])
        with self.assertRaises(mapsplit.MapSplitError):
            mapsplit.parse_plan(b"\xff", PROJECTS)

    def test_dry_run_writes_nothing(self) -> None:
        self.write("product_map.md", DOC)
        plan = self.write("plan.txt", plan_text(DOC, three_areas()))

        def snapshot() -> list:
            return sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in self.dir.rglob("*"))

        before = snapshot()
        mapsplit.dry_run(self.dir, "product_map.md", plan, PROJECTS, {})
        mapsplit.draft(mapsplit.outline(DOC.encode(), "product_map.md"), BUDGETS)
        self.assertEqual(snapshot(), before)
        self.assertFalse(any(p.name == ".lock" for p in self.dir.rglob("*")))


class TimeBoundTest(Base):
    LIMIT = 10.0

    def timed(self, work) -> float:
        start = time.perf_counter()
        work()
        return time.perf_counter() - start

    def test_worst_case_inputs_time_bound(self) -> None:
        text = "".join(f"## h{i}\n{'x' * 30}\n" for i in range(100_000))
        self.assertLess(len(text), mapsplit.statebudget.READ_CAP)
        self.write("product_map.md", text)
        self.assertLess(self.timed(lambda: mapsplit.draft(mapsplit.outline(text.encode(), "product_map.md"), BUDGETS)), self.LIMIT)
        count = 100_000
        ranges = ", ".join(["1-%d" % count] * 25_000)
        plan = plan_text(text, f"area: a\n{COVERS}\nsections: {ranges}\n")
        self.assertLessEqual(len(plan.encode()), mapsplit.PLAN_CAP)
        self.assertGreater(len(plan.encode()), mapsplit.PLAN_CAP - 60_000)
        path = self.write("plan.txt", plan)
        outcome: list = []
        self.assertLess(self.timed(lambda: outcome.append(mapsplit.dry_run(self.dir, "product_map.md", path, PROJECTS, {}))), self.LIMIT)
        self.assertEqual(outcome[0]["status"], "rejected")
        self.assertLessEqual(len(outcome[0]["data"]["problems"]), mapsplit.MAX_PROBLEMS + 1)
        ok_path = self.write("ok_plan.txt", plan_text(text, f"area: a\n{COVERS}\nsections: 1-{count}\n"))
        done: list = []
        self.assertLess(self.timed(lambda: done.append(mapsplit.dry_run(self.dir, "product_map.md", ok_path, PROJECTS, {}))), self.LIMIT)
        self.assertEqual(done[0]["status"], "warnings")
        fdfa = "".join(f"## \ufdfa{i}\n{'x' * 20}\n" for i in range(100_000))
        out_holder: list = []
        self.assertLess(self.timed(lambda: out_holder.append(mapsplit.draft(mapsplit.outline(fdfa.encode(), "product_map.md"), BUDGETS))), self.LIMIT)
        self.assertTrue(out_holder[0].isascii())
        wide = "".join(f"## {'\ufdfa' * 200}\nx\n" for _ in range(3000))
        self.assertLess(self.timed(lambda: mapsplit.draft(mapsplit.outline(wide.encode(), "product_map.md"), BUDGETS)), self.LIMIT)


if __name__ == "__main__":
    unittest.main()
