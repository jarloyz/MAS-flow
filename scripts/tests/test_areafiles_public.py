"""The public names of areafiles that the map split uses are the private helpers, not copies (METHOD-MAP-SPLIT)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import areafiles  # noqa: E402

GUIDE_LINE = "This document is split: read the areas your agent rules select, or every area listed below if they select none."


class PublicHelpersTest(unittest.TestCase):
    def test_public_helpers_equal_private(self) -> None:
        self.assertIs(areafiles.outside_fences, areafiles._scan)
        self.assertIs(areafiles.parse_area_line, areafiles._parse_area_line)
        self.assertIs(areafiles.parse_header, areafiles._parse_header)
        for name, expected in (("a", True), ("a-b_9", True), ("A", False), ("a/b", False), ("x\n", False), ("x.md", False), ("", False),
                               ("a" * 64, True), ("a" * 65, False), ("\u0663", False)):
            self.assertEqual(areafiles.valid_area_name(name), expected, repr(name))

    def test_first_text_line_is_the_guide_line(self) -> None:
        self.assertEqual(areafiles.FIRST_TEXT_LINE, GUIDE_LINE)
        guide = (Path(areafiles.__file__).resolve().parents[1] / "docs" / "area-files.md").read_text(encoding="utf-8").split("\n")
        self.assertEqual(guide[27], GUIDE_LINE)

    def test_unsplit_reason_matches_read_unsplit(self) -> None:
        texts = {
            "plain": "# T\n\ntext\n",
            "index": f"{areafiles.MARKER}\n{GUIDE_LINE}\n\n- area: areas/x/a.md\n",
            "bad marker": "# T\n<!-- masflow:index v2 -->\n",
            "area lines": "# T\n- area: areas/x/a.md\n",
            "fenced area line": "# T\n```\n- area: areas/x/a.md\n```\n",
            "unclosed": "# T\n```\n- area: areas/x/a.md\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for label, text in texts.items():
                (Path(tmp) / "product_map.md").write_text(text, encoding="utf-8")
                found = areafiles.read_unsplit(Path(tmp), "product_map.md")
                self.assertEqual(areafiles.unsplit_reason(text), found.reason, label)
                self.assertEqual(found.state, "refused" if found.reason else "ok", label)


if __name__ == "__main__":
    unittest.main()
