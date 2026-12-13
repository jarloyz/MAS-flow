from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hygiene  # noqa: E402

TEMPLATE = Path(__file__).resolve().parents[2] / "templates" / "board.md"


def board(**columns: str) -> str:
    """Build a board; keyword names use `_` for spaces (In_Progress)."""
    parts = ["# Board", ""]
    for name, body in columns.items():
        parts.append("## " + name.replace("_", " "))
        parts.append(body)
        parts.append("")
    return "\n".join(parts)


def lint(text: str) -> list[tuple[str, str, str]]:
    return [(f.rule, f.id, f.detail) for f in hygiene.lint_board(hygiene.parse_board(text))]


class BoardLintTest(unittest.TestCase):
    def test_no_track_lists_missing_and_question_mark_only(self) -> None:
        text = board(
            Inbox="\n".join([
                "- [A] none · cap: C-1",
                "- [B] bare · track: ?",
                "- [C] empty · track:",
                "- [D] tentative · track: full?",
                "- [E] ops · track: ops",
            ])
        )
        self.assertEqual(
            [("no_track", "A", ""), ("no_track", "B", ""), ("no_track", "C", "")], lint(text)
        )

    def test_done_cards_are_never_findings(self) -> None:
        text = board(
            Done="\n".join([
                "- [A] x · track: ? · resolved",
                "- ~~[B]~~ · DONE",
            ])
        )
        self.assertEqual([], lint(text))
        self.assertFalse(hygiene.parse_board(text)[0].is_open)

    def test_closure_marker_whole_word_any_case(self) -> None:
        words = [
            "resolved", "ABSORBED", "Duplicate", "resuelto", "resuelta",
            "absorbido", "absorbida", "duplicado", "duplicada",
        ]
        text = board(Inbox="\n".join(f"- [W{i}] has {w}. · track: fast" for i, w in enumerate(words)))
        found = lint(text)
        self.assertEqual([f"W{i}" for i in range(9)], sorted((f[1] for f in found), key=lambda s: int(s[1:])))
        self.assertTrue(all(f[0] == "closure_marker" for f in found))
        self.assertEqual("absorbed", dict((f[1], f[2]) for f in found)["W1"])

    def test_closure_marker_ignores_absorbs_and_longer_words(self) -> None:
        words = ["Absorbs", "absorbe", "duplicates", "unresolved", "supersedes"]
        text = board(Inbox="\n".join(f"- [W{i}] {w} · track: fast" for i, w in enumerate(words)))
        self.assertEqual([], lint(text))

    def test_blocked_incomplete_names_missing_fields(self) -> None:
        text = board(
            Blocked="\n".join([
                "- [A] none · track: fast",
                "- [B] owner only · owner: me · track: fast",
                "- [C] bad review · owner: me · next: go · review: soon · track: fast",
                "- [D] ok · owner: me · next: go · review: 2026-12-01 · track: fast",
            ])
        )
        self.assertEqual(
            [
                ("blocked_incomplete", "A", "missing: owner, next, review"),
                ("blocked_incomplete", "B", "missing: next, review"),
                ("blocked_incomplete", "C", "missing: review"),
            ],
            lint(text),
        )

    def test_blocked_with_past_review_date_is_not_a_finding(self) -> None:
        text = board(
            Blocked="\n".join([
                "- [A] old · owner: me · next: go · review: 2020-01-01 · track: fast",
                "- [B] gated · owner: Human-gated · next: decide · review: 2020-01-01 · track: fast",
            ])
        )
        self.assertEqual([], lint(text))

    def test_duplicate_id_listed_once_with_line_numbers(self) -> None:
        text = board(
            Inbox="\n".join([
                "- [DUP] first · track: fast",
                "- [OTHER] x · track: fast",
                "",
                "_note_",
                "- [IDEA] a · track: fast",
                "- [IDEA] b · track: fast",
                "- [IDEA] c · track: fast",
                "- [IDEA] d · track: fast",
                "- [IDEA] e · track: fast",
                "- [IDEA] f · track: fast",
            ]),
            Done="- [DUP] second",
        )
        found = [f for f in lint(text) if f[0] == "duplicate_id"]
        self.assertEqual(2, len(found))
        self.assertEqual("DUP", found[0][1])
        self.assertRegex(found[0][2], r"^lines 4, 1\d$")
        self.assertEqual("IDEA", found[1][1])
        self.assertEqual("lines 8, 9, 10, 11, 12, 13", found[1][2])

    def test_indented_card_is_its_own_open_card(self) -> None:
        text = board(Inbox="- [A] parent · track: fast\n  - [B] child resolved · track: fast")
        cards = hygiene.parse_board(text)
        self.assertEqual(["A", "B"], [c.raw_id for c in cards])
        self.assertEqual([("closure_marker", "B", "resolved")], lint(text))

    def test_struck_through_id_is_a_card_with_closure_marker(self) -> None:
        text = board(Inbox="- ~~[X]~~ · DONE · track: fast")
        cards = hygiene.parse_board(text)
        self.assertEqual(("X",), cards[0].ids)
        self.assertTrue(cards[0].struck)
        self.assertEqual([("closure_marker", "X", "struck-through id")], lint(text))

    def test_note_and_rule_lines_end_a_card(self) -> None:
        text = board(
            Inbox="- [A] first · track: fast\n_a duplicate note_\nabsorbed text\n- [B] two · track: fast\n---\nresolved after rule",
        )
        cards = hygiene.parse_board(text)
        self.assertNotIn("duplicate", cards[0].text)
        self.assertNotIn("resolved", cards[1].text)
        self.assertEqual([], lint(text))

    def test_field_after_bold_label_is_read(self) -> None:
        text = board(Inbox="- [A] title\n  - **Card info:** track: full · cap: CAP-X-01\n  - owner: me")
        card = hygiene.parse_board(text)[0]
        self.assertEqual("full", hygiene.track_of(card))
        self.assertTrue(hygiene.has_capability(card))
        self.assertEqual([], lint(text))

    def test_has_capability_rejects_question_mark(self) -> None:
        card = hygiene.parse_board(board(Inbox="- [A] t · cap: ? · track: fast"))[0]
        self.assertFalse(hygiene.has_capability(card))

    def test_checkbox_lines_are_not_cards(self) -> None:
        text = board(Inbox="- [A] t · track: fast\n  - [ ] step\n  - [x] done step\n  - [X] other")
        cards = hygiene.parse_board(text)
        self.assertEqual(["A"], [c.raw_id for c in cards])
        self.assertIn("step", cards[0].text)

    def test_compound_ids_split_on_plus(self) -> None:
        text = board(Inbox="- [A + B+C] t · track: ?")
        self.assertEqual(("A", "B", "C"), hygiene.parse_board(text)[0].ids)
        self.assertEqual(["A", "B", "C"], [f[1] for f in lint(text)])
        self.assertEqual({"A", "B", "C"}, hygiene.open_ids(hygiene.parse_board(text)))

    def test_card_under_unknown_heading_is_open(self) -> None:
        text = board(Inbox="", Parking="- [A] t")
        cards = hygiene.parse_board(text)
        self.assertTrue(cards[0].is_open)
        self.assertEqual([("no_track", "A", "")], lint(text))

    def test_board_without_columns_is_an_error(self) -> None:
        with self.assertRaises(hygiene.HygieneError):
            hygiene.parse_board("# Board\n\n- [A] t\n")
        with self.assertRaises(hygiene.HygieneError):
            hygiene.parse_board("# Board\n\n## Notes\n- [A] t\n")
        with self.assertRaises(hygiene.HygieneError):
            hygiene.parse_board("- [A] t\n## Inbox\n")

    def test_template_board_has_no_cards(self) -> None:
        self.assertEqual([], hygiene.parse_board(TEMPLATE.read_text(encoding="utf-8")))

    def test_struck_checkbox_x_under_open_column_is_a_struck_card(self) -> None:
        text = board(Inbox="- ~~[x]~~ t")
        self.assertTrue(hygiene.parse_board(text)[0].struck)
        self.assertIn(("closure_marker", "x", "struck-through id"), lint(text))

    def test_repeated_id_inside_one_compound_card_is_not_a_duplicate(self) -> None:
        text = board(Inbox="- [A + A] t · track: fast")
        self.assertEqual([], [f for f in lint(text) if f[0] == "duplicate_id"])

    def test_lone_plus_id_gives_exactly_one_no_track_finding(self) -> None:
        text = board(Inbox="- [+] t")
        self.assertEqual([("no_track", "+", "")], lint(text))


def sh(cwd: Path, *args: str) -> str:
    proc = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    sh(repo, "git", "init", "-q", "-b", "main")
    sh(repo, "git", "config", "user.email", "test@example.com")
    sh(repo, "git", "config", "user.name", "Test")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    sh(repo, "git", "add", "README.md")
    sh(repo, "git", "commit", "-q", "-m", "init")
    return repo


def commit_file(repo: Path, name: str, text: str = "x\n") -> None:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    sh(repo, "git", "add", "--", name)
    sh(repo, "git", "commit", "-q", "-m", f"add {name}")


def unmerged_branch(repo: Path, name: str) -> None:
    sh(repo, "git", "checkout", "-q", "-b", name)
    commit_file(repo, f"{name.replace('/', '_')}.txt")
    sh(repo, "git", "checkout", "-q", "main")


def spec_text(*paths: Path) -> str:
    lines = ["# Slice", "", "- **Create/modify:**"] + [f"  - `{p}`" for p in paths]
    return "\n".join(lines + ["- **Read before editing:** `/elsewhere/ignored.py`", ""])


class GitCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = make_repo(self.root)
        self.state = self.root / "state"
        self.state.mkdir()
        self.projects = [("app", self.repo)]

    def write_spec(self, relative: str, *paths: Path) -> None:
        target = self.state / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(spec_text(*paths), encoding="utf-8")

    def ids(self, findings: list[hygiene.Finding]) -> list[tuple[str, str]]:
        return [(f.rule, f.id) for f in findings]


class ParkedTest(unittest.TestCase):
    def test_parked_orphan_only_without_open_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            for card_id in ("A", "B", "C"):
                (state / f"handoff.parked-{card_id}.md").write_text("x", encoding="utf-8")
            (state / "handoff.md").write_text("x", encoding="utf-8")
            cards = hygiene.parse_board(
                board(Inbox="- [A] t · track: fast", Done="- [B] done · track: fast")
            )
            found = hygiene.parked_orphans(state, hygiene.open_ids(cards))
            self.assertEqual(
                [("parked_orphan", "B"), ("parked_orphan", "C")], [(f.rule, f.id) for f in found]
            )
            self.assertEqual([], hygiene.parked_orphans(state / "missing", set()))


class GitDetectorTest(GitCase):
    def test_unmerged_branch_listed_with_project(self) -> None:
        unmerged_branch(self.repo, "masflow/S1")
        found = hygiene.unmerged_branches(self.projects, "masflow/", "main")
        self.assertEqual([("unmerged_branch", "app:masflow/S1")], self.ids(found))

    def test_merged_and_non_prefix_branches_not_listed(self) -> None:
        sh(self.repo, "git", "branch", "masflow/MERGED")
        unmerged_branch(self.repo, "other/feature")
        self.assertEqual([], hygiene.unmerged_branches(self.projects, "masflow/", "main"))
        self.assertEqual(
            [("unmerged_branch", "app:other/feature")],
            self.ids(hygiene.unmerged_branches(self.projects, "other/", "main")),
        )

    def test_uncommitted_file_of_another_story_listed_with_project(self) -> None:
        commit_file(self.repo, "tracked.txt")
        commit_file(self.repo, "staged.txt")
        (self.repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
        (self.repo / "staged.txt").write_text("changed\n", encoding="utf-8")
        sh(self.repo, "git", "add", "--", "staged.txt")
        (self.repo / "new.txt").write_text("n\n", encoding="utf-8")
        self.write_spec(
            "archive/OLD/slices/slice-1.md",
            self.repo / "tracked.txt", self.repo / "staged.txt", self.repo / "new.txt",
        )
        paths = hygiene.story_spec_paths(self.state, None)
        found = hygiene.uncommitted_slice_files(self.projects, paths)
        self.assertEqual(
            [("uncommitted_slice", "app:new.txt"), ("uncommitted_slice", "app:staged.txt"),
             ("uncommitted_slice", "app:tracked.txt")],
            self.ids(found),
        )
        self.assertEqual({"OLD"}, {f.detail for f in found})

    def test_current_story_branch_and_files_are_skipped(self) -> None:
        unmerged_branch(self.repo, "masflow/CUR")
        unmerged_branch(self.repo, "masflow/OTHER")
        (self.repo / "new.txt").write_text("n\n", encoding="utf-8")
        self.write_spec("archive/CUR/slices/slice-1.md", self.repo / "new.txt")
        self.write_spec("parked/PARKED/slice-1.md", self.repo / "other.txt")
        self.assertEqual(
            [("unmerged_branch", "app:masflow/OTHER")],
            self.ids(hygiene.unmerged_branches(self.projects, "masflow/", "main", "CUR")),
        )
        paths = hygiene.story_spec_paths(self.state, "CUR")
        self.assertEqual({"PARKED"}, set(paths))
        self.assertEqual([], hygiene.uncommitted_slice_files(self.projects, paths))
        listed = hygiene.uncommitted_slice_files(self.projects, hygiene.story_spec_paths(self.state, None))
        self.assertEqual([("uncommitted_slice", "app:new.txt")], self.ids(listed))

    def test_committed_slice_file_is_not_listed(self) -> None:
        self.write_spec("archive/OLD/slices/slice-1.md", self.repo / "README.md")
        paths = hygiene.story_spec_paths(self.state, None)
        self.assertEqual({str(self.repo / "README.md")}, paths["OLD"])
        self.assertEqual([], hygiene.uncommitted_slice_files(self.projects, paths))

    def test_project_in_a_subdirectory_of_its_repo(self) -> None:
        commit_file(self.repo, "sub/t.py")
        (self.repo / "sub" / "t.py").write_text("changed\n", encoding="utf-8")
        (self.repo / "sub" / "x.py").write_text("n\n", encoding="utf-8")
        (self.repo / "top.txt").write_text("n\n", encoding="utf-8")
        self.write_spec(
            "archive/OLD/slices/slice-1.md",
            self.repo / "sub" / "t.py", self.repo / "sub" / "x.py", self.repo / "top.txt",
        )
        projects = [("app", self.repo / "sub"), ("again", self.repo)]
        found = hygiene.uncommitted_slice_files(projects, hygiene.story_spec_paths(self.state, None))
        self.assertEqual(
            [("uncommitted_slice", "app:sub/t.py"), ("uncommitted_slice", "app:sub/x.py"),
             ("uncommitted_slice", "app:top.txt")],
            self.ids(found),
        )

    def test_names_with_spaces_and_newlines_listed_correctly(self) -> None:
        spaced = self.repo / "a b.txt"
        newline = self.repo / "line\nbreak.txt"
        spaced.write_text("n\n", encoding="utf-8")
        newline.write_text("n\n", encoding="utf-8")
        self.assertEqual(
            {str(spaced), str(newline)}, hygiene.dirty_files(self.repo)
        )
        self.write_spec(
            "archive/OLD/slices/slice-1.md", spaced, self.repo / "break.txt", self.repo / "line"
        )
        found = hygiene.uncommitted_slice_files(
            self.projects, hygiene.story_spec_paths(self.state, None)
        )
        self.assertEqual([("uncommitted_slice", "app:a b.txt")], self.ids(found))

    def test_option_like_and_control_char_values_rejected(self) -> None:
        bad_values = ("-x", "a\x00b", "a\nb", "a\x7fb", "")
        good = dict(prefix="masflow/", main="main", story="S1")
        checked = 0
        with mock.patch("hygiene.subprocess.run") as run:
            for bad in bad_values:
                for field in ("prefix", "main", "story"):
                    args = {**good, field: bad}
                    with self.assertRaises(hygiene.HygieneError):
                        hygiene.unmerged_branches(
                            self.projects, args["prefix"], args["main"], args["story"]
                        )
                    with self.assertRaises(hygiene.HygieneError):
                        hygiene.story_leftovers(
                            self.state, self.projects, args["prefix"], args["main"], args["story"], []
                        )
                    checked += 2
                if not bad:
                    continue  # Path("") is "."
                with self.assertRaises(hygiene.HygieneError):
                    hygiene.unmerged_branches([("app", Path(bad))], "masflow/", "main")
                with self.assertRaises(hygiene.HygieneError):
                    hygiene.uncommitted_slice_files([("app", Path(bad))], {})
                checked += 2
            for bad in ("../x", "a/b"):
                with self.assertRaises(hygiene.HygieneError):
                    hygiene.story_leftovers(self.state, self.projects, "masflow/", "main", bad, [])
                checked += 1
            run.assert_not_called()
        self.assertGreaterEqual(checked, 40)

    def test_spec_paths_outside_projects_or_with_dotdot_ignored(self) -> None:
        (self.repo / "x").write_text("n\n", encoding="utf-8")
        text = spec_text(self.repo / "sub" / ".." / "x", Path("/etc/hostname"))
        self.assertEqual(["/etc/hostname"], hygiene.spec_paths(text))
        self.write_spec("archive/OLD/slices/slice-1.md", self.repo / "sub" / ".." / "x")
        self.assertEqual(
            [], hygiene.uncommitted_slice_files(self.projects, hygiene.story_spec_paths(self.state, None))
        )
        self.assertEqual({str(self.repo / "x")}, hygiene.dirty_files(self.repo))

    def test_git_failure_raises_with_cause(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        with self.assertRaisesRegex(hygiene.HygieneError, "not a git repository"):
            hygiene.unmerged_branches([("plain", plain)], "masflow/", "main")
        with self.assertRaisesRegex(hygiene.HygieneError, "nomain"):
            hygiene.unmerged_branches(self.projects, "masflow/", "nomain")
        with self.assertRaises(hygiene.HygieneError):
            hygiene.dirty_files(plain)

    def test_unreadable_spec_raises(self) -> None:
        target = self.state / "archive" / "OLD" / "slices"
        target.mkdir(parents=True)
        (target / "slice-1.md").write_bytes(b"\xff\xfe\x00bad")
        with self.assertRaises(hygiene.HygieneError):
            hygiene.story_spec_paths(self.state, None)

    def test_spec_paths_reads_create_modify_block_when_present(self) -> None:
        with_block = spec_text(Path("/r/a.py"), Path("/r/./b.py"))
        self.assertEqual(["/r/a.py", "/r/b.py"], hygiene.spec_paths(with_block))
        without_block = "old spec: `/r/a.py` and `/r/c.py`, relative `x/y.py`"
        self.assertEqual(["/r/a.py", "/r/c.py"], hygiene.spec_paths(without_block))

    def test_spec_paths_pairs_inline_code_spans(self) -> None:
        block = "- **Create/modify:**\n"
        self.assertEqual(["/r/a", "/r/b"], hygiene.spec_paths(block + "  - `/r/a`/`/r/b`\n"))
        self.assertEqual(["/r/c"], hygiene.spec_paths(block + "  - `word`/ then `/r/c`\n"))
        self.assertEqual([], hygiene.spec_paths(block + "  - `word`/ trailing `\n"))
        self.assertEqual(["/r/a", "/r/b"], hygiene.spec_paths("`/r/a`/`/r/b`"))
        self.assertEqual(["/r/c"], hygiene.spec_paths("`word`/ then `/r/c`"))
        self.assertEqual([], hygiene.spec_paths("`word`/ trailing `"))

    def test_code_span_shape_is_pinned(self) -> None:
        self.assertEqual("`([^`\\n]*)`", hygiene._CODE_SPAN.pattern)
        self.assertEqual(re.UNICODE, hygiene._CODE_SPAN.flags)
        self.assertEqual(["/r/a", "/r/b"], hygiene.backticked_paths("`/r/a` and `/r/b`"))
        self.assertEqual([], hygiene.backticked_paths("`word`/rest"))
        # The stray backtick pairs with the opener of the next span: today this yields no path (IDEA-2).
        self.assertEqual([], hygiene.backticked_paths("x ` un `/r/c` y"))
        self.assertEqual([], hygiene.backticked_paths("`/r/a\nb`"))


class LeftoverTest(GitCase):
    def leftovers(self, story: str, text: str) -> list[hygiene.Finding]:
        cards = hygiene.parse_board(text)
        return hygiene.story_leftovers(self.state, self.projects, "masflow/", "main", story, cards)

    def test_leftovers_name_branch_slice_file_card_and_parked(self) -> None:
        unmerged_branch(self.repo, "masflow/S1")
        (self.repo / "new.txt").write_text("n\n", encoding="utf-8")
        self.write_spec("slices/slice-1.md", self.repo / "new.txt")
        (self.state / "handoff.parked-S1.md").write_text("x", encoding="utf-8")
        found = self.leftovers("S1", board(Inbox="- [C1] follow-up from S1 · track: ?"))
        self.assertEqual(
            [
                ("leftover_branch", "app:masflow/S1"),
                ("leftover_slice_file", "app:new.txt"),
                ("leftover_card", "C1"),
                ("leftover_parked", "S1"),
            ],
            self.ids(found),
        )
        other = self.leftovers("S2", board(Inbox="- [C1] t · track: fast"))
        self.assertEqual([("leftover_slice_file", "app:new.txt")], self.ids(other))

    def test_leftover_scan_pairs_inline_code_spans(self) -> None:
        (self.repo / "new.txt").write_text("n\n", encoding="utf-8")
        target = self.state / "slices" / "slice-1.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"- **Create/modify:**\n  - `word`/ then `{self.repo / 'new.txt'}`\n", encoding="utf-8")
        found = self.leftovers("S1", board(Inbox="- [C9] t · track: fast"))
        self.assertEqual([("leftover_slice_file", "app:new.txt")], self.ids(found))

    def test_leftover_card_needs_tag_and_missing_cap_or_track(self) -> None:
        text = board(
            Inbox="\n".join([
                "- [A] x from S · cap: CAP-X-01 · track: full",
                "- [B] x after S · track: ?",
                "- [C] x from S-OTHER · track: ?",
                "- [D] x from S · track: full",
            ]),
            Done="- [E] x from S · track: ?",
        )
        found = self.leftovers("S", text)
        self.assertEqual([("leftover_card", "B"), ("leftover_card", "D")], self.ids(found))
        self.assertEqual("missing: cap, track", found[0].detail)
        self.assertEqual("missing: cap", found[1].detail)


ALL_ON = {rule: True for rule in hygiene.RULES}


def finds(**rules: list[str]) -> dict[str, list[hygiene.Finding]]:
    """Findings for every rule; the keyword names the rules that hold ids."""
    return {rule: [hygiene.Finding(rule, card_id) for card_id in rules.get(rule, [])] for rule in hygiene.RULES}


class BaselineCase(GitCase):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.state / hygiene.BASELINE_NAME
        self.config: dict = {}
        self.raw_projects = [("app", str(self.repo), self.repo)]

    def accept(self, found=None, enabled=None, names=("app",), reason="because", **kwargs) -> dict[str, int]:
        return hygiene.accept(
            self.state, found if found is not None else finds(), [], enabled or ALL_ON,
            list(names), reason, **kwargs,
        )

    def report(self, found, baseline=None, enabled=None, names=("app",), errors=()) -> hygiene.Report:
        if baseline is None:
            baseline = hygiene.load_baseline(self.state)
        return hygiene.evaluate(found, list(errors), baseline, enabled or ALL_ON, list(names))

    def events(self) -> list[dict]:
        return hygiene.state.read_events(self.state)

    def write_board(self, text: str = "# Board\n\n## Inbox\n") -> None:
        (self.state / "board.md").write_text(text, encoding="utf-8")
        digest, _ = hygiene.write_snapshot(self.state, hygiene.build_snapshot(self.state, text))
        hygiene.state.append_event(self.state, {"board_snapshot_sha256": digest})

    def raw_baseline(self, raw: bytes) -> None:
        """Write bytes as the baseline AND record their digest, so only the content is at fault."""
        self.path.write_bytes(raw)
        hygiene.state.append_event(self.state, {"baseline_sha256": hashlib.sha256(raw).hexdigest()})


class BaselineRatchetTest(BaselineCase):
    def test_new_id_is_red_when_count_did_not_grow(self) -> None:
        self.accept(finds(closure_marker=["A", "B"]))
        report = self.report(finds(closure_marker=["A", "C"]))
        row = report.rows["closure_marker"]
        self.assertEqual((2, 2), (row["count"], row["baseline"]))
        self.assertEqual(["C"], row["new"])
        self.assertEqual(["B"], row["fixed"])
        self.assertFalse(report.green)

    def test_red_run_leaves_baseline_byte_identical(self) -> None:
        self.accept(finds(closure_marker=["A", "B"]))
        before, events = self.path.read_bytes(), self.events()
        report = self.report(finds(closure_marker=["A", "C"]))
        self.assertEqual({}, hygiene.ratchet(self.state, report))
        errored = self.report(finds(closure_marker=["A"]), errors=["git broke"])
        self.assertEqual({}, hygiene.ratchet(self.state, errored))
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(events, self.events())

    def test_green_run_removes_fixed_ids_never_adds(self) -> None:
        self.accept(finds(closure_marker=["A", "B"], no_track=["X"]))
        original = hygiene.load_baseline(self.state)
        report = self.report(finds(closure_marker=["A"], no_track=["X"]))
        self.assertTrue(report.green)
        self.assertEqual({"closure_marker": ["B"]}, hygiene.ratchet(self.state, report))
        after = hygiene.load_baseline(self.state)
        self.assertEqual({"A"}, after["findings"]["closure_marker"])
        self.assertEqual({"X"}, after["findings"]["no_track"])
        for key in ("accepted_at", "reason", "rules", "projects"):
            self.assertEqual(original[key], after[key])
        last = self.events()[-1]
        self.assertEqual(("hygiene_ratchet", "masflow"), (last["mode"], last["agent"]))
        self.assertEqual({}, hygiene.ratchet(self.state, self.report(finds(closure_marker=["A"], no_track=["X"]))))
        self.assertEqual(2, len(self.events()))

    def test_missing_baseline_still_shows_counts(self) -> None:
        report = hygiene.evaluate(finds(no_track=["A", "B"]), [], None, ALL_ON, ["app"])
        self.assertEqual((2, None), (report.rows["no_track"]["count"], report.rows["no_track"]["baseline"]))
        self.assertFalse(report.green)


class BaselineLoadTest(BaselineCase):
    def test_bad_baseline_is_red_with_cause(self) -> None:
        valid = {
            "version": 1, "accepted_at": "t", "reason": "r", "rules": {}, "projects": [], "findings": {},
        }

        def dumped(**changes: object) -> bytes:
            return json.dumps({**valid, **changes}).encode("utf-8")

        cases = [
            ("no file", None, "cannot read"),
            ("directory", "dir", "cannot read"),
            ("invalid utf-8", b"\xff\xfe\x00", "UTF-8"),
            ("invalid json", b"{", "JSON"),
            ("wrong shape", b"[]", "malformed"),
            ("extra key", dumped(extra=1), "malformed"),
            ("bad version", dumped(version=2), "malformed"),
            ("non-string id", dumped(findings={"no_track": [1]}), "malformed"),
            ("unknown rule", dumped(findings={"nope": []}), "malformed"),
            ("unknown rule switch", dumped(rules={"nope": True}), "malformed"),
            ("non-bool switch", dumped(rules={"no_track": "yes"}), "malformed"),
        ]
        for label, content, cause in cases:
            with self.subTest(label):
                if self.path.is_dir():
                    self.path.rmdir()
                elif self.path.exists():
                    self.path.unlink()
                if content == "dir":
                    self.path.mkdir()
                elif content is not None:
                    self.raw_baseline(content)
                with self.assertRaisesRegex(hygiene.HygieneError, cause):
                    hygiene.load_baseline(self.state)

    def test_absent_rule_in_findings_reads_as_empty(self) -> None:
        self.raw_baseline(json.dumps({
            "version": 1, "accepted_at": "t", "reason": "r", "rules": {},
            "projects": [], "findings": {"no_track": ["A"]},
        }).encode("utf-8"))
        loaded = hygiene.load_baseline(self.state)
        self.assertEqual({"A"}, loaded["findings"]["no_track"])
        self.assertEqual(set(), loaded["findings"]["closure_marker"])

    def test_hand_edited_baseline_is_red(self) -> None:
        self.accept(finds(no_track=["A"]))
        edited = json.loads(self.path.read_text(encoding="utf-8"))
        edited["findings"]["no_track"].append("SNEAKED")
        self.path.write_text(json.dumps(edited, indent=2) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(hygiene.HygieneError, "sha256"):
            hygiene.load_baseline(self.state)

    def test_baseline_without_digest_record_is_red(self) -> None:
        self.accept(finds(no_track=["A"]))
        (self.state / "events.jsonl").unlink()
        with self.assertRaisesRegex(hygiene.HygieneError, "digest record"):
            hygiene.load_baseline(self.state)
        hygiene.state.append_event(self.state, {"mode": "other"})
        with self.assertRaisesRegex(hygiene.HygieneError, "digest record"):
            hygiene.load_baseline(self.state)

    def test_extra_can_never_override_the_digest(self) -> None:
        self.accept(finds(no_track=["A"]), extra={"baseline_sha256": "x", "agent": "evil"})
        recorded = [e for e in self.events() if "baseline_sha256" in e]
        self.assertEqual(1, len(recorded))
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), recorded[0]["baseline_sha256"])
        self.assertEqual("human", recorded[0]["agent"])
        self.assertEqual(1, hygiene.load_baseline(self.state)["version"])

    def test_every_write_records_its_digest(self) -> None:
        self.accept(finds(no_track=["A", "B"]), extra={"note": "n"})
        first_bytes = self.path.read_bytes()
        hygiene.ratchet(self.state, self.report(finds(no_track=["A"])))
        recorded = [e for e in self.events() if "baseline_sha256" in e]
        self.assertEqual(2, len(recorded))
        self.assertEqual("n", recorded[0]["note"])
        self.assertEqual(hashlib.sha256(first_bytes).hexdigest(), recorded[0]["baseline_sha256"])
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), recorded[1]["baseline_sha256"])
        self.assertIsNone(recorded[0]["story"])
        self.path.write_bytes(first_bytes)  # an older, once-valid baseline is no longer the recorded one
        with self.assertRaises(hygiene.HygieneError):
            hygiene.load_baseline(self.state)


class AcceptTest(BaselineCase):
    def test_accept_writes_findings_rules_projects(self) -> None:
        enabled = {**ALL_ON, "unmerged_branch": False}
        found = finds(no_track=["B", "A"], unmerged_branch=["app:x"])
        counts = self.accept(found, enabled, names=("zeta", "app"), reason="  why  ")
        self.assertEqual(2, counts["no_track"])
        self.assertEqual(0, counts["unmerged_branch"])
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        data = json.loads(text)
        self.assertEqual(1, data["version"])
        self.assertEqual("why", data["reason"])
        self.assertEqual(["app", "zeta"], data["projects"])
        self.assertEqual(["A", "B"], data["findings"]["no_track"])
        self.assertEqual([], data["findings"]["unmerged_branch"])
        self.assertIs(False, data["rules"]["unmerged_branch"])
        self.assertIs(True, data["rules"]["no_track"])
        self.assertIn('\n  "version"', text)
        self.assertEqual(hygiene.state.read_events(self.state)[-1]["agent"], "human")

    def test_accept_refuses_blank_reason_and_errors(self) -> None:
        self.accept(finds(no_track=["A"]))
        before, events = self.path.read_bytes(), self.events()
        with self.assertRaises(hygiene.HygieneError):
            self.accept(finds(no_track=["A", "B"]), reason="   ")
        with self.assertRaises(hygiene.HygieneError):
            hygiene.accept(self.state, finds(), ["git broke"], ALL_ON, ["app"], "because")
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(events, self.events())

    def test_baseline_write_is_atomic_and_locked(self) -> None:
        self.accept(finds(no_track=["A"]))
        before, events = self.path.read_bytes(), self.events()
        depth = []
        real_locked = hygiene.state.locked

        @contextlib.contextmanager
        def tracked(state_dir):
            with real_locked(state_dir):
                depth.append(1)
                try:
                    yield
                finally:
                    depth.pop()

        def failing(path, text):
            self.assertEqual([1], depth)  # the write happens inside the lock
            raise OSError("disk full")

        with mock.patch("hygiene.state.locked", tracked), mock.patch("hygiene.state.write_atomic", failing):
            with self.assertRaises(OSError):
                self.accept(finds(no_track=["A", "B"]))
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(events, self.events())
        self.assertEqual([], depth)


class RuleSwitchTest(BaselineCase):
    def test_absent_key_means_every_rule_on(self) -> None:
        for config in ({}, {"gates": {}}, {"gates": {"hygiene": {}}}, {"gates": []}):
            self.assertEqual(ALL_ON, hygiene.enabled_rules(config))
            self.assertEqual([], hygiene.config_problems(config))
        partial = hygiene.enabled_rules({"gates": {"hygiene": {"no_track": False}}})
        self.assertIs(False, partial["no_track"])
        self.assertIs(True, partial["duplicate_id"])

    def test_config_problems_unknown_rule_and_non_boolean(self) -> None:
        for value in ("yes", 1, [], None):
            config = {"gates": {"hygiene": {"no_track": value}}}
            self.assertEqual(1, len(hygiene.config_problems(config)), value)
            with self.assertRaises(hygiene.HygieneError):
                hygiene.enabled_rules(config)
        self.assertIn("nope", hygiene.config_problems({"gates": {"hygiene": {"nope": True}}})[0])
        self.assertEqual(1, len(hygiene.config_problems({"gates": {"hygiene": []}})))
        found, errors = hygiene.collect(
            self.state, {"gates": {"hygiene": {"no_track": "yes"}}}, self.raw_projects, None
        )
        self.assertEqual(({}, 1), (found, len(errors)))

    def test_git_rules_off_do_not_run_git(self) -> None:
        self.write_board("# Board\n\n## Inbox\n- [A] t\n")
        config = {"gates": {"hygiene": {"unmerged_branch": False, "uncommitted_slice": False}}}
        with mock.patch("hygiene.subprocess.run") as run:
            found, errors = hygiene.collect(self.state, config, self.raw_projects, "S1")
            run.assert_not_called()
        self.assertEqual([], errors)
        self.assertNotIn("unmerged_branch", found)
        self.assertNotIn("uncommitted_slice", found)
        self.assertEqual(["A"], [f.id for f in found["no_track"]])

    def test_rule_off_at_accept_is_off_and_green(self) -> None:
        off = {**ALL_ON, "no_track": False}
        self.accept(finds(), off)
        report = self.report(finds(no_track=["A"]), enabled=off)
        self.assertTrue(report.green)
        row = report.rows["no_track"]
        self.assertEqual((False, None, []), (row["enabled"], row["count"], row["new"]))
        self.assertIn("no_track: off", report.render())

    def test_rule_switched_off_after_accept_is_red(self) -> None:
        self.accept(finds())
        off = {**ALL_ON, "no_track": False}
        report = self.report(finds(), enabled=off)
        self.assertFalse(report.green)
        self.assertEqual(1, len(report.drift))
        self.assertIn("no_track", report.drift[0])
        self.accept(finds(), off)
        self.assertTrue(self.report(finds(), enabled=off).green)

    def test_project_removed_after_accept_is_red(self) -> None:
        self.accept(finds(), names=("app", "other"))
        report = self.report(finds(), names=("app",))
        self.assertFalse(report.green)
        self.assertIn("other", report.drift[0])
        self.accept(finds(), names=("app",))
        self.assertTrue(self.report(finds(), names=("app",)).green)


class CollectTest(BaselineCase):
    def test_bad_board_is_red_with_cause(self) -> None:
        board_path = self.state / "board.md"
        cases = [
            ("missing", None),
            ("directory", "dir"),
            ("invalid utf-8", b"\xff\xfe\x00"),
            ("no column", b"# Board\n- [A] t\n"),
        ]
        for label, content in cases:
            with self.subTest(label):
                if board_path.is_dir():
                    board_path.rmdir()
                elif board_path.exists():
                    board_path.unlink()
                if content == "dir":
                    board_path.mkdir()
                elif content is not None:
                    board_path.write_bytes(content)
                found, errors = hygiene.collect(self.state, self.config, self.raw_projects, None)
                self.assertEqual(1, len(errors))
                self.assertTrue(errors[0].startswith("board:"))
                for rule in (*hygiene.BOARD_RULES, "parked_orphan"):
                    self.assertNotIn(rule, found)
                self.assertIn("unmerged_branch", found)
                report = hygiene.evaluate(found, errors, None, ALL_ON, ["app"])
                self.assertFalse(report.green)
                self.assertIsNone(report.rows["no_track"]["count"])

    def test_git_failure_is_red_with_cause(self) -> None:
        self.write_board()
        plain = self.root / "plain"
        plain.mkdir()
        found, errors = hygiene.collect(self.state, self.config, [("plain", str(plain), plain)], None)
        self.assertEqual(2, len(errors))
        self.assertTrue(all("not a git repository" in cause for cause in errors))
        self.assertIn("no_track", found)
        self.assertNotIn("unmerged_branch", found)
        self.assertFalse(hygiene.evaluate(found, errors, None, ALL_ON, ["plain"]).green)

    def test_option_like_value_is_cause_and_git_never_runs(self) -> None:
        self.write_board()
        cases = {
            "path": (self.config, [("app", "-x", self.repo)], None),
            "prefix": ({"git": {"branch_prefix": "-x"}}, self.raw_projects, None),
            "main": ({"git": {"main_branch": "-x"}}, self.raw_projects, None),
            "story": (self.config, self.raw_projects, "-x"),
        }
        with mock.patch("hygiene.subprocess.run") as run:
            for label, (config, projects, story) in cases.items():
                with self.subTest(label):
                    found, errors = hygiene.collect(self.state, config, projects, story)
                    self.assertEqual({}, found)
                    self.assertEqual(1, len(errors))
                    self.assertIn("-x", errors[0])
            run.assert_not_called()

    def test_collect_finds_board_and_git_rules(self) -> None:
        self.write_board("# Board\n\n## Inbox\n- [A] t\n")
        unmerged_branch(self.repo, "masflow/S1")
        (self.state / "handoff.parked-Z.md").write_text("x", encoding="utf-8")
        found, errors = hygiene.collect(self.state, self.config, self.raw_projects, None)
        self.assertEqual([], errors)
        self.assertEqual(["A"], [f.id for f in found["no_track"]])
        self.assertEqual(["Z"], [f.id for f in found["parked_orphan"]])
        self.assertEqual(["app:masflow/S1"], [f.id for f in found["unmerged_branch"]])
        skipped, _ = hygiene.collect(self.state, self.config, self.raw_projects, "S1")
        self.assertEqual([], skipped["unmerged_branch"])


class RenderTest(BaselineCase):
    def test_render_escapes_control_characters(self) -> None:
        self.accept(finds())
        hostile = "\nhygiene: green"
        found = {**finds(), "no_track": [hygiene.Finding("no_track", hostile, "d\r\nhygiene: green x")]}
        report = self.report(found, errors=["cause\nhygiene: green"])
        text = report.render()
        self.assertFalse([line for line in text.splitlines() if line.startswith("hygiene:")])
        self.assertIn("\\x0ahygiene: green", text)
        self.assertIn("\\u2028", text)
        self.assertIn("no_track: on count=1 baseline=0", text)
        self.assertEqual(report.to_dict()["green"], report.green)


class ParkedBranchTest(BaselineCase):
    def park(self, card_id: str) -> None:
        (self.state / f"handoff.parked-{card_id}.md").write_text("x", encoding="utf-8")

    def parked_ids(self, text: str) -> set[str]:
        return hygiene.properly_parked_ids(self.state, hygiene.open_ids(hygiene.parse_board(text)))

    def unmerged(self, text: str) -> list[tuple[str, str]]:
        found = hygiene.unmerged_branches(
            self.projects, "masflow/", "main", None, self.parked_ids(text)
        )
        return self.ids(found)

    def test_parked_open_card_branch_is_not_listed(self) -> None:
        unmerged_branch(self.repo, "masflow/P1")
        self.park("P1")
        self.assertEqual([], self.unmerged(board(Inbox="- [P1] t · track: fast")))

    def test_parked_card_in_done_branch_is_listed(self) -> None:
        unmerged_branch(self.repo, "masflow/P1")
        self.park("P1")
        self.assertEqual(
            [("unmerged_branch", "app:masflow/P1")],
            self.unmerged(board(Done="- [P1] t · track: fast")),
        )

    def test_open_card_without_parked_file_branch_is_listed(self) -> None:
        unmerged_branch(self.repo, "masflow/P1")
        self.assertEqual(
            [("unmerged_branch", "app:masflow/P1")],
            self.unmerged(board(Inbox="- [P1] t · track: fast")),
        )

    def test_exemption_is_exact_name_only(self) -> None:
        for name in ("masflow/P1", "masflow/P1-2", "masflow/OTHER"):
            unmerged_branch(self.repo, name)
        self.park("P1")
        self.assertEqual(
            [("unmerged_branch", "app:masflow/OTHER"), ("unmerged_branch", "app:masflow/P1-2")],
            sorted(self.unmerged(board(Inbox="- [P1] t · track: fast"))),
        )

    def test_parked_file_with_card_absent_from_board_is_listed(self) -> None:
        unmerged_branch(self.repo, "masflow/P1")
        self.park("P1")
        self.assertEqual(
            [("unmerged_branch", "app:masflow/P1")],
            self.unmerged(board(Inbox="- [Q] t · track: fast")),
        )

    def test_properly_parked_ids_helper(self) -> None:
        for card_id in ("OPEN", "DONE", "GONE", "A", "B", "NOFILE"):
            if card_id != "NOFILE":
                self.park(card_id)
        text = board(
            Inbox="- [OPEN] t · track: fast\n- [A + B] c · track: fast\n- [NOFILE] t · track: fast",
            Done="- [DONE] t · track: fast",
        )
        self.assertEqual({"OPEN", "A", "B"}, self.parked_ids(text))
        self.assertEqual(set(), hygiene.properly_parked_ids(self.state / "missing", {"OPEN"}))

    def test_unsafe_parked_id_is_rejected(self) -> None:
        with self.assertRaises(hygiene.HygieneError):
            hygiene.unmerged_branches(self.projects, "masflow/", "main", None, {"-x"})

    def test_collect_exempts_parked_branch_and_keeps_orphan(self) -> None:
        unmerged_branch(self.repo, "masflow/P1")
        unmerged_branch(self.repo, "masflow/P1-2")
        self.park("P1")
        self.park("ORPHAN")
        self.write_board(board(Inbox="- [P1] t · track: fast"))
        found, errors = hygiene.collect(self.state, self.config, self.raw_projects, None)
        self.assertEqual([], errors)
        self.assertEqual(["app:masflow/P1-2"], [f.id for f in found["unmerged_branch"]])
        self.assertEqual(["ORPHAN"], [f.id for f in found["parked_orphan"]])

    def test_collect_unreadable_board_gives_no_parked_exemption(self) -> None:
        unmerged_branch(self.repo, "masflow/P1")
        self.park("P1")
        self.write_board(board(Inbox="- [P1] t · track: fast"))
        (self.state / "board.md").write_bytes(b"\xff\xfe\x00")
        found, errors = hygiene.collect(self.state, self.config, self.raw_projects, None)
        self.assertEqual(1, len(errors))
        self.assertTrue(errors[0].startswith("board:"))
        self.assertEqual(["app:masflow/P1"], [f.id for f in found["unmerged_branch"]])
        self.assertNotIn("parked_orphan", found)


if __name__ == "__main__":
    unittest.main()
