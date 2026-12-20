"""End-to-end `masflow.py map-split` runs in a temporary workspace (METHOD-MAP-SPLIT slice 5)."""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

import areafiles
import masflow
from tests.test_area_docs import FIRST_TEXT_LINE, MARKER
from tests.test_pipeline import CliCase

SCRIPT = Path(masflow.__file__).resolve()


def fixture_text(level: int = 3, accents: bool = False) -> str:
    heads = ["Alpha", "Beta", "Gamma"]
    if accents:
        heads[0] = "Caf\u00e9 \u202e hidden"
    parts = ["# Map\n\nIntro line.\n"]
    for head in heads:
        parts.append(f"\n{'#' * level} {head}\n\n" + "Body line of the section.\n" * 20)
    return "".join(parts)


class MapSplitE2ETest(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.state_dir = self.root / ".masflow"
        self.assertIn("story: null", self.handoff())
        self.assertIn("status: idle", self.handoff())

    def write_doc(self, name: str, text: str) -> Path:
        path = self.state_dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def run_split(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SCRIPT), "--workspace", str(self.root), "map-split", *args],
                              capture_output=True, check=False)

    def snapshot(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.state_dir)): p.read_bytes() if p.is_file() else b""
                for p in sorted(self.state_dir.rglob("*"))}

    def filled_plan(self, name: str) -> Path:
        done = self.run_split(name)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        plan = Path(self.tmp.name) / "plan.txt"
        plan.write_text(done.stdout.decode("ascii").replace("covers: []", "covers: [app:README.md]"), encoding="utf-8")
        return plan

    def test_apply_functional_map_then_areas_are_clean(self) -> None:
        original = fixture_text().encode("utf-8")
        self.write_doc("functional_map.md", original.decode("utf-8"))
        plan = self.filled_plan("functional_map.md")
        done = self.run_split("functional_map.md", "--plan", str(plan), "--apply")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        archives = list((self.state_dir / "areas_archive").glob("functional_map.original-*.md"))
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0].read_bytes(), original)
        self.assertEqual(areafiles.inspect(self.state_dir, {"app": self.root})["problems"], [])
        lines = (self.state_dir / "functional_map.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], MARKER)
        self.assertEqual(lines[1], FIRST_TEXT_LINE)

    def test_second_apply_refused_and_unchanged(self) -> None:
        self.write_doc("functional_map.md", fixture_text())
        plan = self.filled_plan("functional_map.md")
        self.assertEqual(self.run_split("functional_map.md", "--plan", str(plan), "--apply").returncode, 0)
        before = self.snapshot()
        again = self.run_split("functional_map.md", "--plan", str(plan), "--apply")
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(self.snapshot(), before)

    def test_core_architecture_apply_refused_draft_works(self) -> None:
        self.write_doc("core_architecture.md", fixture_text(level=4))
        plan = self.filled_plan("core_architecture.md")
        before = self.snapshot()
        done = self.run_split("core_architecture.md", "--plan", str(plan), "--apply")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("docs/area-files.md", done.stdout.decode("ascii"))
        self.assertEqual(self.snapshot(), before)

    def test_apply_output_is_ascii(self) -> None:
        self.write_doc("functional_map.md", fixture_text(accents=True))
        plan = self.filled_plan("functional_map.md")
        done = self.run_split("functional_map.md", "--plan", str(plan), "--apply")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(done.stdout.isascii())
        self.assertTrue(done.stderr.isascii())


if __name__ == "__main__":
    unittest.main()
