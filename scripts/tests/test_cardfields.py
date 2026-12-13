from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import boardrender  # noqa: E402
import cardfields  # noqa: E402
import cardstore  # noqa: E402
from cardfields import FieldError, check  # noqa: E402

PHASES = ["design", "build", "verify"]

VALID = [
    ("sev", "blocker", {}), ("sev", "info", {}),
    ("phase", "build", {"phases": PHASES}),
    ("wait", "human", {}), ("wait", "the API key arrives", {}),
    ("touches", "config", {}),
    ("files", "a.py", {}), ("files", "a.py,  b/c.py", {}),
    ("footprint", "abcdef0", {}), ("footprint", "0123456789abcdef0123456789abcdef01234567", {}),
    ("group", "billing", {}),
    ("size", "S", {}), ("size", "?", {}),
    ("prio", "1", {}), ("prio", "999999", {}),
    ("blocks", "A-1, B-2", {"owner": "C-3"}),
    ("classified", "2026-02-28", {}),
]

INVALID = [
    ("sev", "critical", {}), ("sev", "Med", {}), ("sev", "", {}),
    ("files", "../x", {}), ("files", "a/../b", {}), ("files", "-x", {}), ("files", ":(glob)x", {}),
    ("files", "/etc/passwd", {}), ("files", "a\\b", {}), ("files", "a.py, a.py", {}), ("files", "a.py,", {}),
    ("files", ",".join(f"f{n}.py" for n in range(21)), {}), ("files", "x" * 201, {}),
    ("footprint", "abcdef", {}), ("footprint", "a" * 41, {}), ("footprint", "ABCDEF0", {}),
    ("footprint", "g123456", {}),
    ("prio", "0", {}), ("prio", "01", {}), ("prio", "-1", {}), ("prio", "1.5", {}),
    ("size", "XL", {}),
    ("classified", "2026-13-01", {}), ("classified", "2026-1-1", {}),
    ("touches", "code", {}),
    ("blocks", "C-3", {"owner": "C-3"}), ("blocks", "A-1, A-1", {}), ("blocks", "-X", {}),
    ("blocks", "A-1,", {}), ("blocks", "a b", {}),
    ("wait", "resolved later", {}), ("group", "resolved later", {}),
    ("phase", "build", {}), ("phase", "ship", {"phases": PHASES}), ("phase", "build", {"phases": ["a", "a"]}),
    ("unknown", "x", {}),
]


class CardfieldsTest(unittest.TestCase):
    def test_check_each_field_valid_and_invalid(self) -> None:
        for key, value, options in VALID:
            with self.subTest(valid=key, value=value):
                expected = ", ".join(cardfields.split_list(value)) if key in ("files", "blocks") else value
                self.assertEqual(check(key, value, **options), expected)
        for key, value, options in INVALID:
            with self.subTest(invalid=key, value=value):
                with self.assertRaises(FieldError) as raised:
                    check(key, value, **options)
                self.assertIn(key, str(raised.exception))

    def test_wait_group_blocks_refuse_separator_and_control(self) -> None:
        cases = [
            ("wait", "a · b"), ("wait", "a\x07b"), ("wait", "a\nb"),
            ("group", "a · b"), ("group", "a\x07b"),
            ("blocks", "A-1 · B-2"), ("blocks", "A-\x071"),
        ]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                with self.assertRaises(FieldError) as raised:
                    check(key, value, owner="C-3")
                self.assertIn(key, str(raised.exception))
        self.assertEqual(check("wait", "human"), "human")

    def test_sev_values(self) -> None:
        self.assertEqual(cardfields.SEVERITIES, ("blocker", "high", "med", "low", "info"))
        self.assertEqual(cardfields.FOLLOWUP_SEVERITIES, ("high", "med"))
        for sev in cardfields.SEVERITIES:
            self.assertEqual(check("sev", sev), sev)
        with self.assertRaises(FieldError):
            check("sev", "critical")

    def test_phase_requires_configured_list(self) -> None:
        self.assertEqual(check("phase", "design", phases=PHASES), "design")
        with self.assertRaisesRegex(FieldError, "no phases in masflow.config.json"):
            check("phase", "design")
        with self.assertRaisesRegex(FieldError, "not one of"):
            check("phase", "ship", phases=PHASES)
        with self.assertRaisesRegex(FieldError, "repeated"):
            check("phase", "a", phases=["a", "a"])

    def test_phases_problems(self) -> None:
        self.assertEqual(cardfields.phases_problems(PHASES), [])
        bad = [
            "x", [], [1], [""], [" a"], ["a,b"], ["a · b"], ["a\nb"], ["resolved"], ["a", "a"],
        ]
        for value in bad:
            with self.subTest(value=value):
                self.assertTrue(cardfields.phases_problems(value))
        self.assertEqual(len(cardfields.phases_problems(["a", "a"])), 1)

    def test_closing_word_matches_hygiene_words(self) -> None:
        for word in ("resolved", "absorbed", "duplicate", "resuelto", "absorbida", "duplicado"):
            with self.subTest(word=word):
                self.assertEqual(cardfields.closing_word(f"it is {word.upper()} now"), word)
                with self.assertRaises(FieldError):
                    check("wait", f"{word} soon")
                with self.assertRaises(FieldError):
                    check("group", word)
                with self.assertRaises(FieldError):
                    check("phase", word, phases=[word])
        self.assertIsNone(cardfields.closing_word("unresolved issues"))
        self.assertIsNone(cardfields.closing_word("plain text"))

    def test_done_marker_quotes_text(self) -> None:
        self.assertEqual(cardfields.done_marker("a\n  RESOLVED in review  \nb"), "RESOLVED in review")
        self.assertEqual(cardfields.done_marker("x\nFalta mover a Done"), "Falta mover a Done")
        self.assertEqual(cardfields.done_marker("Move to done please"), "Move to done please")
        self.assertEqual(cardfields.done_marker("hecho en abcdef0"), "hecho en abcdef0")
        self.assertEqual(cardfields.done_marker("done: 0123abc"), "done: 0123abc")
        self.assertIsNone(cardfields.done_marker("abcdef0 alone"))
        self.assertIsNone(cardfields.done_marker("done without hash"))
        self.assertIsNone(cardfields.done_marker("nothing here"))
        self.assertEqual(len(cardfields.done_marker("resolved " + "x" * 500) or ""), 200)

    def test_new_fields_parse_into_fields_unknown_keys_stay_extra(self) -> None:
        text = "---\nid: A-1\ntitle: T\nstatus: ready\nsev: med\nfoo: bar\n---\n"
        card = cardstore.parse_card(text)
        self.assertEqual(card.fields["sev"], "med")
        self.assertEqual(card.extra, {"foo": "bar"})
        self.assertTrue(set(cardfields.CLASSIFIER_FIELDS) <= set(cardstore.FIELDS))
        self.assertEqual(boardrender.FIELD_ORDER, cardstore.FIELDS)
        self.assertEqual(len(cardstore.FIELDS), 19)

    def test_render_card_shows_classifier_fields(self) -> None:
        card = {"id": "A-1", "title": "T", "status": "ready",
                "fields": {"sev": "high", "files": "a.py, b.py"}, "body": ""}
        head = boardrender.render_card(card)
        self.assertIn("sev: high", head)
        self.assertIn("files: a.py, b.py", head)


if __name__ == "__main__":
    unittest.main()
