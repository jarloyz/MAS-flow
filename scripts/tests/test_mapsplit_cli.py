"""CLI wiring of `map-split` (METHOD-MAP-SPLIT slice 3): draft, dry run, refusals and dispatch of --apply."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import mapsplit
import masflow
from tests.test_pipeline import CliCase

DOC = "product_map.md"
SECRET = "abc123"


def fixture_text(accents: bool = False) -> str:
    heads = ["Alpha", "Beta", "Gamma"]
    if accents:
        heads[0] = "Caf\u00e9 \u202e hidden"
    parts = ["# Map\n\nIntro line.\n"]
    for head in heads:
        parts.append(f"\n### {head}\n\n" + "Body line of the section.\n" * 20)
    return "".join(parts)


class MapSplitCliTest(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.state_dir = self.root / ".masflow"
        self.write_doc(fixture_text())

    def write_doc(self, text: str) -> None:
        (self.state_dir / DOC).write_text(text, encoding="utf-8")

    def cli(self, *args: str) -> tuple[int, str, str]:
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

    def set_config(self, change) -> None:
        path = self.root / "masflow.config.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        change(config)
        path.write_text(json.dumps(config), encoding="utf-8")

    def snapshot(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.state_dir)): p.read_bytes() if p.is_file() else b""
                for p in sorted(self.state_dir.rglob("*"))}

    def plan_file(self, text: str, name: str = "plan.txt") -> Path:
        path = Path(self.tmp.name) / name
        path.write_text(text, encoding="utf-8")
        return path

    def draft_text(self, *extra: str) -> str:
        code, out, err = self.cli("map-split", DOC, *extra)
        self.assertEqual(code, 0, out + err)
        return out

    def filled(self) -> str:
        return self.draft_text().replace("covers: []", "covers: [app:README.md]")

    def test_draft_prints_plan_and_changes_nothing(self) -> None:
        before = self.snapshot()
        out = self.draft_text()
        self.assertTrue(out.startswith(mapsplit.PLAN_HEADER), out[:80])
        self.assertIn(hashlib.sha256((self.state_dir / DOC).read_bytes()).hexdigest(), out)
        self.assertEqual(self.snapshot(), before)

    def test_draft_output_is_ascii(self) -> None:
        self.write_doc(fixture_text(accents=True))
        out = self.draft_text()
        self.assertTrue(out.encode("utf-8").isascii())
        self.assertIn("Caf", out)

    def test_invalid_plan_exits_non_zero_with_reasons(self) -> None:
        text = self.draft_text().replace("covers: []", "covers: [app:README.md]", 1)
        text = text.replace("area: ", "area: Bad Name", 1)
        text = text.replace("covers: [app:README.md]", "covers: [app:../x]", 1)
        code, out, err = self.cli("map-split", DOC, "--plan", str(self.plan_file(text)))
        self.assertNotEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["status"], "rejected")
        self.assertGreaterEqual(len(result["data"]["problems"]), 2)
        self.assertTrue(out.encode("utf-8").isascii())

    def test_unfilled_draft_as_plan_rejected(self) -> None:
        draft = self.draft_text()
        code, out, err = self.cli("map-split", DOC, "--plan", str(self.plan_file(draft)))
        self.assertNotEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(len(result["data"]["problems"]), draft.count("\narea: "))

    def test_plan_values_never_echoed(self) -> None:
        secret_plan = self.plan_file(f"SECRET={SECRET}\n" + self.filled(), "secret.txt")
        unknown_key = self.plan_file(self.filled().replace("\nlevel:", f"\nunknown: {SECRET}\nlevel:", 1), "key.txt")
        for path in (secret_plan, unknown_key):
            code, out, err = self.cli("map-split", DOC, "--plan", str(path))
            self.assertNotEqual(code, 0)
            self.assertNotIn(SECRET, out + err)

    def test_dry_run_envelope(self) -> None:
        before = self.snapshot()
        code, out, err = self.cli("map-split", DOC, "--plan", str(self.plan_file(self.filled())))
        result = json.loads(out)
        self.assertIn(result["status"], ("success", "warnings"), out)
        self.assertEqual(code, 0)
        self.assertTrue(result["data"]["dry_run"])
        self.assertEqual(result["data"]["sections"], 3)
        self.assertEqual(self.snapshot(), before)

    def test_option_conflicts_refused(self) -> None:
        before = self.snapshot()
        code, out, _ = self.cli("map-split", DOC, "--apply")
        self.assertEqual((code, json.loads(out)["status"]), (2, "rejected"))
        plan = self.plan_file(self.filled())
        code, out, _ = self.cli("map-split", DOC, "--plan", str(plan), "--level", "3")
        self.assertEqual((code, json.loads(out)["status"]), (2, "rejected"))
        self.assertEqual(self.snapshot(), before)

    def test_unknown_document_is_a_usage_error(self) -> None:
        code, _, err = self.cli("map-split", "history.md")
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", err)

    def test_apply_dispatches_to_mapsplitapply(self) -> None:
        calls: list[tuple] = []
        stub = types.ModuleType("mapsplitapply")

        def apply(*args):
            calls.append(args)
            return {"agent": "masflow", "status": "success", "summary": "stub", "data": {}, "handoff_log": "stub"}

        stub.apply = apply
        plan = self.plan_file(self.filled())
        with mock.patch.dict(sys.modules, {"mapsplitapply": stub}):
            code, out, _ = self.cli("map-split", DOC, "--plan", str(plan), "--apply")
        self.assertEqual(code, 0, out)
        ws = masflow.find_workspace(str(self.root))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], (ws.state_dir, DOC, plan, masflow.area_projects(ws), ws.config))

    def test_area_report_uses_area_projects(self) -> None:
        def change(config: dict) -> None:
            config["projects"] = [{"name": "one", "path": "."}, {"name": "two", "path": "."}, {"path": "."}]
        self.set_config(change)
        ws = masflow.find_workspace(str(self.root))
        projects = masflow.area_projects(ws)
        self.assertEqual(set(projects), {"one", "two"})
        with mock.patch("areafiles.inspect", return_value={}) as inspect:
            masflow.area_report(ws)
        inspect.assert_called_once_with(ws.state_dir, projects)

    def test_bad_state_budgets_is_error(self) -> None:
        self.set_config(lambda config: config.update(state_budgets={"area": "big"}))
        code, out, _ = self.cli("map-split", DOC)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "error")


if __name__ == "__main__":
    unittest.main()
