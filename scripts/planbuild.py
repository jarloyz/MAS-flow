"""
MAS-Flow built live handoff: the text a sealed plan becomes when it is promoted, and the re-parse that proves it.

Pure text. No file, lock, git or network. The plan text is data: nothing from it becomes a key name, a path or a command,
and no sealed section is reformatted (the sections are copied byte for byte).
"""
from __future__ import annotations

import hashlib
import re

import planlane
import state

IDENTITY_KEYS = ("story", "title", "capability", "track")
LIVE_STATUS = "in_progress"
NEXT_TASK = "Start the first slice of the promoted plan"
SECTION_ORDER = ("1", "2", "3", "4", "5")
SEALED_SECTIONS = ("1", "2", "3", "5")
SPEC_NAME = re.compile(r"slice-(.+)\.md")


def _front_lines(text: str) -> dict[str, str]:
    """{key: the last line that writes it} of a front matter block, in the way `state.split_front_matter` reads keys."""
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}
    found: dict[str, str] = {}
    for line in text[4:end].splitlines():
        if line.strip() and not line.lstrip().startswith("#") and ":" in line:
            found[line.split(":", 1)[0].strip()] = line
    return found


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _template_log_head(section: str) -> str:
    """The heading and the italic line of the template's Execution Log."""
    return "".join(section.splitlines(keepends=True)[:2])


def build_handoff(snap, sealed, template: str, handoff_keys: list[str], today: str) -> str:
    """The live handoff of a sealed plan: tool-owned front matter, the sealed sections 1, 2, 3 and 5, a fresh section 4."""
    prepared = _front_lines(snap.handoff)
    base = _front_lines(template)
    _, body = state.split_front_matter(snap.handoff)
    parts = state.sections(body)
    rows = state.slice_rows(parts.get("3", ""))
    if not rows or not rows[0].get("#"):
        raise ValueError("the plan has no slice table row")
    tool = {"phase": "4", "status": LIVE_STATUS, "current_slice": rows[0]["#"], "next_agent": "masflow",
            "next_task": state.yaml_scalar(NEXT_TASK), "updated_by": "masflow", "updated_at": today}
    lines = []
    for key in handoff_keys:
        if key in IDENTITY_KEYS:
            lines.append(prepared.get(key, f"{key}: null"))
        elif key in tool:
            lines.append(f"{key}: {tool[key]}")
        else:
            lines.append(base.get(key, f"{key}: null"))
    lines.append(prepared.get("closes", "closes: null"))
    _, template_body = state.split_front_matter(template)
    first = state.HEADING.search(template_body)
    preamble = template_body[:first.start()] if first else template_body
    head = _template_log_head(state.sections(template_body).get("4", "## 4. Execution Log\n"))
    message = f"{sealed.plan_id} promoted from the sealed plan {sealed.digest[:12]}"
    log = state.log_line(today, "masflow:plan_promote", "success", message, state.DEFAULT_BUDGETS["log_line_chars"])
    return ("---\n" + "\n".join(lines) + "\n---\n" + preamble + parts.get("1", "") + parts.get("2", "")
            + parts.get("3", "") + head + log + "\n\n" + parts.get("5", ""))


def _spec_problems(specs: dict[str, str], plan_files: dict) -> list[str]:
    sealed_names = {key[len("slices/"):] for key in plan_files if str(key).startswith("slices/")}
    found = []
    for name in sorted(specs):
        match = SPEC_NAME.fullmatch(name)
        if match is None or state.SLICE_ID.fullmatch(match.group(1)) is None:
            found.append(f"spec name {name!r} is outside the slice id pattern")
        if name not in sealed_names:
            found.append(f"spec {name!r} is not a sealed spec")
        elif _sha(specs[name]) != plan_files.get(f"slices/{name}"):
            found.append(f"spec {name!r} differs from the sealed digest")
    found += [f"sealed spec {name!r} is missing" for name in sorted(sealed_names - set(specs))]
    return found


def live_problems(text: str, specs: dict[str, str], handoff_keys: list[str], sealed) -> list[str]:
    """Re-parse the built text against the seal; empty means it may be installed."""
    problems = planlane.handoff_problems(text, handoff_keys, status=LIVE_STATUS)
    meta, body = state.split_front_matter(text)
    parts = state.sections(body)
    numbers = [match.group(1) for match in state.HEADING.finditer(body)]
    if numbers != list(SECTION_ORDER):
        problems.append(f"sections must be ## 1. to ## 5. in order, got {numbers}")
    fingerprint = sealed.fingerprint if isinstance(sealed.fingerprint, dict) else {}
    plan_files = fingerprint.get("plan_files")
    if not isinstance(plan_files, dict):
        return problems + ["the seal has no plan_files"]
    for number in SEALED_SECTIONS:
        if _sha(parts.get(number, "")) != plan_files.get(f"handoff#{number}"):
            problems.append(f"section {number} differs from the sealed digest")
    if planlane.identity_digest(meta) != plan_files.get("handoff#meta"):
        problems.append("front matter identity differs from the sealed handoff#meta")
    slices = fingerprint.get("slices")
    current = meta.get("current_slice")
    if (not isinstance(current, str) or state.SLICE_ID.fullmatch(current) is None
            or not isinstance(slices, dict) or current not in slices):
        problems.append("current_slice is not a sealed slice id")
    return problems + _spec_problems(specs, plan_files)
