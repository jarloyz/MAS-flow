from __future__ import annotations

import os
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


if __name__ == "__main__":
    unittest.main()
