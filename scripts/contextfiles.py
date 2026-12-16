"""Read-only selection of the state files to read for a set of changed files: index plus the areas whose covers match."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Collection, Mapping, NamedTuple, Sequence

import areafiles
import areaglobs
import gitops
import statebudget

MATCH_BUDGET = 400_000_000
MAX_PARTS = 64
_TOO_DEEP = f"more than {MAX_PARTS} path parts"
_SHOWN = 200
_Pair = tuple[str, tuple[str, ...]]


class _Target(NamedTuple):
    display: str
    target: tuple[_Pair, ...]
    given: tuple[_Pair, ...]


def _show(value: object) -> str:
    return statebudget.printable(str(value))[:_SHOWN]


def _parts(path: str) -> tuple[str, ...]:
    return tuple(part for part in path.split(os.sep) if part)


def _under(parts: tuple[str, ...], root: tuple[str, ...]) -> bool:
    return parts[: len(root)] == root


def _listed(items: list[dict]) -> list[dict]:
    return items[: areafiles.MAX_LISTED]


def _resolve(raw: str, workspace: str, roots: Mapping[str, tuple[str, ...]], blocked: Sequence[tuple[str, ...]]
             ) -> tuple[str | None, _Target | None]:
    """(refusal reason, None) or (None, the file in both forms); components are compared, never string prefixes."""
    if raw == "":
        return "empty name", None
    if "\x00" in raw:
        return "contains a NUL character", None
    if ".." in raw.split("/"):
        return "'..' segment", None
    if raw.endswith("/"):
        return "trailing slash", None
    given = os.path.normpath(os.path.join(workspace, raw))
    given_parts = _parts(given)
    if len(given_parts) > MAX_PARTS:
        return _TOO_DEEP, None
    try:
        target_parts = _parts(os.path.realpath(given))
        if len(target_parts) > MAX_PARTS:
            return _TOO_DEEP, None
        if any(target_parts == root or given_parts == root for root in roots.values()):
            return "is a project root", None
        if os.path.isdir(given):
            return "is a directory", None
        if any(_under(given_parts, b) or _under(target_parts, b) for b in blocked):
            return "is under the .main checkout", None
        prefixes = [_parts(os.path.realpath(os.sep + os.sep.join(given_parts[:k]))) for k in range(1, len(given_parts) + 1)]
    except (OSError, ValueError):
        return "cannot be resolved", None
    inside = {name: root for name, root in roots.items() if _under(target_parts, root)}
    if not inside:
        return "is outside every project", None
    target = tuple(sorted((name, target_parts[len(root):]) for name, root in inside.items()))
    given_pairs: list[_Pair] = []
    for name, root in sorted(roots.items()):
        depth = next((k for k, real in enumerate(prefixes, 1) if real == root and k < len(given_parts)), None)
        if depth is not None:
            given_pairs.append((name, given_parts[depth:]))
    longest = min(inside, key=lambda name: (-len(inside[name]), name))
    display = f"{longest}:{'/'.join(target_parts[len(inside[longest]):])}"
    return None, _Target(display, target, tuple(given_pairs) if given_pairs else target)


def _refusal(status: str, summary: str, key: str, items: list[dict]) -> dict:
    return gitops.envelope(status, summary, {key: _listed(items)})


def _document_of(line: str) -> str | None:
    for name in areafiles.DOCUMENTS:
        if line.startswith(f"{name}:") or line.startswith(f"areas/{name[:-3]}/"):
            return name
    return None


def _matched(pairs: Sequence[_Pair], areas: list[dict], cache: dict) -> set[str]:
    found: set[str] = set()
    for pair in pairs:
        project, parts = pair
        for area in areas:
            key = (pair, area["file"])
            if key not in cache:
                cache[key] = any(g.project == project and areaglobs.matches(g, parts) for g in area["covers"])
            if cache[key]:
                found.add(area["file"])
    return found


def _split_document(name: str, state: Path, report: dict, files: list[_Target], cache: dict) -> dict:
    areas = [area for area in report["areas"] if area["document"] == name]
    selected: set[str] = set()
    matched: list[str] = []
    unmatched: list[str] = []
    for item in files:
        by_target = _matched(item.target, areas, cache)
        by_given = _matched(item.given, areas, cache)
        if by_target and by_given:
            selected |= by_target | by_given
            matched.append(item.display)
        else:
            unmatched.append(item.display)
    if unmatched:
        selected = {area["file"] for area in areas}
    chosen = [area for area in areas if area["file"] in selected]
    warnings = report["warnings"]
    cut = any(re.fullmatch(rf"{re.escape(name)}: \d+ more warnings not listed", w) for w in warnings)
    stale = [a["file"] for a in areas if a["file"] not in selected
             and (cut or any(w.startswith(f"{a['file']}: ") for w in warnings))]
    index_bytes = len(report["texts"][name][0][1].encode("utf-8"))
    return {
        "document": name, "mode": "all_areas" if unmatched else "areas",
        "read": [str(state / name), *(str(state / a["file"]) for a in chosen)],
        "areas": [a["file"] for a in chosen], "matched": [_show(m) for m in matched],
        "unmatched": [_show(u) for u in unmatched], "stale": stale,
        "bytes": index_bytes + sum(a["bytes"] for a in chosen),
    }


def match_cost(pairs: Collection[_Pair], globs: Sequence[areaglobs.Glob]) -> int:
    """Units charged for matching each unique path form against each glob (characters plus the fixed work per segment)."""
    cost = 0
    for project, parts in pairs:
        chars = len("/".join(parts))
        for glob in globs:
            if glob.project == project:
                cost += len(glob.text) * chars + 4 * (len(glob.segments) + 4) * (len(parts) + 1)
            else:
                cost += 8 + len(parts)
    return cost


def run(state_dir: Path, workspace: Path, projects: Mapping[str, Path], files: Sequence[str]) -> dict:
    """Envelope: `rejected` for bad input, `needs_human` for broken state or a matching cost over the budget, else `success`."""
    state = Path(os.path.abspath(state_dir))
    roots = {name: _parts(os.path.realpath(path)) for name, path in projects.items()}
    blocked = [_parts(str(state / ".main")), _parts(os.path.realpath(state / ".main"))]
    refused: list[dict] = []
    targets: list[_Target] = []
    seen: set[tuple] = set()
    for raw in files:
        reason, item = _resolve(raw, os.path.abspath(workspace), roots, blocked)
        if item is None:
            refused.append({"file": _show(raw), "reason": reason})
        elif (item.target, item.given) not in seen:
            seen.add((item.target, item.given))
            targets.append(item)
    if not files:
        refused.append({"file": "", "reason": "no files given"})
    if refused:
        return _refusal("rejected", f"context refused: {len(refused)} bad file name(s)", "refused", refused)

    problems: list[dict] = []
    if not state.is_dir():
        problems.append({"document": None, "reason": "state directory is missing"})
        return _refusal("needs_human", "context refused: 1 state problem(s)", "problems", problems)
    report = areafiles.inspect(state, projects)
    problems += [{"document": _document_of(line), "reason": _show(line)} for line in report["problems"]]
    unsplit: dict[str, areafiles.Unsplit] = {}
    for name in areafiles.DOCUMENTS:
        if name not in report["indexes"]:
            unsplit[name] = areafiles.read_unsplit(state, name)
            if unsplit[name].state == "refused":
                problems.append({"document": name, "reason": _show(unsplit[name].reason)})
    if problems:
        return _refusal("needs_human", f"context refused: {len(problems)} state problem(s)", "problems", problems)

    unique = {pair for item in targets for pair in (*item.target, *item.given)}
    cost = match_cost(unique, [glob for area in report["areas"] for glob in area["covers"]])
    if cost > MATCH_BUDGET:
        return gitops.envelope("needs_human", "context refused: matching cost over the budget",
                               {"cost": cost, "budget": MATCH_BUDGET}, "context refused: matching cost over the budget")

    cache: dict = {}
    documents: list[dict] = []
    for name in areafiles.DOCUMENTS:
        if name in report["indexes"]:
            documents.append(_split_document(name, state, report, targets, cache))
            continue
        found = unsplit[name]
        whole = found.state == "ok"
        documents.append({"document": name, "mode": "whole" if whole else "absent",
                          "read": [str(state / name)] if whole else [], "areas": [], "matched": [], "unmatched": [],
                          "stale": [], "bytes": found.bytes if whole else 0})
    total = sum(doc["bytes"] for doc in documents)
    count = sum(len(doc["read"]) for doc in documents)
    modes = ", ".join(f"{doc['document']} {doc['mode']}" for doc in documents)
    summary = f"context: {len(targets)} file(s), {count} file(s) to read, {total} bytes ({modes})"
    data = {"files": [_show(t.display) for t in targets], "documents": documents, "bytes": total,
            "check_warnings": len(report["warnings"])}
    return gitops.envelope("success", summary, data, summary)
