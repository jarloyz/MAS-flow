import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hygiene, masflow, state  # noqa: E402


def cards_of(body: str, column: str = "Blocked") -> list:
    return hygiene.parse_board(f"## {column}\n{body}\n")


def card_of(line: str, column: str = "Blocked"):
    return cards_of(line, column)[0]


class PanelSourcesTest(unittest.TestCase):
    def test_masflow_reexports_the_state_reader(self) -> None:
        self.assertIs(masflow.split_front_matter, state.split_front_matter)
        self.assertIs(masflow.parse_scalar, state.parse_scalar)

    def test_front_matter_reader_cases(self) -> None:
        text = (
            '---\nitems: [a, "b"]\nnothing: null\nflag: true\n'
            'quoted: "x # y"\nplain: value # comment\n---\nbody\n'
        )
        meta, body = state.split_front_matter(text)
        self.assertEqual(meta["items"], ["a", "b"])
        self.assertIsNone(meta["nothing"])
        self.assertIs(meta["flag"], True)
        self.assertEqual(meta["quoted"], "x # y")
        self.assertEqual(meta["plain"], "value")
        self.assertEqual(body, "body\n")
        self.assertEqual(state.split_front_matter("no matter\n"), ({}, "no matter\n"))
        unclosed = "---\na: 1\nbody\n"
        self.assertEqual(state.split_front_matter(unclosed), ({}, unclosed))

    def test_blocked_fields_are_public(self) -> None:
        inline = card_of("- [A] t · owner: Human · next: do x · review: 2026-12-07 · track: fast")
        self.assertEqual(inline.owner, "Human")
        self.assertEqual(inline.next_action, "do x")
        self.assertEqual(inline.review, "2026-12-07")
        sub = card_of("- [B] t · track: fast\n  - owner: Ana\n  - next: ship\n  - review: 2026-12-08 (after)")
        self.assertEqual(sub.owner, "Ana")
        self.assertEqual(sub.next_action, "ship")
        self.assertEqual(sub.review, "2026-12-08 (after)")
        bare = card_of("- [C] t · track: fast")
        self.assertIsNone(bare.owner)
        self.assertIsNone(bare.next_action)
        self.assertIsNone(bare.review)

    def test_review_date_parses_iso_prefix_only(self) -> None:
        for review, expected in (
            ("2026-12-07", date(2026, 12, 7)),
            ("2026-12-07 (after deploy)", date(2026, 12, 7)),
            ("soon", None),
            ("2026-13-40", None),
        ):
            card = card_of(f"- [A] t · owner: H · next: n · review: {review} · track: fast")
            self.assertEqual(card.review_date, expected, review)
        self.assertIsNone(card_of("- [A] t · owner: H · next: n · track: fast").review_date)

    def test_review_date_agrees_with_the_blocked_lint(self) -> None:
        lines = [
            "- [A] t · owner: H · next: n · review: 2026-12-07 · track: fast",
            "- [B] t · owner: H · next: n · review: soon · track: fast",
            "- [C] t · owner: H · next: n · review: 2026-13-40 · track: fast",
            "- [D] t · owner: H · next: n · track: fast",
            "- [E] t · owner: H · next: n · review: 2026-12-07 (x) · track: fast",
            "- [F] t · next: n · review: soon · track: fast",
        ]
        cards = cards_of("\n".join(lines))
        flagged = {
            f.id for f in hygiene.lint_board(cards)
            if f.rule == "blocked_incomplete" and "review" in f.detail
        }
        self.assertEqual(len(cards), len(lines))
        for card in cards:
            self.assertEqual(card.review_date is None, card.raw_id in flagged, card.raw_id)

    def test_priority_marker_rule(self) -> None:
        self.assertEqual(card_of("- [A] **(P0)** title", "Ready").priority, "P0")
        self.assertEqual(card_of("- [A] **(Human 2026-12-01)** **(P1)** title", "Ready").priority, "P1")
        for line in (
            "- [A] **(high: CVE)** title",
            "- [A] **(P0: urgent)** title",
            "- [A] (P0) title",
            "- [A] title\n  - **(P2)** only here",
        ):
            self.assertIsNone(card_of(line, "Ready").priority, line)


if __name__ == "__main__":
    unittest.main()
