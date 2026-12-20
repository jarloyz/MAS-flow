"""Read-only model of a map split: outline a state document into sections, draft and parse a split plan, lay out the index and the areas, prove they rebuild the document and report a dry run. Nothing here writes."""
from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Collection, NamedTuple

import areafiles
import areaglobs
import gitops
import statebudget

PLAN_HEADER = "masflow-map-split v1"
PLAN_CAP = 262144
LEVELS = (2, 3, 4)
MAX_PROBLEMS = 200
_HEADING = re.compile(r"(#{1,6}) (.*)")
_ITEM = re.compile(r"([0-9]{1,7})(?:-([0-9]{1,7}))?")
_SHA = re.compile(r"[0-9a-f]{64}")
_TEXT_MAX = 200
_KEY_SHOWN = 40
_HEADING_SHOWN = 120
_SLUG_SOURCE = 200
_SLUG_MAX = 40


class MapSplitError(ValueError):
    """A document, plan or budget block the split refuses; `problems` holds every reason, none of them quoting a value."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems[:3]))


class _Problems:
    """Reasons collected at once, capped so a hostile input cannot make the report unbounded."""

    def __init__(self) -> None:
        self.items: list[str] = []
        self.extra = 0

    def add(self, reason: str) -> None:
        if len(self.items) < MAX_PROBLEMS:
            self.items.append(reason)
        else:
            self.extra += 1

    def result(self) -> list[str]:
        return self.items + ([f"{self.extra} more problems not listed"] if self.extra else [])

    def __bool__(self) -> bool:
        return bool(self.items)


class Section(NamedTuple):
    ordinal: int
    level: int
    heading: str
    start: int
    end: int
    bytes: int


class Outline(NamedTuple):
    document: str
    sha256: str
    level: int
    lines: tuple[str, ...]
    sections: tuple[Section, ...]
    index_spans: tuple[tuple[int, int], ...]
    headings: tuple[tuple[int, int, str], ...]


class PlanArea(NamedTuple):
    name: str
    text: str
    covers: tuple[str, ...]
    ranges: tuple[tuple[int, int], ...]
    line: int
    sections_line: int


class Plan(NamedTuple):
    document: str
    sha256: str
    level: int
    areas: tuple[PlanArea, ...]
    where: dict


class AreaFile(NamedTuple):
    name: str
    text: str
    covers: tuple[str, ...]
    description: str
    pieces: tuple[tuple[int, str], ...]


class Layout(NamedTuple):
    index_text: str
    areas: tuple[AreaFile, ...]
    report: dict
    index_pieces: tuple[tuple[int, str], ...]


class Prepared(NamedTuple):
    raw: bytes
    identity: tuple[int, int]
    outline: Outline
    plan: Plan
    layout: Layout
    status: str


def _reason(exc: Exception) -> str:
    text = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
    return statebudget.printable(text)[:_HEADING_SHOWN]


def split_budgets(config: dict) -> dict:
    """The index and area budgets and `strict` from `config["state_budgets"]`, defaults when absent."""
    problems = statebudget.config_problems(config)
    if problems:
        raise MapSplitError(problems)
    block = config.get("state_budgets", {})
    return {
        "index": block.get("index", statebudget.SPLIT_BUDGETS["index"]),
        "area": block.get("area", statebudget.SPLIT_BUDGETS["area"]),
        "strict": bool(block.get("strict", False)),
    }


def read_document(state_dir: Path, name: str) -> tuple[bytes, tuple[int, int]]:
    """(bytes, (st_dev, st_ino)) of an unsplit state document, or MapSplitError when it cannot be split safely."""
    if name not in areafiles.DOCUMENTS:
        raise MapSplitError(["document: not one of the split documents"])
    path = Path(state_dir) / name
    try:
        before = os.lstat(path)
        size, raw = statebudget.read_capped(path, statebudget.READ_CAP)
        after = os.lstat(path)
    except (OSError, ValueError) as exc:
        raise MapSplitError([f"{name}: {_reason(exc)}"]) from None
    identity = (after.st_dev, after.st_ino)
    if (before.st_dev, before.st_ino) != identity:
        raise MapSplitError([f"{name}: changed while it was read"])
    if size > statebudget.READ_CAP:
        raise MapSplitError([f"{name}: over the read cap of {statebudget.READ_CAP} bytes"])
    if not raw:
        raise MapSplitError([f"{name}: empty"])
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise MapSplitError([f"{name}: not valid UTF-8"]) from None
    if not text.endswith("\n"):
        raise MapSplitError([f"{name}: no newline at the end of the last line; append one and run the draft again"])
    if areafiles.outside_fences(text)[1]:
        raise MapSplitError([f"{name}: a code fence is never closed"])
    reason = areafiles.unsplit_reason(text)
    if reason:
        raise MapSplitError([f"{name}: {reason}"])
    return raw, identity


def outline(raw: bytes, name: str, level: int | None = None) -> Outline:
    """The sections of a document at `level` (default: the shallowest of LEVELS with 2 or more headings) and the index text between them."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise MapSplitError([f"{name}: not valid UTF-8"]) from None
    if not text.endswith("\n"):
        raise MapSplitError([f"{name}: no newline at the end of the last line; append one and run the draft again"])
    lines = text.split("\n")[:-1]
    headings: list[tuple[int, int, str]] = []
    for number, line in areafiles.outside_fences(text)[0]:
        match = _HEADING.fullmatch(line)
        if match:
            headings.append((number, len(match.group(1)), match.group(2)))
    counts = Counter(level_ for _, level_, _ in headings)
    if level is None:
        level = next((candidate for candidate in LEVELS if counts[candidate] >= 2), None)
        if level is None:
            raise MapSplitError([f"{name}: no heading level of {', '.join(map(str, LEVELS))} has 2 or more sections"])
    elif level not in LEVELS:
        raise MapSplitError([f"level: not one of {', '.join(map(str, LEVELS))}"])
    elif counts[level] < 1:
        raise MapSplitError([f"{name}: no section at level {level}"])
    prefix = [0]
    for line in lines:
        prefix.append(prefix[-1] + len(line.encode("utf-8")) + 1)
    total = len(lines)
    boundaries = [number for number, depth, _ in headings if depth <= level]
    following = dict(zip(boundaries, boundaries[1:]))
    sections: list[Section] = []
    for number, depth, heading in headings:
        if depth != level:
            continue
        end = following[number] - 1 if number in following else total
        sections.append(Section(len(sections) + 1, level, heading, number, end, prefix[end] - prefix[number - 1]))
    spans: list[tuple[int, int]] = []
    last = 0
    for section in sections:
        if section.start > last + 1:
            spans.append((last + 1, section.start - 1))
        last = section.end
    if last < total:
        spans.append((last + 1, total))
    return Outline(name, hashlib.sha256(raw).hexdigest(), level, tuple(lines), tuple(sections), tuple(spans), tuple(headings))


def _shown(heading: str) -> str:
    return ascii(heading)[1:-1][:_HEADING_SHOWN]


def _slug(heading: str) -> str:
    folded = unicodedata.normalize("NFKD", heading[:_SLUG_SOURCE]).encode("ascii", "ignore").decode("ascii").lower()
    return "-".join(re.findall(r"[a-z0-9]+", folded))[:_SLUG_MAX].strip("-") or "part"


def _ranges_text(ordinals: list[int]) -> str:
    pieces: list[str] = []
    start = previous = ordinals[0]
    for ordinal in ordinals[1:] + [0]:
        if ordinal == previous + 1:
            previous = ordinal
            continue
        pieces.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = ordinal
    return ", ".join(pieces)


def _default_areas(out: Outline, budget: int) -> list[tuple[str, list[int]]]:
    lows = [item for item in out.headings if item[1] < out.level]
    packs: list[dict] = []
    cursor = -1
    for section in out.sections:
        while cursor + 1 < len(lows) and lows[cursor + 1][0] < section.start:
            cursor += 1
        group = lows[cursor] if cursor >= 0 else None
        key = group[0] if group else None
        last = packs[-1] if packs else None
        if last is not None and last["key"] == key and last["bytes"] + section.bytes <= budget:
            last["ordinals"].append(section.ordinal)
            last["bytes"] += section.bytes
        else:
            packs.append({"key": key, "slug": _slug(group[2]) if group else "part", "ordinals": [section.ordinal], "bytes": section.bytes})
    counts = Counter(pack["slug"] for pack in packs)
    seen: Counter = Counter()
    used: set[str] = set()
    result: list[tuple[str, list[int]]] = []
    for pack in packs:
        slug = pack["slug"]
        seen[slug] += 1
        name = slug if counts[slug] == 1 else f"{slug}-{seen[slug]:02d}"
        extra = 1
        while name in used:
            extra += 1
            name = f"{slug}-x{extra}"
        used.add(name)
        result.append((name, pack["ordinals"]))
    return result


def draft(out: Outline, budgets: dict) -> str:
    """An ASCII plan to fill in: the sections and index spans as comments, default areas with empty covers."""
    lines = [
        PLAN_HEADER,
        f"document: {out.document}",
        f"sha256: {out.sha256}",
        f"level: {out.level}",
        "# Fill every covers line: covers: [<project>:<glob>, ...]. Each section goes in exactly one area.",
        "# Sections: s<ordinal> L<first line> <bytes> B <heading>",
    ]
    lines += [f"# s{s.ordinal} L{s.start} {s.bytes} B {_shown(s.heading)}" for s in out.sections]
    prefix = [0]
    for text in out.lines:
        prefix.append(prefix[-1] + len(text.encode("utf-8")) + 1)
    lines += [f"# index L{a}-L{b} {prefix[b] - prefix[a - 1]} B" for a, b in out.index_spans]
    areas = _default_areas(out, budgets["area"])
    if len(areas) > areafiles.MAX_AREAS:
        lines.append(f"# NOTE: {len(areas)} default areas, more than the limit of {areafiles.MAX_AREAS}; merge some before using this plan")
    for name, ordinals in areas:
        lines += ["", f"area: {name}", "covers: []", f"sections: {_ranges_text(ordinals)}"]
    return "\n".join(lines) + "\n"


def read_plan(path: Path) -> bytes:
    """The bytes of a regular UTF-8 plan file up to PLAN_CAP; never follows a link or opens a FIFO."""
    try:
        size, raw = statebudget.read_capped(path, PLAN_CAP + 1)
    except (OSError, ValueError) as exc:
        raise MapSplitError([f"plan file: {_reason(exc)}"]) from None
    if size > PLAN_CAP:
        raise MapSplitError([f"plan file: over the cap of {PLAN_CAP} bytes"])
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        raise MapSplitError(["plan file: not valid UTF-8"]) from None
    return raw


def _scrub(reason: str) -> str:
    return reason.partition(": '")[0]


def _covers(value: str, projects: Collection[str], number: int, problems: _Problems) -> tuple[str, ...]:
    entries, reasons = areafiles.parse_header(f"---\ncovers: {value}\n---\n")
    ok = not reasons
    for reason in reasons:
        problems.add(f"line {number}: covers: {_scrub(reason)}")
    for entry in entries:
        try:
            areaglobs.parse(entry, projects)
        except areaglobs.GlobError as exc:
            ok = False
            problems.add(f"line {number}: covers: <entry>: {str(exc).replace(entry, '<entry>') if entry else str(exc)}")
    return tuple(entries) if ok else ()


def _sections(value: str, number: int, problems: _Problems) -> tuple[tuple[int, int], ...]:
    ranges: list[tuple[int, int]] = []
    if not value:
        problems.add(f"line {number}: sections: empty")
    for position, item in enumerate(value.split(",") if value else [], 1):
        match = _ITEM.fullmatch(item.strip(" "))
        low, high = (int(match.group(1)), int(match.group(2) or match.group(1))) if match else (0, 0)
        if low < 1 or low > high:
            problems.add(f"line {number}: sections: item {position} is not N or N-M with 1 <= N <= M")
        else:
            ranges.append((low, high))
    return tuple(ranges)


def _parse(raw: bytes, projects: Collection[str]) -> tuple[Plan | None, _Problems]:
    problems = _Problems()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        problems.add("plan: not valid UTF-8")
        return None, problems
    if len(raw) > PLAN_CAP:
        problems.add(f"plan: over the cap of {PLAN_CAP} bytes")
        return None, problems
    lines = text.split("\n")
    if lines[0].removesuffix("\r") != PLAN_HEADER:
        problems.add("line 1: header: the first line is not the plan header")
        return None, problems
    top: dict[str, str] = {}
    where: dict[str, int] = {}
    blocks: list[dict] = []
    names: set[str] = set()
    for number, source in enumerate(lines[1:], 2):
        line = source.removesuffix("\r")
        if not line.strip() or line.strip(" ").startswith("#"):
            continue
        key, colon, value = line.partition(":")
        value = value.strip(" ")
        if not colon:
            problems.add(f"line {number}: not a 'key: value' line")
        elif key in ("document", "sha256", "level"):
            if key in top:
                problems.add(f"line {number}: {key}: repeated")
            elif blocks:
                problems.add(f"line {number}: {key}: must come before the first area")
            else:
                top[key], where[key] = value, number
        elif key == "area":
            name, separator, description = value.partition(" -- ")
            name, description = name.strip(" "), description.strip(" ")
            block = {"name": name, "text": description, "line": number, "covers": None, "ranges": None, "sections_line": number}
            if not areafiles.valid_area_name(name):
                problems.add(f"line {number}: area: not a valid area name")
            elif name in names:
                problems.add(f"line {number}: area: name repeated")
            names.add(name)
            if separator:
                if not description:
                    problems.add(f"line {number}: area: text is empty")
                elif statebudget.printable(description) != description or "`" in description:
                    problems.add(f"line {number}: area: text has a backtick, a control or format character")
                elif len(description) > _TEXT_MAX:
                    problems.add(f"line {number}: area: text is longer than {_TEXT_MAX} characters")
            blocks.append(block)
            if len(blocks) == areafiles.MAX_AREAS + 1:
                problems.add(f"line {number}: area: more than {areafiles.MAX_AREAS} areas")
        elif key in ("covers", "sections"):
            if not blocks:
                problems.add(f"line {number}: {key}: outside an area block")
            elif blocks[-1]["covers" if key == "covers" else "ranges"] is not None:
                problems.add(f"line {number}: {key}: repeated in the area")
            elif key == "covers":
                blocks[-1]["covers"] = _covers(value, projects, number, problems)
            else:
                blocks[-1]["ranges"] = _sections(value, number, problems)
                blocks[-1]["sections_line"] = number
        else:
            problems.add(f"line {number}: unknown key '{ascii(key)[1:-1][:_KEY_SHOWN]}'")
    document, sha, level = top.get("document", ""), top.get("sha256", ""), top.get("level", "")
    for key in ("document", "sha256", "level"):
        if key not in top:
            problems.add(f"line 1: {key}: missing")
    if "document" in top and document not in areafiles.DOCUMENTS:
        problems.add(f"line {where['document']}: document: not one of the split documents")
    if "sha256" in top and not _SHA.fullmatch(sha):
        problems.add(f"line {where['sha256']}: sha256: not 64 lowercase hex digits")
    if "level" in top and level not in tuple(map(str, LEVELS)):
        problems.add(f"line {where['level']}: level: not one of {', '.join(map(str, LEVELS))}")
    if not blocks:
        problems.add("line 1: area: no area block")
    areas: list[PlanArea] = []
    for block in blocks:
        if block["covers"] is None:
            problems.add(f"line {block['line']}: covers: missing")
        if block["ranges"] is None:
            problems.add(f"line {block['line']}: sections: missing")
        areas.append(PlanArea(block["name"], block["text"], block["covers"] or (), block["ranges"] or (), block["line"], block["sections_line"]))
    return Plan(document, sha, int(level) if level in tuple(map(str, LEVELS)) else 0, tuple(areas), where), problems


def parse_plan(raw: bytes, projects: Collection[str]) -> Plan:
    """The plan in `raw`, or MapSplitError with every reason, none quoting a value of the plan."""
    plan, problems = _parse(raw, projects)
    if problems or plan is None:
        raise MapSplitError(problems.result())
    return plan


def _label(plan: Plan, index: int) -> str:
    name = plan.areas[index].name
    return name if areafiles.valid_area_name(name) else f"area #{index + 1}"


def _listed(ranges: list[tuple[int, int]]) -> tuple[list[int], int]:
    shown: list[int] = []
    left = 0
    for low, high in ranges:
        for ordinal in range(low, min(high, low + areafiles.MAX_LISTED) + 1):
            if len(shown) < areafiles.MAX_LISTED:
                shown.append(ordinal)
        left += high - low + 1
    return shown, left - len(shown)


def _against(out: Outline, plan: Plan, problems: _Problems) -> None:
    """Compare a parsed plan with the outline: identity of the document, bounds, unassigned and doubly assigned sections."""
    for key, mine, theirs in (("document", plan.document, out.document), ("sha256", plan.sha256, out.sha256), ("level", plan.level, out.level)):
        if mine != theirs:
            problems.add(f"line {plan.where.get(key, 1)}: {key}: does not match the document being split")
    total = len(out.sections)
    spans: list[tuple[int, int, int]] = []
    for index, area in enumerate(plan.areas):
        for low, high in area.ranges:
            if high > total:
                problems.add(f"line {area.sections_line}: sections: ordinal beyond the last section ({total})")
            if low <= total:
                spans.append((low, min(high, total), index))
    spans.sort()
    reach, owner = 0, -1
    gaps: list[tuple[int, int]] = []
    doubles: list[tuple[int, int, int, int]] = []
    for low, high, index in spans:
        if low > reach + 1:
            gaps.append((reach + 1, low - 1))
        if low <= reach:
            doubles.append((low, min(high, reach), owner, index))
        if high > reach:
            reach, owner = high, index
    if reach < total:
        gaps.append((reach + 1, total))
    shown, left = _listed(gaps)
    for ordinal in shown:
        problems.add(f"section s{ordinal} L{out.sections[ordinal - 1].start} is in no area")
    if left:
        problems.add(f"{left} more sections in no area not listed")
    for low, high, first, second in doubles[: areafiles.MAX_LISTED]:
        shown, left = _listed([(low, high)])
        for ordinal in shown[:3]:
            problems.add(f"section s{ordinal} L{out.sections[ordinal - 1].start} is in areas {_label(plan, first)} and {_label(plan, second)}")
        if high - low + 1 > 3:
            problems.add(f"sections s{low + 3}-s{high} are also in areas {_label(plan, first)} and {_label(plan, second)}")
    if len(doubles) > areafiles.MAX_LISTED:
        problems.add(f"{len(doubles) - areafiles.MAX_LISTED} more doubly assigned ranges not listed")


def _text(lines: tuple[str, ...], first: int, last: int) -> str:
    return "\n".join(lines[first - 1:last]) + "\n"


def _area_text(covers: tuple[str, ...], pieces: tuple[tuple[int, str], ...]) -> str:
    return f"---\ncovers: [{', '.join(covers)}]\n---\n" + "".join(text for _, text in pieces)


def _area_line(stem: str, area: AreaFile) -> str:
    line = f"- area: areas/{stem}/{area.name}.md"
    return f"{line} \u2014 {area.description}" if area.description else line


def _index_text(stem: str, index_pieces: tuple[tuple[int, str], ...], areas: tuple[AreaFile, ...]) -> str:
    body = "".join(text for _, text in index_pieces)
    head = f"{areafiles.MARKER}\n{areafiles.FIRST_TEXT_LINE}\n\n"
    return head + (body + "\n" if body else "") + "".join(_area_line(stem, area) + "\n" for area in areas)


def prove(out: Outline, layout: Layout) -> bool:
    """True when the index text, the area texts and their pieces tile the document line by line and rebuild its sha256."""
    stem = Path(out.document).stem
    if layout.index_text != _index_text(stem, layout.index_pieces, layout.areas):
        return False
    if any(area.text != _area_text(area.covers, area.pieces) for area in layout.areas):
        return False
    pieces = sorted(list(layout.index_pieces) + [piece for area in layout.areas for piece in area.pieces], key=lambda piece: piece[0])
    expected = 1
    for start, text in pieces:
        if start != expected:
            return False
        expected += text.count("\n")
    if expected != len(out.lines) + 1:
        return False
    return hashlib.sha256("".join(text for _, text in pieces).encode("utf-8")).hexdigest() == out.sha256


def _report(out: Outline, layout: Layout, budgets: dict) -> dict:
    index_bytes = len(layout.index_text.encode("utf-8"))
    over: list[str] = []
    if index_bytes > budgets["index"]:
        over.append(f"index: {index_bytes} B over its budget of {budgets['index']} B")
    areas = []
    for area in layout.areas:
        size = len(area.text.encode("utf-8"))
        areas.append({"name": area.name, "sections": len(area.pieces), "bytes": size, "budget": budgets["area"]})
        if size > budgets["area"]:
            over.append(f"area {area.name}: {size} B over its budget of {budgets['area']} B")
    big = [{"ordinal": s.ordinal, "bytes": s.bytes} for s in out.sections if s.bytes > budgets["area"]]
    return {
        "index": {"bytes": index_bytes, "budget": budgets["index"]},
        "areas": areas,
        "oversize_sections": big[: areafiles.MAX_LISTED],
        "oversize_sections_total": len(big),
        "over_budget": over,
        "strict": budgets["strict"],
    }


def build(out: Outline, plan: Plan, budgets: dict) -> Layout:
    """The index and area files of a valid plan; MapSplitError when the plan does not fit the outline or the pieces do not rebuild the document."""
    problems = _Problems()
    _against(out, plan, problems)
    if problems:
        raise MapSplitError(problems.result())
    stem = Path(out.document).stem
    areas: list[AreaFile] = []
    for area in plan.areas:
        ordinals = sorted(ordinal for low, high in area.ranges for ordinal in range(low, high + 1))
        pieces = tuple((out.sections[o - 1].start, _text(out.lines, out.sections[o - 1].start, out.sections[o - 1].end)) for o in ordinals)
        areas.append(AreaFile(area.name, _area_text(area.covers, pieces), area.covers, area.text, pieces))
    for number, area in enumerate(areas, 1):
        parsed, reason = areafiles.parse_area_line(_area_line(stem, area), stem)
        if parsed != area.name:
            problems.add(f"area #{number}: its index line is refused: {reason or 'name changed'}")
    if problems:
        raise MapSplitError(problems.result())
    index_pieces = tuple((first, _text(out.lines, first, last)) for first, last in out.index_spans)
    layout = Layout(_index_text(stem, index_pieces, tuple(areas)), tuple(areas), {}, index_pieces)
    if not prove(out, layout):
        raise MapSplitError(["the pieces do not rebuild the document"])
    return layout._replace(report=_report(out, layout, budgets))


def prepare(state_dir: Path, name: str, plan_path: Path, projects: Collection[str], config: dict) -> Prepared:
    """Read the document and the plan, validate them together and build the layout; reads only."""
    budgets = split_budgets(config)
    raw, identity = read_document(state_dir, name)
    plan, problems = _parse(read_plan(plan_path), projects)
    level = plan.level if plan is not None and plan.level in LEVELS else None
    try:
        out = outline(raw, name, level)
    except MapSplitError as exc:
        raise MapSplitError(problems.result() + exc.problems) from None
    if plan is not None:
        _against(out, plan, problems)
    if problems or plan is None:
        raise MapSplitError(problems.result())
    layout = build(out, plan, budgets)
    over = layout.report["over_budget"]
    status = ("rejected" if budgets["strict"] else "warnings") if over else "success"
    return Prepared(raw, identity, out, plan, layout, status)


def dry_run(state_dir: Path, name: str, plan_path: Path, projects: Collection[str], config: dict) -> dict:
    """What a split would produce, as a result envelope; no file is written and no lock is taken."""
    try:
        prepared = prepare(state_dir, name, plan_path, projects, config)
    except MapSplitError as exc:
        return gitops.envelope("rejected", f"split plan refused: {len(exc.problems)} problem(s)", {"problems": exc.problems})
    report = prepared.layout.report
    data = {
        "document": name,
        "sha256": prepared.outline.sha256,
        "level": prepared.outline.level,
        "sections": len(prepared.outline.sections),
        "dry_run": True,
        **report,
    }
    if prepared.status == "rejected":
        data["problems"] = list(report["over_budget"])
    summary = f"dry run: {name} would split into {len(prepared.layout.areas)} area(s)"
    if report["over_budget"]:
        summary += f", {len(report['over_budget'])} over budget"
    return gitops.envelope(prepared.status, summary, data, f"map split dry run {name}: {len(prepared.layout.areas)} areas")
