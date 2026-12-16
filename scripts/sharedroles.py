"""Role marking of the shared protocol (agents/core/_shared.md), no I/O.

Grammar (a marker is a whole line; the text is split on "\\n" only):
- The title (first line) and the text before the first section are for everyone.
- Every `### ` heading is followed, on the next line, by `<!-- @all -->` or `<!-- @agents -->`.
- Inside an `all` section a block `<!-- @begin agents -->` ... `<!-- @end -->` is for agents only.

`problems` lists every violation, each naming its section; `select` renders the text for an
audience (`agents` keeps everything, `orchestrator` drops the `agents` sections and blocks) and
refuses to run on a text with any problem.
"""
from __future__ import annotations

import re

AUDIENCES = ("agents", "orchestrator")
SECTION_AUDIENCES = ("all", "agents")
BEFORE = "before the first section"
_BEGIN = "<!-- @begin agents -->"
_END = "<!-- @end -->"
_SECTION = {f"<!-- @{audience} -->": audience for audience in SECTION_AUDIENCES}
_HEADING = "### "
_HEADING_LIMIT = 80
_WORD_MARKER = re.compile(r"<!-- @([A-Za-z0-9_-]+) -->")


def _printable(text: str) -> str:
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)


def _where(heading: str | None) -> str:
    if heading is None:
        return BEFORE
    return f"section «{_printable(heading[:_HEADING_LIMIT])}»"


def _unknown_audience(line: str) -> str | None:
    match = _WORD_MARKER.match(line)
    return match.group(1) if match else None


def _parse(text: str) -> tuple[list[str], list[list]]:
    """Return (problems, entries); an entry is [line, kind, drop_for_orchestrator]."""
    problems: list[str] = []
    entries: list[list] = []
    heading_entry: list | None = None
    lines = text.split("\n")
    heading: str | None = None
    audience: str | None = None
    in_fence = False
    fence_heading: str | None = None
    block_open = False
    block_lines = 0
    expect_marker = False
    has_section = False

    def problem(message: str, where: str | None = None) -> None:
        problems.append(f"{where or _where(heading)}: {message}")

    def close_block(at_heading: str | None) -> None:
        nonlocal block_open
        if block_open:
            problem("block not closed before the next heading or the end", _where(at_heading))
            block_open = False

    for number, line in enumerate(lines):
        kind = "text"
        if number == 0:
            entries.append([line, "text", False])
            continue
        stripped = line.lstrip()
        if stripped.startswith("```"):
            if expect_marker:
                problem("missing section marker after the heading")
                expect_marker = False
            in_fence = not in_fence
            fence_heading = heading
            if block_open:
                block_lines += 1
            entries.append([line, "text", audience == "agents" or block_open])
            continue
        if in_fence:
            if "<!-- @" in line:
                problem("marker inside a code fence")
            if block_open and line.strip():
                block_lines += 1
            entries.append([line, "text", audience == "agents" or block_open])
            continue
        if line.startswith(_HEADING):
            close_block(heading)
            if expect_marker:
                problem("missing section marker after the heading")
            heading = line[len(_HEADING):]
            audience = None
            expect_marker = True
            has_section = True
            heading_entry = [line, "heading", False]
            entries.append(heading_entry)
            continue
        if stripped.startswith("#"):
            problem(f"heading not written as «{_HEADING}» at column 0: {_printable(line[:_HEADING_LIMIT])!r}")
            if expect_marker:
                problem("missing section marker after the heading")
                expect_marker = False
            entries.append([line, "text", audience == "agents" or block_open])
            continue
        if line in _SECTION:
            if not expect_marker:
                problem(f"section marker «{line}» not right after a heading")
            else:
                audience = _SECTION[line]
                if heading_entry is not None:
                    heading_entry[2] = audience == "agents"
            expect_marker = False
            entries.append([line, "marker", False])
            continue
        if line == _BEGIN or line == _END:
            if expect_marker:
                problem("missing section marker after the heading")
                expect_marker = False
            if heading is None:
                problem(f"block marker «{line}» outside any section")
            elif audience == "agents":
                problem(f"block marker «{line}» in an agents section")
            elif line == _BEGIN:
                if block_open:
                    problem("block nested in another block")
                else:
                    block_open, block_lines = True, 0
            elif not block_open:
                problem("block closed without a start")
            else:
                if block_lines == 0:
                    problem("empty block")
                block_open = False
            entries.append([line, "marker", False])
            continue
        if line.startswith("<!--"):
            word = _unknown_audience(line)
            if expect_marker and word is not None:
                problem(f"unknown audience «{_printable(word)}»")
                expect_marker = False
            else:
                if expect_marker:
                    problem("missing section marker after the heading")
                    expect_marker = False
                problem(f"comment line that is not a valid marker here: {_printable(line[:_HEADING_LIMIT])!r}")
            entries.append([line, "text", audience == "agents" or block_open])
            continue
        if "<!-- @" in line:
            problem("marker inside another line")
        if expect_marker:
            problem("missing section marker after the heading")
            expect_marker = False
        if block_open and line.strip():
            block_lines += 1
        entries.append([line, kind, audience == "agents" or block_open])

    if in_fence:
        problem("code fence not closed", _where(fence_heading if fence_heading is not None else heading))
    if expect_marker:
        problem("missing section marker after the heading")
    close_block(heading)
    if not has_section:
        problems.append("no section in the text")
    return problems, entries


def problems(text: str) -> list[str]:
    """Every marking problem of the text, each naming its section; an empty list means valid."""
    return _parse(text)[0]


def select(text: str, audience: str) -> str:
    """Render the text for `audience`: marker lines are removed, the rest is kept byte for byte.

    `orchestrator` also drops the `agents` sections and blocks. Raises ValueError on an unknown
    audience or any marking problem.
    """
    if audience not in AUDIENCES:
        raise ValueError(f"unknown audience {_printable(str(audience))!r} (known: {', '.join(AUDIENCES)})")
    found, entries = _parse(text)
    if found:
        raise ValueError("; ".join(found))
    kept = []
    for line, kind, drop in entries:
        if kind == "marker" or (drop and audience == "orchestrator"):
            continue
        kept.append(line)
    return "\n".join(kept)
