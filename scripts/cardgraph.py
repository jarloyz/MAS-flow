"""
MAS-Flow card graph: dependency edges, cycles and file overlaps between open cards.

Pure functions, no I/O. Input is a list of `{"id": str, "fields": dict[str, str]}`. Field values are stored text:
they are split on commas, stripped and emptied tokens dropped (nothing is refused here).
"""
from __future__ import annotations

import fnmatch
import posixpath
import re
from itertools import combinations

KINDS = ("after", "blocks", "closes")
STOPLIST = frozenset({"__init__", "index", "main", "mod"})

_GLOB = re.compile(r"[*?\[]")
_ACRONYM = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")


def _tokens(value: object) -> list[str]:
    if not isinstance(value, str):
        return []
    return [token.strip() for token in value.split(",") if token.strip()]


def edges(cards: list[dict]) -> tuple[list[dict], list[dict]]:
    """(internal, external) edges; `after: X` on A is X -> A, `blocks`/`closes` on A is A -> target."""
    known = {card["id"] for card in cards}
    internal: set[tuple[str, str, str]] = set()
    external: set[tuple[str, str, str]] = set()
    for card in cards:
        fields = card.get("fields") or {}
        for kind in KINDS:
            for target in _tokens(fields.get(kind)):
                if target not in known:
                    external.add((card["id"], kind, target))
                elif kind == "after":
                    internal.add((target, card["id"], kind))
                else:
                    internal.add((card["id"], target, kind))
    return (
        [{"from": a, "to": b, "kind": k} for a, b, k in sorted(internal)],
        [{"card": c, "kind": k, "target": t} for c, k, t in sorted(external)],
    )


def cycles(ids: list[str], internal: list[dict]) -> list[list[str]]:
    """Every strongly connected component with more than one member, or one member with a self-edge."""
    graph: dict[str, list[str]] = {node: [] for node in ids}
    for edge in internal:
        graph.setdefault(edge["from"], []).append(edge["to"])
        graph.setdefault(edge["to"], [])
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    found: list[list[str]] = []
    counter = 0
    for root in sorted(graph):
        if root in index:
            continue
        work: list[tuple[str, int]] = [(root, 0)]
        while work:
            node, position = work.pop()
            if position == 0:
                index[node] = low[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            successors = sorted(set(graph[node]))
            descended = False
            for offset in range(position, len(successors)):
                nxt = successors[offset]
                if nxt not in index:
                    work.append((node, offset + 1))
                    work.append((nxt, 0))
                    descended = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if descended:
                continue
            if low[node] == index[node]:
                members = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    members.append(member)
                    if member == node:
                        break
                if len(members) > 1 or node in graph[node]:
                    found.append(sorted(members))
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
    return sorted(found)


def stem(path: str) -> str | None:
    """Comparable name of a file or class: no directory, extension, case style, `test_`/`_test`/`_spec` affixes."""
    if _GLOB.search(path):
        return None
    name = posixpath.basename(path)
    if not name:
        return None
    base = posixpath.splitext(name)[0]
    if base:
        name = base
    name = _CAMEL.sub(r"\1_\2", _ACRONYM.sub(r"\1_\2", name)).lower()
    if name.startswith("test_"):
        name = name[len("test_"):]
    for suffix in ("_test", "_spec", ".test", ".spec"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    if not name or name in STOPLIST:
        return None
    return name


def _match(left: str, right: str) -> bool:
    if left == right:
        return True
    if _GLOB.search(left) and fnmatch.fnmatchcase(right, left):
        return True
    if _GLOB.search(right) and fnmatch.fnmatchcase(left, right):
        return True
    stem_left = stem(left)
    return stem_left is not None and stem_left == stem(right)


def footprint(fields: dict) -> list[str]:
    """The normalised `files` entries of a card's fields, in input order; empty tokens are dropped."""
    return [posixpath.normpath(token) for token in _tokens((fields or {}).get("files"))]


def overlaps(cards: list[dict]) -> list[dict]:
    """Per pair of cards, the path pairs that name the same file."""
    entries: dict[str, list[str]] = {}
    for card in cards:
        files = footprint(card.get("fields") or {})
        if files:
            entries[card["id"]] = files
    result: list[dict] = []
    for first, second in combinations(sorted(entries), 2):
        paths = [
            [left, right]
            for left in entries[first]
            for right in entries[second]
            if _match(left, right)
        ]
        if paths:
            result.append({"cards": [first, second], "paths": paths})
    return result
