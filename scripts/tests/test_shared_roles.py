"""Role marking of the shared protocol (METHOD-10): grammar, selection, wiring and no rule lost from any prompt."""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import masflow  # noqa: E402
import sharedroles  # noqa: E402
from tests.test_prompts import workspace  # noqa: E402

REAL_SHARED = masflow.CORE_DIR / "_shared.md"
CLAUSE = "AGENTS-ONLY-CLAUSE-7731"
SHARED_WITH_BLOCKS = (
    "## PROTOCOL\n\n### One\n<!-- @all -->\nfor everyone\n<!-- @begin agents -->\n" + CLAUSE + "\n<!-- @end -->\ntail one\n\n"
    "### Two\n<!-- @agents -->\n" + CLAUSE + " section\n\n### Three\n<!-- @all -->\nfor everyone too\n"
)
HEAD = "## T\n\n### A\n<!-- @all -->\nbody\n"

# (opening characters, minimum bytes) of every text line of the source, in order, written by hand from the source at METHOD-10.
SOURCE_LINES = [
    ('## MAS-FLOW SH', 53),
    ('', 0),
    ('### State file', 36),
    ('', 0),
    ('| File | Purpo', 34),
    ('|---|---|---|', 13),
    ('| `handoff.md`', 314),
    ('| `slices/slic', 131),
    ('| `core_archit', 143),
    ('| `product_map', 149),
    ('| `board.md` |', 1393),
    ('| `repository_', 95),
    ('| `functional_', 135),
    ('| `lessons.md`', 175),
    ('| `history.md`', 59),
    ('| `areas/<docu', 189),
    ('| `areas_archi', 168),
    ('| `prepared/<I', 208),
    ('| `.main/<repo', 107),
    ('| `events.json', 351),
    ('', 0),
    ('Absolute paths', 185),
    ('', 0),
    ('**Planning lan', 805),
    ('Text under `.m', 134),
    ('Without those ', 49),
    ('', 0),
    ('### Remnants (', 22),
    ('', 0),
    ('A remnant is a', 116),
    ('`sev:` is set ', 177),
    ('At gate time a', 94),
    ('The `med` defa', 71),
    ('Phase 6 routin', 102),
    ('A residual ris', 145),
    ('`low` or optio', 158),
    ('`high` or `med', 248),
    ('An applied `qu', 111),
    ('Outside the st', 278),
    ('A security rem', 124),
    ('A security `ne', 55),
    ('Human acceptan', 140),
    ('A cleanup or f', 181),
    ('No agent creat', 138),
    ('An inherited n', 147),
    ('An inherited n', 133),
    ('', 0),
    ('### Context bu', 29),
    ('', 0),
    ('Every agent re', 118),
    ('', 0),
    ('{{BUDGETS}}', 11),
    ('', 0),
    ('The whole plan', 136),
    ('', 0),
    ('- `masflow.py ', 304),
    ('', 0),
    ('Read only what', 160),
    ('', 0),
    ('A state docume', 191),
    ('(a) Before act', 516),
    ('(b) Open only ', 345),
    ('(c) A document', 92),
    ('(d) A document', 83),
    ('(e) A listed a', 94),
    ('(f) Only the a', 1800),
    ('', 0),
    ('### Handoff fr', 62),
    ('', 0),
    ('```yaml', 7),
    ('masflow: 1', 10),
    ('story: HU-123 ', 41),
    ('title: Short t', 18),
    ('capability: CA', 92),
    ('track: full   ', 49),
    ('phase: 4      ', 119),
    ('status: in_pro', 115),
    ('current_slice:', 50),
    ('next_agent: te', 18),
    ('next_task: Run', 50),
    ('updated_by: gu', 17),
    ('updated_at: 20', 22),
    ('```', 3),
    ('', 0),
    ('### Canonical ', 55),
    ('', 0),
    ('| Status | Mea', 43),
    ('|---|---|---|', 13),
    ('| `success` | ', 68),
    ('| `warnings` |', 84),
    ('| `needs_info`', 133),
    ('| `rejected` |', 172),
    ('| `needs_human', 143),
    ('| `error` | Co', 104),
    ('', 0),
    ('### Result env', 66),
    ('', 0),
    ('```json', 7),
    ('{', 1),
    ('  "agent": "<y', 25),
    ('  "status": "s', 69),
    ('  "summary": "', 43),
    ('  "data": { ".', 51),
    ('  "handoff_log', 98),
    ('}', 1),
    ('```', 3),
    ('', 0),
    ('### Projects i', 30),
    ('', 0),
    ('{{PROJECTS}}', 12),
    ('', 0),
    ('### Environmen', 21),
    ('', 0),
    ('{{ENVIRONMENT}', 15),
    ('', 0),
    ('### Gates and ', 35),
    ('', 0),
    ('Running a comm', 201),
    ('', 0),
    ('| Tier | Who |', 33),
    ('|---|---|---|-', 17),
    ('| 1. Slice sel', 220),
    ('| 2. Slice che', 254),
    ('| 2b. Slice au', 128),
    ('| 3. Story clo', 433),
    ('| 4. Verify | ', 255),
    ('', 0),
    ('- Guard policy', 32),
    ('- **Security s', 458),
    ('- A re-audit a', 108),
    ('- A production', 123),
    ('- Full suites ', 139),
    ('- **Real-data ', 149),
    ('', 0),
    ('### Universal ', 19),
    ('', 0),
    ('1. Read the ha', 120),
    ('2. Always use ', 106),
    ('3. Stay inside', 153),
    ('4. If `{{LESSO', 118),
    ('5. Never write', 60),
    ('6. Respond to ', 90),
    ('', 0),
]


def source_text() -> str:
    return REAL_SHARED.read_text(encoding="utf-8")


def write_agent(root: Path, name: str, front: str, body: str) -> None:
    path = root / ".masflow" / "agents" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\n{front}---\n\n{body}\n", encoding="utf-8")


def core_copy(tmp: Path, shared: str | bytes | None) -> Path:
    """A temp copy of agents/core with the given `_shared.md` (None removes it)."""
    core = tmp / "core"
    shutil.copytree(masflow.CORE_DIR, core)
    target = core / "_shared.md"
    if shared is None:
        target.unlink()
    else:
        target.write_bytes(shared if isinstance(shared, bytes) else shared.encode("utf-8"))
    return core


def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def temp_workspace(tmp: Path, runtimes: list[str] | None = None) -> masflow.Workspace:
    ws = workspace([], runtimes or ["claude-code", "opencode"])
    return masflow.Workspace(tmp / "ws", ws.config)


def run_command(command, ws: masflow.Workspace) -> tuple[int | str | None, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = None
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            command(ws)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def expected_lines(source: str, audience: str) -> list[str]:
    """The non-blank, placeholder-free text lines the audience must find in its prompt, in order."""
    return [line for line in sharedroles.select(source, audience).split("\n") if line.strip() and "{{" not in line]


def missing_lines(prompt: str, source: str, audience: str) -> list[str]:
    """The expected lines (first 60 characters) not found in `prompt`, as an ordered subsequence of its lines."""
    prompt_lines = prompt.split("\n")
    position = 0
    missing = []
    for line in expected_lines(source, audience):
        try:
            position = prompt_lines.index(line, position) + 1
        except ValueError:
            missing.append(line[:60])
    return missing


def render(ws: masflow.Workspace, name: str) -> str:
    agents = masflow.resolve_agents(ws)
    return masflow.full_prompt(agents[name], masflow.placeholder_values(ws, agents), "ADAPTER")


class GrammarTest(unittest.TestCase):
    def test_real_source_is_valid(self):
        self.assertEqual(sharedroles.problems(source_text()), [])
        sections = [line for line in source_text().split("\n") if line.startswith("### ")]
        self.assertEqual(len(sections), 10)
        self.assertEqual(source_text().count("<!-- @all -->"), 8)
        self.assertEqual(source_text().count("<!-- @agents -->"), 2)

    def test_bad_marking_names_the_section(self):
        cases = {
            "missing marker": ("## T\n\n### A\n<!-- @all -->\nx\n\n### B\nbody\n", "section «B»"),
            "marker at the end": ("## T\n\n### A\n<!-- @all -->\nx\n\n### B\n", "section «B»"),
            "unknown audience": ("## T\n\n### A\n<!-- @humans -->\nx\n", "unknown audience"),
            "comment line": (HEAD + "<!-- note -->\n", "not a valid marker"),
            "inline marker": (HEAD + "text <!-- @all --> more\n", "inside another line"),
            "marker not after a heading": (HEAD + "<!-- @all -->\n", "not right after a heading"),
            "trailing carriage return": ("## T\n\n### A\n<!-- @all -->\r\nx\n", "section «A»"),
            "nested block": (HEAD + "<!-- @begin agents -->\n<!-- @begin agents -->\nx\n<!-- @end -->\n", "nested"),
            "empty block": (HEAD + "<!-- @begin agents -->\n\n<!-- @end -->\n", "empty block"),
            "block unclosed at a heading": (HEAD + "<!-- @begin agents -->\nx\n\n### B\n<!-- @all -->\ny\n", "section «A»: block not closed"),
            "block unclosed at the end": (HEAD + "<!-- @begin agents -->\nx\n", "block not closed"),
            "end without start": (HEAD + "<!-- @end -->\n", "closed without a start"),
            "block in an agents section": ("## T\n\n### A\n<!-- @agents -->\n<!-- @begin agents -->\nx\n<!-- @end -->\n", "in an agents section"),
            "block before any section": ("## T\n<!-- @begin agents -->\nx\n<!-- @end -->\n### A\n<!-- @all -->\nx\n", "before the first section"),
            "marker before the first section": ("## T\n<!-- @all -->\n### A\n<!-- @all -->\nx\n", "before the first section"),
            "marker in a fence": (HEAD + "```\n<!-- @end -->\n```\n", "inside a code fence"),
            "unclosed fence": (HEAD + "```\ncode\n", "code fence not closed"),
            "no section": ("## T\nplain text\n", "no section"),
            "four hashes": (HEAD + "#### Deeper\n", "heading not written"),
            "indented heading": (HEAD + " ### Indented\n", "heading not written"),
            "tab heading": (HEAD + "\t### Tabbed\n", "heading not written"),
            "no space heading": (HEAD + "###Tight\n", "heading not written"),
            "title level heading": (HEAD + "## Another title\n", "heading not written"),
            "single hash heading": (HEAD + "# Top\n", "heading not written"),
        }
        for label, (text, expected) in cases.items():
            with self.subTest(label):
                found = sharedroles.problems(text)
                self.assertTrue(any(expected in problem for problem in found), f"{label}: {found}")
                if label not in ("no section", "marker before the first section", "block before any section"):
                    self.assertTrue(any("«A»" in problem or "«B»" in problem for problem in found), f"{label}: {found}")
                with self.assertRaises(ValueError):
                    sharedroles.select(text, "agents")

    def test_fenced_hash_lines_and_valid_blocks_are_accepted(self):
        text = HEAD + "```yaml\n# a comment\n### not a heading\n```\n<!-- @begin agents -->\n```\nx\n```\n<!-- @end -->\n"
        self.assertEqual(sharedroles.problems(text), [])

    def test_index_comment_is_not_a_marker(self):
        inline = HEAD + "A state document is an index when its first line is exactly `<!-- masflow:index v1 -->`, and more.\n"
        self.assertEqual(sharedroles.problems(inline), [])
        self.assertEqual(sharedroles.select(inline, "agents"), inline.replace("<!-- @all -->\n", ""))
        own_line = HEAD + "<!-- masflow:index v1 -->\n"
        self.assertTrue(any("not a valid marker" in p for p in sharedroles.problems(own_line)))

    def test_select_drops_sections_and_blocks_for_the_orchestrator(self):
        text = (
            "## T x\r\nintro\n\n### A\n<!-- @all -->\nkeep one\r\n<!-- @begin agents -->\nagent only\r\n<!-- @end -->\nafter\n\n"
            "### B\n<!-- @agents -->\nB body\n\n### C\n<!-- @all -->\nC body\n"
        )
        everyone = "## T x\r\nintro\n\n### A\nkeep one\r\nagent only\r\nafter\n\n### B\nB body\n\n### C\nC body\n"
        trimmed = "## T x\r\nintro\n\n### A\nkeep one\r\nafter\n\n### C\nC body\n"
        self.assertEqual(sharedroles.select(text, "agents"), everyone)
        self.assertEqual(sharedroles.select(text, "orchestrator"), trimmed)
        with self.assertRaises(ValueError):
            sharedroles.select(text, "humans")
        with self.assertRaises(ValueError):
            sharedroles.select(text, "all")


class WiringTest(unittest.TestCase):
    def prompt_with_source(self, shared: str, agents: dict[str, tuple[str, str]], name: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = temp_workspace(root)
            for agent, (front, body) in agents.items():
                write_agent(ws.root, agent, front, body)
            with mock.patch.object(masflow, "CORE_DIR", core_copy(root, shared)):
                return render(ws, name).replace(str(root), "ROOT")

    def test_only_the_core_orchestrator_is_trimmed(self):
        override = {"orchestrator": ("kind: orchestrator\n", "Replacement orchestrator body.")}
        other = {"chief": ("kind: orchestrator\n", "Another orchestrator body.")}
        extending = {"orchestrator": ("kind: orchestrator\nextends: orchestrator\n", "Extra duty.")}
        trimmed = self.prompt_with_source(SHARED_WITH_BLOCKS, {}, "orchestrator")
        self.assertNotIn(CLAUSE, trimmed)
        self.assertIn("for everyone too", trimmed)
        self.assertIn("tail one", trimmed)
        self.assertNotIn("### Two", trimmed)
        self.assertNotIn("<!-- @", trimmed)
        for label, agents, name in (("full override", override, "orchestrator"), ("other orchestrator", other, "chief")):
            with self.subTest(label):
                text = self.prompt_with_source(SHARED_WITH_BLOCKS, agents, name)
                self.assertEqual(text.count(CLAUSE), 2)
                self.assertIn("### Two", text)
                self.assertNotIn("<!-- @", text)
        extended = self.prompt_with_source(SHARED_WITH_BLOCKS, extending, "orchestrator")
        self.assertIn("Extra duty.", extended)
        self.assertNotIn(CLAUSE, extended)
        for agent in ("guard", "executor", "documenter"):
            self.assertEqual(self.prompt_with_source(SHARED_WITH_BLOCKS, {}, agent).count(CLAUSE), 2, agent)

    def test_agent_body_cannot_mark(self):
        marked = "Intro.\n<!-- @begin agents -->\nunclosed block\n<!-- @agents -->\n<!-- @end -->\n### Fake\n"
        plain = "Intro."
        for label, front, name in (("agent", "tools: [read]\n", "scribe"), ("extending orchestrator", "kind: orchestrator\nextends: orchestrator\n", "orchestrator")):
            with self.subTest(label):
                with_marks = self.prompt_with_source(SHARED_WITH_BLOCKS, {name: (front, marked)}, name)
                without = self.prompt_with_source(SHARED_WITH_BLOCKS, {name: (front, plain)}, name)
                self.assertIn("<!-- @begin agents -->\nunclosed block", with_marks)
                self.assertEqual(with_marks.replace(marked.rstrip(), "BODY"), without.replace(plain, "BODY"))

    def test_probe_config_text_cannot_mark(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = temp_workspace(Path(tmp))
            ws.config["projects"][0]["notes"] = ["<!-- @begin agents -->", "<!-- @end -->"]
            ws.config["environment"] = ["<!-- @agents -->"]
            text = render(ws, "guard")
            self.assertIn("- **app:** <!-- @begin agents -->", text)
            self.assertIn("- <!-- @agents -->", text)
            code, _, err = run_command(masflow.cmd_sync, ws)
            self.assertIsNone(code, err)

    def test_sync_stops_before_any_write(self):
        bad = SHARED_WITH_BLOCKS.replace("### Three\n<!-- @all -->\n", "### Three\n")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = temp_workspace(root)
            write_agent(ws.root, "aaa-notes", "kind: standalone\n", "Standalone helper.")
            with mock.patch.object(masflow, "CORE_DIR", core_copy(root, bad)):
                code, _, err = run_command(masflow.cmd_sync, ws)
                self.assertEqual(code, 1)
                self.assertIn("section «Three»", err)
                self.assertIn("agents/core/_shared.md", err)
                self.assertFalse((ws.root / ".claude").exists() or (ws.root / ".opencode").exists())
            with mock.patch.object(masflow, "CORE_DIR", core_copy(root / "good", SHARED_WITH_BLOCKS)):
                self.assertIsNone(run_command(masflow.cmd_sync, ws)[0])
            self.assertTrue((ws.root / ".claude" / "agents" / "tester.md").exists())
            write_agent(ws.root, "aaa-notes", "kind: standalone\n", "Standalone helper, changed.")
            ws.config["disabled_agents"] = ["tester"]
            before = tree(ws.root)
            with mock.patch.object(masflow, "CORE_DIR", core_copy(root / "bad", bad)):
                code, _, err = run_command(masflow.cmd_sync, ws)
            self.assertEqual(code, 1)
            self.assertIn("section «Three»", err)
            self.assertEqual(tree(ws.root), before)
            self.assertTrue((ws.root / ".claude" / "agents" / "tester.md").exists())

    def test_check_reports_bad_marking(self):
        bad = SHARED_WITH_BLOCKS.replace("<!-- @end -->\n", "")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = temp_workspace(root)
            with mock.patch.object(masflow, "CORE_DIR", core_copy(root, bad)):
                code, out, _ = run_command(masflow.cmd_check, ws)
            self.assertEqual(code, 1)
            self.assertIn("agents/core/_shared.md: section «One»: block not closed", out)
            self.assertIn("missing state file", out)

    def test_unreadable_source_or_module_is_one_problem(self):
        causes = {
            "non-utf8": (b"## T\n\xff\xfe\n", None, "cannot be read"),
            "missing": (None, None, "cannot be read"),
            "module": (SHARED_WITH_BLOCKS, {"sharedroles": None}, "sharedroles import failed"),
        }
        for label, (shared, modules, expected) in causes.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = temp_workspace(root)
                with mock.patch.object(masflow, "CORE_DIR", core_copy(root, shared)), mock.patch.dict(sys.modules, modules or {}):
                    code, out, _ = run_command(masflow.cmd_check, ws)
                    lines = [line for line in out.splitlines() if "agents/core/_shared.md:" in line]
                    self.assertEqual(code, 1)
                    self.assertEqual(len(lines), 1, out)
                    self.assertIn(expected, lines[0])
                    code, _, err = run_command(masflow.cmd_sync, ws)
                    self.assertEqual(code, 1)
                    self.assertIn(expected, err)
                    self.assertEqual(err.count("agents/core/_shared.md:"), 1, err)
                    self.assertFalse((ws.root / ".claude").exists() or (ws.root / ".opencode").exists())

    def test_old_config_syncs(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = json.loads((masflow.TEMPLATES_DIR / masflow.CONFIG_NAME).read_text(encoding="utf-8"))
            ws = masflow.Workspace(Path(tmp), config)
            for key in ("packs", "runtimes"):
                self.assertTrue(key in config)
            code, out, err = run_command(masflow.cmd_sync, ws)
            self.assertIsNone(code, err)
            self.assertIn("agents resolved", out)
            code, out, err = run_command(masflow.cmd_check, ws)
            self.assertNotIn("_shared.md", out + err)
            self.assertNotIn("Traceback", out + err)


class PromptsTest(unittest.TestCase):
    def all_workspaces(self, tmp: Path) -> masflow.Workspace:
        packs = sorted(p.name for p in masflow.PACKS_DIR.iterdir() if p.is_dir())
        ws = masflow.Workspace(tmp / "ws", workspace(packs, ["claude-code", "opencode"]).config)
        write_agent(ws.root, "scribe", "tools: [read]\n", "Project agent.")
        write_agent(ws.root, "chief", "kind: orchestrator\n", "Project orchestrator.")
        write_agent(ws.root, "guard", "extends: guard\ntools: [read]\n", "Project guard rules.")
        return ws

    def rendered(self, tmp: Path, source: str | None = None) -> tuple[masflow.Workspace, dict[str, list[str]]]:
        ws = self.all_workspaces(tmp)
        with mock.patch.object(masflow, "CORE_DIR", core_copy(tmp, source) if source is not None else masflow.CORE_DIR):
            return ws, self.render_all(ws)

    def render_all(self, ws: masflow.Workspace) -> dict[str, list[str]]:
        agents = masflow.resolve_agents(ws)
        values = masflow.placeholder_values(ws, agents)
        texts: dict[str, list[str]] = {}
        for agent in agents.values():
            if agent.is_standalone:
                continue
            for adapter in (masflow.CLAUDE_ORCHESTRATOR_ADAPTER if agent.is_orchestrator else masflow.CLAUDE_AGENT_ADAPTER.format(shell=""),
                            masflow.OPENCODE_ORCHESTRATOR_ADAPTER if agent.is_orchestrator else masflow.OPENCODE_AGENT_ADAPTER):
                texts.setdefault(agent.name, []).append(masflow.full_prompt(agent, values, adapter))
        return texts

    def test_every_agent_gets_the_whole_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assert_whole_protocol(Path(tmp), source_text())

    def test_whole_protocol_holds_with_agents_only_parts(self):
        source = source_text()
        source = source.replace("### Handoff front matter (machine-readable, never remove keys)\n<!-- @all -->", "### Handoff front matter (machine-readable, never remove keys)\n<!-- @agents -->")
        line = "- A re-audit after a fix covers the fix diff plus the gate's own open findings, never the whole story again."
        self.assertIn(line, source)
        source = source.replace(line, f"<!-- @begin agents -->\n{line}\n<!-- @end -->", 1)
        self.assertEqual(sharedroles.problems(source), [])
        with tempfile.TemporaryDirectory() as tmp:
            texts = self.assert_whole_protocol(Path(tmp), source)
            self.assertNotIn(line, texts["orchestrator"][0])
            self.assertIn(line, texts["guard"][0])

    def assert_whole_protocol(self, tmp: Path, source: str) -> dict[str, list[str]]:
        _, texts = self.rendered(tmp, source)
        core = {"guard", "executor", "orchestrator"}
        packs = {"executor_filament", "executor_laravel", "executor_shopify"}
        project = {"scribe", "chief"}
        self.assertTrue((core | packs | project) <= set(texts), sorted(texts))
        self.assertGreater(len(expected_lines(source, "agents")), 100)
        for name, prompts in texts.items():
            audience = "orchestrator" if name == "orchestrator" else "agents"
            for prompt in prompts:
                self.assertEqual(missing_lines(prompt, source, audience), [], f"{name} lost protocol lines")
        victim = expected_lines(source, "agents")[50]
        for name, prompts in texts.items():
            if name != "orchestrator":
                head, _, tail = prompts[0].rpartition(victim + "\n")
                self.assertEqual(missing_lines(head + tail, source, "agents"), [victim[:60]], name)
        return texts

    def test_no_marker_leaks(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws, texts = self.rendered(Path(tmp))
            for name, prompts in texts.items():
                for prompt in prompts:
                    self.assertNotIn("<!-- @", prompt, name)
            agents = masflow.resolve_agents(ws)
            values = masflow.placeholder_values(ws, agents)
            for runtime in ("claude-code", "opencode"):
                masflow.RUNTIMES[runtime](ws, agents, values)
            written = [p for p in ws.root.rglob("*.md")]
            self.assertGreater(len(written), 12)
            for path in written:
                self.assertNotIn("<!-- @", path.read_text(encoding="utf-8"), str(path))

    def test_source_inventory_is_complete(self):
        lines = sharedroles.select(source_text(), "agents").split("\n")
        self.assertEqual(len(lines), len(SOURCE_LINES))
        for number, (line, (opening, minimum)) in enumerate(zip(lines, SOURCE_LINES), start=1):
            self.assertTrue(line.startswith(opening), f"text line {number}: {line[:40]!r}")
            self.assertGreaterEqual(len(line.encode("utf-8")), minimum, f"text line {number} lost words")
        self.assertEqual(sum(1 for line in source_text().split("\n") if line.startswith("### ")), 10)


if __name__ == "__main__":
    unittest.main()
