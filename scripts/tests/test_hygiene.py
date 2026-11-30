from __future__ import annotations

import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
