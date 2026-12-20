"""Docs, config template and CHANGELOG of METHOD-RELEASE-1 (slice 4)."""
from __future__ import annotations

import copy
import hashlib
import json
import unittest
from pathlib import Path

import releaseconfig

ROOT = Path(__file__).resolve().parents[2]
# sha256 of json.dumps(template, sort_keys=True) with projects[0]["release"] removed, computed from the
# template before the release block was added.
TEMPLATE_WITHOUT_RELEASE_SHA256 = "d830876ce00d11f6f6ae3a8bb32fc58997cdf3b0d5f0e90d0ef9d10c32942f81"

NEEDLES = (
    "`masflow.py release status [--json]` — built.",
    "`arrives`",
    "`at risk`",
    "does not arrive: drop",
    "`no pace`",
    "no release configured",
    "The median is the middle value, or the mean of the two middle values when the count is even.",
    "Throughput is the stories closed per week per track over the last 4 weeks",
    "Pace is per workspace and track: one state dir (one `events.jsonl`) is shared by every project of the workspace",
    "so an epic card or a compound ID (`A + B`) matches no story and is never late",
    "In this story `cadence` is descriptive: it is validated and shown, never used to compute dates.",
)


def _template() -> dict:
    return json.loads((ROOT / "templates" / "masflow.config.json").read_text(encoding="utf-8"))


class ReleaseDocsTest(unittest.TestCase):
    def test_template_release_block_is_valid(self):
        project = _template()["projects"][0]
        self.assertEqual(releaseconfig.problems(project), [])
        self.assertNotIn("capacity_hours_week", project["release"])

    def test_template_only_adds_release_block(self):
        template = copy.deepcopy(_template())
        del template["projects"][0]["release"]
        digest = hashlib.sha256(json.dumps(template, sort_keys=True).encode()).hexdigest()
        self.assertEqual(digest, TEMPLATE_WITHOUT_RELEASE_SHA256)

    def test_docs_describe_command_and_verdicts(self):
        text = (ROOT / "docs" / "releases.md").read_text(encoding="utf-8")
        for needle in NEEDLES:
            with self.subTest(needle=needle):
                self.assertEqual(text.count(needle), 1, needle)

    def test_changelog_entry(self):
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("METHOD-RELEASE-1", text)
        self.assertIn("release status", text)


if __name__ == "__main__":
    unittest.main()
