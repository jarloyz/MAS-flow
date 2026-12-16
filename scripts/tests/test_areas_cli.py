"""CLI wiring of area files (METHOD-9b): `check`, map drift, the archive gate and the ASCII output of lessons-rotate."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import signal
import sys
import unittest
from pathlib import Path
from unittest import mock

import areafiles
import areaglobs
import masflow
import statebudget
from tests.test_pipeline import CliCase, HygieneCliMixin, make_repo

MARKER = areafiles.MARKER
FIRST_LINE = "This document is split: read every area file listed below before using it."
BUDGET_LINE = re.compile(r"^  \S+\.md(?: \((?:index|area)\))?: (?:\d+ B|absent|unreadable)", re.M)
MOVED_LOG = "- 2026-01-01 HU-1 slice 1 — guard: cause \u202e \x85 \U000e0041 end"


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class AreasCliTest(HygieneCliMixin, CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.docs = {name: (self.state_dir / name).read_bytes() for name in areafiles.DOCUMENTS}

    # ---- helpers

    def put(self, relative: str, text: str | bytes) -> Path:
        path = self.state_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return path

    def split(self, doc: str = "product_map.md", areas: tuple[str, ...] = ("core",), covers: str = "app:README.md",
              extra: str = "") -> None:
        stem = doc[:-3]
        lines = "".join(f"- area: areas/{stem}/{name}.md\n" for name in areas)
        self.put(doc, f"{MARKER}\n{FIRST_LINE}\n\n# Map\n\n{lines}{extra}")
        for name in areas:
            self.put(f"areas/{stem}/{name}.md", f"---\ncovers: [{covers}]\n---\n### {name}\n")

    def unsplit(self) -> None:
        shutil.rmtree(self.state_dir / "areas", ignore_errors=True)
        for name, data in self.docs.items():
            (self.state_dir / name).write_bytes(data)

    def check_as_empty(self) -> tuple[int, str]:
        with mock.patch.object(areafiles, "inspect", return_value=masflow.empty_area_report()):
            return self.run_cli("check")

    def run_split(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        argv = sys.argv
        sys.argv = ["masflow.py", "--workspace", str(self.root), *args]
        code = 0
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                masflow.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
        finally:
            sys.argv = argv
        return code, out.getvalue(), err.getvalue()

    def _set_config(self, **changes) -> None:
        def change(config: dict) -> None:
            for key, value in changes.items():
                if value is None:
                    config.pop(key, None)
                else:
                    config[key] = value
        self.set_config(change)

    def tree(self, name: str) -> dict[str, bytes]:
        base = self.state_dir / name
        return {str(p.relative_to(base)): p.read_bytes() if p.is_file() else b"" for p in sorted(base.rglob("*"))}

    # ---- AC1

    def test_unsplit_check_output_is_unchanged(self) -> None:
        code, output = self.check_as_empty()
        self.assertEqual(code, 0, output)
        self.assertEqual(len(BUDGET_LINE.findall(output)), 6, output)
        self.assertEqual(self.run_cli("check"), (code, output))
        look_alikes = (
            f"# Map\n\n```\n{MARKER}\n- area: areas/product_map/core.md\n```\n\n"
            f"Inline `{MARKER}` and mid-sentence {MARKER} text.\n\n## Areas\n\n| area | file |\n|---|---|\n| core | x |\n\n"
            "- area: areas/product_map/core.md\n"
        )
        self.put("product_map.md", look_alikes)
        self.put("areas/product_map/notes.txt", "not an area file\n")
        self.put("areas_archive/product_map.md", f"{MARKER}\n- area: areas/product_map/gone.md\n")
        (self.state_dir / "areas_archive" / "link.md").symlink_to(self.state_dir / "history.md")
        expected = self.check_as_empty()
        self.assertEqual(expected[0], 0, expected[1])
        self.assertEqual(self.run_cli("check"), expected)
        self.assertEqual(len(BUDGET_LINE.findall(expected[1])), 6, expected[1])

    def test_unsplit_archive_is_unchanged(self) -> None:
        self.start_story()
        ws = masflow.find_workspace(str(self.root))
        self.assertEqual(masflow.area_report(ws)["problems"], [])
        self.assertEqual(masflow.area_report(ws)["indexes"], [])
        with mock.patch.object(areafiles, "inspect", return_value=masflow.empty_area_report()) as inspected:
            code, output = self.run_cli("archive-story")
        self.assertEqual(code, 0, output)
        inspected.assert_called_once()
        self.assertTrue(self.archived())
        self.assertEqual([e for e in self.events() if e["status"] == "needs_human"], [])

    # ---- AC2

    def test_valid_split_reports_bytes_and_budgets(self) -> None:
        self.split(areas=("core", "extra"))
        index = self.state_dir / "product_map.md"
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertIn("masflow check: OK", output)
        self.assertNotIn("area file warnings", output)
        self.assertNotIn("problems found", output)
        self.assertIn(f"product_map.md (index): {index.stat().st_size} B, budget 8192 B (default)", output)
        for name in ("core", "extra"):
            size = (self.state_dir / "areas" / "product_map" / f"{name}.md").stat().st_size
            self.assertIn(f"areas/product_map/{name}.md (area): {size} B, budget 12288 B (default)", output)
        self.put("areas_archive/product_map.md", f"{MARKER}\n- area: areas/product_map/gone.md\n")
        self.put("areas_archive/product_map.original-2026-01-01.md", "x" * 70000)
        (self.state_dir / "areas_archive" / "link.md").symlink_to(self.state_dir / "history.md")
        self.assertEqual(self.run_cli("check"), (code, output))

    # ---- AC3

    def test_lost_index_fails_check(self) -> None:
        self.split(areas=("core",))
        self.assertEqual(self.run_cli("check")[0], 0)
        original = read_text(self.state_dir / "product_map.md")
        cases = {
            "marker": (original.replace(f"{MARKER}\n", "", 1),
                       f"its first line is not exactly '{MARKER}' while area lines remain"),
            "area lines": ("".join(l for l in original.splitlines(True) if not l.startswith("- area:")),
                           "product_map.md: index lists no area"),
            "both": ("# Map\n\nnothing\n", f"its first line is not exactly '{MARKER}' and it lists no area"),
        }
        for label, (text, reason) in cases.items():
            with self.subTest(label):
                self.put("product_map.md", text)
                code, output = self.run_cli("check")
                self.assertEqual(code, 1, output)
                self.assertIn("masflow check: problems found", output)
                self.assertIn("product_map.md", output)
                self.assertIn(reason, output)
        self.put("product_map.md", original)
        self.assertEqual(self.run_cli("check")[0], 0)

    def test_linked_area_directory_fails_without_an_index(self) -> None:
        target = self.root / "elsewhere"
        target.mkdir()
        (self.state_dir / "areas").symlink_to(target)
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("areas: is a symbolic link; no area file is read", output)
        self.assertEqual(self.check_as_empty()[0], 0)

    def test_cut_list_still_fails_check(self) -> None:
        names = tuple(f"a{i:02d}" for i in range(51))
        self.put("product_map.md", f"{MARKER}\n" + "".join(f"- area: areas/product_map/{n}.md\n" for n in names))
        (self.state_dir / "areas" / "product_map").mkdir(parents=True)
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertEqual(output.count("listed but the file is missing"), 50)
        self.assertIn("product_map.md: 1 more problems not listed", output)

    def test_each_area_error_fails_check_and_is_named(self) -> None:
        (self.root / "realdir").mkdir()
        (self.root / "linkdir").symlink_to(self.root / "realdir")
        index = f"{MARKER}\n- area: areas/product_map/core.md\n"
        header = lambda covers: f"---\ncovers: {covers}\n---\n"  # noqa: E731
        cases = {
            "bad marker": ({"product_map.md": "<!-- masflow:index v2 -->\n- area: areas/product_map/core.md\n",
                            "areas/product_map/core.md": header("[app:README.md]")},
                           "product_map.md: line 1 looks like the index marker but is not exactly"),
            "bad covers": ({"areas/product_map/core.md": header("app:README.md")},
                           "areas/product_map/core.md: covers is not an inline list"),
            "absolute": ({"areas/product_map/core.md": header("[app:/etc/passwd]")},
                         "areas/product_map/core.md: covers entry 'app:/etc/passwd': absolute glob"),
            "dotdot": ({"areas/product_map/core.md": header("[app:../x]")},
                       "areas/product_map/core.md: covers entry 'app:../x': '..' segment"),
            "symlinked glob": ({"areas/product_map/core.md": header("[app:linkdir/*.md]")},
                               "covers entry 'app:linkdir/*.md' goes through a symbolic link"),
            "missing area": ({}, "areas/product_map/core.md: listed but the file is missing"),
            "unlisted area": ({"areas/product_map/core.md": header("[app:README.md]"),
                               "areas/product_map/other.md": header("[app:README.md]")},
                              "areas/product_map/other.md: an area file that product_map.md does not list"),
        }
        for label, (files, reason) in cases.items():
            with self.subTest(label):
                self.unsplit()
                self.put("product_map.md", index)
                (self.state_dir / "areas" / "product_map").mkdir(parents=True, exist_ok=True)
                for relative, text in files.items():
                    self.put(relative, text)
                code, output = self.run_cli("check")
                self.assertEqual(code, 1, output)
                self.assertIn("masflow check: problems found", output)
                self.assertIn(reason, output)

    # ---- AC4

    def test_unmatched_glob_warns_without_changing_the_exit(self) -> None:
        self.split(covers="app:nothing/**/*")
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertIn("area file warnings:", output)
        self.assertIn("areas/product_map/core.md: covers entry 'app:nothing/**/*' matches no file", output)
        self.assertLess(output.index("area file warnings:"), output.index("state-file budgets:"))
        self.assertIn("masflow check: OK", output)
        self._set_config(phases=["a", "a"])
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("matches no file", output)
        self.assertIn("config.phases:", output)

    # ---- AC5

    @contextlib.contextmanager
    def time_limit(self, seconds: int):
        def expired(*_):
            raise TimeoutError("check blocked on an unsafe area file")
        previous = signal.signal(signal.SIGALRM, expired)
        signal.alarm(seconds)
        try:
            yield
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

    def test_unsafe_area_file_fails_check(self) -> None:
        self.split(areas=("core", "link", "pipe"))
        folder = self.state_dir / "areas" / "product_map"
        (folder / "link.md").unlink()
        (folder / "link.md").symlink_to(self.state_dir / "history.md")
        (folder / "pipe.md").unlink()
        os.mkfifo(folder / "pipe.md")
        with self.time_limit(20):
            code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("areas/product_map/link.md: is a symbolic link, not read", output)
        self.assertIn("areas/product_map/pipe.md: is a FIFO, not read", output)

    def test_unsafe_unsplit_document_behaves_as_before(self) -> None:
        document = self.state_dir / "core_architecture.md"
        target = self.root / "arch_target.md"
        target.write_text("# Arch\n", encoding="utf-8")
        document.unlink()
        document.symlink_to(target)
        for strict in (False, True):
            with self.subTest(strict=strict):
                self._set_config(state_budgets={"strict": strict} if strict else None)
                expected = self.check_as_empty()
                self.assertEqual(self.run_cli("check"), expected)
                self.assertNotIn("area files", expected[1])

    # ---- AC6

    def pad(self, relative: str, size: int) -> None:
        path = self.state_dir / relative
        text = read_text(path)
        room = size - len(text.encode("utf-8"))
        self.assertGreater(room, 1)
        path.write_text(text + "p" * (room - 1) + "\n", encoding="utf-8")
        self.assertEqual(path.stat().st_size, size)

    def test_area_over_budget_warns_and_strict_fails(self) -> None:
        self.split()
        self.pad("product_map.md", 8193)
        self.pad("areas/product_map/core.md", 12289)
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertIn("masflow check: warnings", output)
        self.assertIn("state budget: product_map.md is 8193 B (state_budgets.index = 8192)", output)
        self.assertIn("state budget: areas/product_map/core.md is 12289 B (state_budgets.area = 12288)", output)
        self._set_config(state_budgets={"strict": True})
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("masflow check: problems found", output)
        self.assertIn("state budget: product_map.md is 8193 B (state_budgets.index = 8192)", output)
        self.assertIn("state budget: areas/product_map/core.md is 12289 B (state_budgets.area = 12288)", output)
        self._set_config(state_budgets={"area": "big"})
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn("config.state_budgets.area must be a positive integer", output)

    def test_read_caps_fail_without_strict(self) -> None:
        self.split()
        self.pad("areas/product_map/core.md", areafiles.AREA_CAP + 1)
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn(f"areas/product_map/core.md: area is {areafiles.AREA_CAP + 1} bytes, "
                      f"over the read cap of {areafiles.AREA_CAP} bytes", output)
        self.unsplit()
        self.split()
        self.pad("product_map.md", areafiles.INDEX_CAP + 1)
        code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertIn(f"product_map.md: index is {areafiles.INDEX_CAP + 1} bytes, "
                      f"over the read cap of {areafiles.INDEX_CAP} bytes; it is not validated", output)

    # ---- map drift

    def test_map_drift_reads_area_files(self) -> None:
        self.split(extra="See `docs/gone_from_index.md` here.\n")
        self.put("areas/product_map/core.md", "---\ncovers: [app:README.md]\n---\n### core\nSee `src/missing_file.py` now.\n")
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertIn("masflow check: 3 map entries point to missing paths", output)
        self.assertIn("~ repository_map.md:9 path/to/important/File.ext", output)
        self.assertIn("~ areas/product_map/core.md:5 src/missing_file.py", output)
        self.assertIn("~ product_map.md:7 docs/gone_from_index.md", output)
        self.assertNotIn("areas/product_map/core.md:1", output)
        ws = masflow.find_workspace(str(self.root))
        scanned = masflow.map_drift(ws, {"product_map.md": [("x.md", "a\n`gone/a.py`\n")]})
        self.assertEqual([d for d in scanned if not d.startswith("repository_map.md")], ["x.md:2 gone/a.py"])
        emptied = masflow.map_drift(ws, {"product_map.md": []})
        self.assertEqual([d for d in emptied if not d.startswith("repository_map.md")], [])

    def test_broken_module_is_one_problem_line(self) -> None:
        breakages = {
            "raises": mock.patch.object(areafiles, "inspect", side_effect=RuntimeError("boom \u202e \x85")),
            "no import": mock.patch.dict(sys.modules, {"areafiles": None}),
        }
        for label, patched in breakages.items():
            with self.subTest(label), patched:
                code, output = self.run_cli("check")
                self.assertEqual(code, 1, output)
                self.assertEqual(output.count("area files: cannot be checked:"), 1, output)
                self.assertTrue(output.isascii(), output)
                self.assertEqual(len(BUDGET_LINE.findall(output)), 6, output)
        self.assertIn("boom \\u202e \\x85", self.run_cli_with(breakages["raises"]))

    def test_incomplete_report_leaves_the_check_as_if_unsplit(self) -> None:
        self.split()
        partial = {"indexes": ["product_map.md"], "areas": [], "texts": {"product_map.md": []}}
        with mock.patch.object(areafiles, "inspect", return_value=partial):
            code, output = self.run_cli("check")
        self.assertEqual(code, 1, output)
        self.assertEqual(output.count("area files: cannot be checked:"), 1, output)
        self.assertEqual(len(BUDGET_LINE.findall(output)), 6, output)
        self.assertNotIn("(index)", output)

    def run_cli_with(self, patched) -> str:
        with patched:
            return self.run_cli("check")[1]

    # ---- archive gate

    def refusal_setup(self) -> dict:
        self.start_story()
        slices = self.state_dir / "slices"
        slices.mkdir()
        (slices / "slice-1.md").write_text("# Slice 1\n", encoding="utf-8")
        self.split()
        original = read_text(self.state_dir / "product_map.md")
        self.put("product_map.md", original.replace(f"{MARKER}\n", "", 1))
        return {"slices": self.tree("slices"), "archive": (self.state_dir / "archive").exists(),
                "baseline": self.baseline.read_bytes(), "handoff": self.handoff(), "original": original}

    def new_log_lines(self, before: str) -> list[str]:
        return [line for line in self.handoff().splitlines() if line not in before.splitlines()]

    def test_archive_refuses_area_problems(self) -> None:
        before = self.refusal_setup()
        code, output = self.run_cli("archive-story")
        envelope = json.loads(output)
        self.assertEqual((code, envelope["status"]), (masflow.EXIT_CODES["needs_human"], "needs_human"), output)
        self.assertTrue(any(f"its first line is not exactly '{MARKER}' while area lines remain" in line
                            for line in envelope["data"]["areas"]), output)
        self.assertEqual(envelope["summary"], "archive refused: 1 area problem(s) block story HU-1")
        self.assertEqual(self.tree("slices"), before["slices"])
        self.assertEqual((self.state_dir / "archive").exists(), before["archive"])
        self.assertFalse(self.archived())
        self.assertEqual(self.baseline.read_bytes(), before["baseline"])
        added = self.new_log_lines(before["handoff"])
        self.assertEqual(len(added), 1, added)
        self.assertIn("masflow:archive_story needs_human", added[0])
        self.assertEqual(masflow.split_front_matter(self.handoff())[0], masflow.split_front_matter(before["handoff"])[0])
        refusals = [e for e in self.events() if e["mode"] == "archive_story"]
        self.assertEqual([(e["agent"], e["status"]) for e in refusals], [("masflow", "needs_human")])
        self.assertEqual([e for e in self.events() if e["status"] == "success" and e["mode"] == "archive_story"], [])
        self.put("product_map.md", before["original"])
        code, output = self.run_cli("archive-story")
        self.assertEqual(code, 0, output)
        self.assertTrue(self.archived())

    def test_archive_refuses_when_areas_cannot_be_checked(self) -> None:
        before = self.refusal_setup()
        with mock.patch.object(areafiles, "inspect", side_effect=RuntimeError("boom \u202e")):
            code, output = self.run_cli("archive-story")
        envelope = json.loads(output)
        self.assertEqual((code, envelope["status"]), (1, "error"), output)
        self.assertTrue(output.isascii(), output)
        self.assertEqual(envelope["data"]["areas"], ["area files: cannot be checked: boom \\u202e"])
        self.assertFalse(self.archived())
        self.assertEqual(self.tree("slices"), before["slices"])
        self.assertEqual(len(self.new_log_lines(before["handoff"])), 1)
        self.assertEqual([e["agent"] for e in self.events() if e["mode"] == "archive_story"], ["masflow"])

    def test_archive_refuses_an_unopenable_state_directory(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can open any directory")
        self.start_story()
        self.split()
        os.chmod(self.state_dir, 0o311)
        self.addCleanup(os.chmod, self.state_dir, 0o755)
        code, output = self.run_cli("archive-story")
        os.chmod(self.state_dir, 0o755)
        envelope = json.loads(output)
        self.assertEqual((code, envelope["status"]), (masflow.EXIT_CODES["needs_human"], "needs_human"), output)
        self.assertEqual(envelope["data"]["areas"], ["state directory: cannot be opened or listed; no area file is read"])
        self.assertFalse(self.archived())

    def test_override_cannot_skip_area_problems(self) -> None:
        before = self.refusal_setup()
        self.set_board(self.CARD)
        with self.typed("1\n"), mock.patch.object(masflow, "human_confirms") as confirm:
            code, output = self.run_cli("hygiene-override", "--reason", "ship it")
            unread = sys.stdin.tell()
        envelope = json.loads(output)
        self.assertEqual((code, envelope["status"]), (masflow.EXIT_CODES["needs_human"], "needs_human"), output)
        self.assertEqual(envelope["summary"], "hygiene override refused: 1 area problem(s) block story HU-1")
        confirm.assert_not_called()
        self.assertEqual(unread, 0)
        self.assertFalse(self.archived())
        self.assertEqual(self.baseline.read_bytes(), before["baseline"])
        added = self.new_log_lines(before["handoff"])
        self.assertEqual(len(added), 1, added)
        self.assertNotIn(" human ", added[0])
        self.assertEqual([(e["agent"], e["mode"]) for e in self.events() if e["mode"] == "hygiene_override"],
                         [("masflow", "hygiene_override")])
        self.assertEqual([e for e in self.events() if e["agent"] == "human"], [])

    # ---- AC10

    def test_probe_refusal_log_reaches_stderr(self) -> None:
        self.put("lessons.md", read_text(self.state_dir / "lessons.md").rstrip("\n") + "\n" + MOVED_LOG + "\n")
        (self.state_dir / "lessons_archive.md").symlink_to(self.root / "README.md")
        code, out, err = self.run_split("lessons-rotate", "--apply")
        self.assertEqual(code, masflow.EXIT_CODES["rejected"], out)
        self.assertIn("lessons-rotate refused:", err)
        self.assertTrue(err.isascii(), err)

    def test_lessons_rotate_output_is_ascii(self) -> None:
        lessons = self.state_dir / "lessons.md"
        self.put("lessons.md", read_text(lessons).rstrip("\n") + "\n" + MOVED_LOG + "\n")
        raw = lessons.read_bytes()
        for char in ("\u202e", "\x85", "\U000e0041"):
            self.assertIn(char.encode("utf-8"), raw)
        for args in ((), ("--apply",)):
            with self.subTest(args=args):
                code, out, err = self.run_split("lessons-rotate", *args)
                self.assertEqual(code, 0, out + err)
                self.assertTrue(out.isascii(), out)
                self.assertTrue(err.isascii(), err)
                self.assertEqual(json.loads(out)["data"]["appended"]["Log"], [MOVED_LOG])
        archive = read_text(self.state_dir / "lessons_archive.md")
        self.assertIn(MOVED_LOG, archive)
        odd = Path(self.tmp.name) / "a\u202eb"
        odd.mkdir()
        self.root = make_repo(odd, with_origin=False)
        self.assertEqual(self.run_cli("init", "--yes")[0], 0)
        state_dir = self.root / ".masflow"
        (state_dir / "lessons.md").write_text(read_text(state_dir / "lessons.md").rstrip("\n") + "\n" + MOVED_LOG + "\n",
                                              encoding="utf-8")
        (state_dir / "lessons_archive.md").symlink_to(self.root / "README.md")
        code, out, err = self.run_split("lessons-rotate", "--apply")
        self.assertEqual(code, masflow.EXIT_CODES["rejected"], out)
        self.assertIn("lessons-rotate refused:", err)
        self.assertIn("\\u202e", out)
        self.assertIn("\\u202e", err)
        self.assertTrue(out.isascii() and err.isascii(), out + err)
        self.assertIn("a\u202eb", json.loads(out)["data"]["reason"])

    # ---- docs and prompts

    def test_docs_and_prompts_use_the_live_format(self) -> None:
        guide = read_text(masflow.MASFLOW_DIR / "docs" / "area-files.md")
        shared = read_text(masflow.MASFLOW_DIR / "agents" / "core" / "_shared.md")
        self.assertIn(MARKER, guide)
        self.assertIn(MARKER, shared)
        mib = 1024 * 1024
        for needle in (
            f"`state_budgets.index` {statebudget.SPLIT_BUDGETS['index']}",
            f"`state_budgets.area` {statebudget.SPLIT_BUDGETS['area']}",
            f"{areafiles.AREA_CAP // mib} MiB ({areafiles.AREA_CAP} B)",
            f"{areafiles.INDEX_CAP // mib} MiB ({areafiles.INDEX_CAP} B)",
            f"{areaglobs.MAX_ENTRIES} entries per glob",
            f"{areafiles.TOTAL_ENTRIES} entries per run",
            f"at most {areafiles.MAX_LISTED} problems and {areafiles.MAX_LISTED} warnings",
            f"at most {areafiles.MAX_AREAS} areas",
            f"over {areaglobs.MAX_GLOB_LENGTH} characters",
            *(f"`{name}`" for name in sorted(areaglobs.SKIPPED_DIRS)),
        ):
            self.assertEqual(guide.count(needle), 1, needle)
        index_example, area_example = re.findall(r"```markdown\n(.*?)```", guide, re.S)
        self.put("product_map.md", index_example)
        self.put("areas/product_map/core.md", area_example)
        (self.root / "src").mkdir()
        (self.root / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
        code, output = self.run_cli("check")
        self.assertEqual(code, 0, output)
        self.assertIn("masflow check: OK", output)
        self.assertNotIn("area file warnings", output)
        self.assertIn("areas/product_map/core.md (area):", output)

    def test_prompt_and_guide_share_the_archive_names(self) -> None:
        guide = read_text(masflow.MASFLOW_DIR / "docs" / "area-files.md")
        documenter = read_text(masflow.MASFLOW_DIR / "agents" / "core" / "documenter.md")
        self.assertEqual(documenter.count("areas_archive/<document stem>.md"), 1)
        for name in ("`areas_archive/`", "`<document stem>.md`", "`<document stem>.original-<date>.md`",
                     "`<document stem>.split-<date>/`"):
            self.assertIn(name, guide)
        self.assertEqual(guide.count("\n## Format\n"), 1)


if __name__ == "__main__":
    unittest.main()
