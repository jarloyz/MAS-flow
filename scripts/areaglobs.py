"""Covers globs of area files: parse one `<project>:<glob>` entry and look for one matching file without following links."""
from __future__ import annotations

import os
import stat
import unicodedata
from collections import deque
from pathlib import Path
from typing import Collection, NamedTuple, Sequence

MAX_ENTRIES = 50_000
MAX_GLOB_LENGTH = 200
SKIPPED_DIRS = frozenset({".git", "node_modules", "vendor", ".venv", "__pycache__"})
_FORBIDDEN = frozenset("[]{}'\"`,\\!")
_BAD_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_WILDCARDS = "*?"


class GlobError(ValueError):
    """A covers entry that the format contract refuses; the message names the reason."""


class Glob(NamedTuple):
    project: str
    segments: tuple[str, ...]
    text: str


class Found(NamedTuple):
    outcome: str
    entries: int


def parse(entry: str, projects: Collection[str]) -> Glob:
    """One covers entry split at its first colon; GlobError with a distinct reason when it is refused."""
    project, colon, text = entry.partition(":")
    if not colon:
        raise GlobError("no project prefix (expected <project>:<glob>)")
    if project not in projects:
        raise GlobError("unknown project prefix")
    if not text:
        raise GlobError("empty glob")
    if len(text) > MAX_GLOB_LENGTH:
        raise GlobError(f"glob longer than {MAX_GLOB_LENGTH} characters")
    if text.startswith("/"):
        raise GlobError("absolute glob")
    if text[0] in "-:":
        raise GlobError(f"glob starts with {text[0]!r}")
    for char in text:
        if char in _FORBIDDEN or unicodedata.category(char) in _BAD_CATEGORIES:
            raise GlobError("forbidden character in glob")
    segments = tuple(text.split("/"))
    if segments[-1] == "**":
        raise GlobError("glob ends in '**', which matches no file; use '**/*' to cover every file below")
    for segment in segments:
        if segment == "..":
            raise GlobError("'..' segment")
        if segment in ("", "."):
            raise GlobError("empty or '.' segment")
        if "**" in segment and segment != "**":
            raise GlobError("'**' mixed into a segment")
    return Glob(project, segments, text)


def _is_literal(segment: str) -> bool:
    return not any(char in segment for char in _WILDCARDS)


def _wild_match(pattern: str, name: str) -> bool:
    """Whole-name match of `*` (any run of characters) and `?` (one character); backtracks only to the last `*`."""
    p = n = 0
    star = mark = -1
    while n < len(name):
        if p < len(pattern) and pattern[p] == "*":
            star, mark = p, n
            p += 1
        elif p < len(pattern) and (pattern[p] == "?" or pattern[p] == name[n]):
            p += 1
            n += 1
        elif star >= 0:
            mark += 1
            p, n = star + 1, mark
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)


def _check_prefix(root: Path, literals: tuple[str, ...], final_is_file: bool) -> str | None:
    """None when the literal prefix is sound, else `symlink` or `none`; never follows a link."""
    current = root
    for index, name in enumerate(literals):
        current = current / name
        try:
            mode = os.lstat(current).st_mode
        except OSError:
            return "none"
        if stat.S_ISLNK(mode):
            return "symlink"
        last = index == len(literals) - 1
        if last and final_is_file:
            return None if stat.S_ISREG(mode) else "none"
        if not stat.S_ISDIR(mode):
            return "none"
    return None


def search(root: Path, glob: Glob, max_entries: int = MAX_ENTRIES) -> Found:
    """`matched`, `none`, `symlink` or `capped` for one glob under `root`, with the entries the walk read."""
    segments = glob.segments
    split = next((i for i, segment in enumerate(segments) if not _is_literal(segment) or segment == "**"), len(segments))
    literals, rest = segments[:split], segments[split:]
    root = Path(root)
    problem = _check_prefix(root, literals, final_is_file=not rest)
    if problem:
        return Found(problem, 0)
    if not rest:
        return Found("matched", 0)
    if max_entries <= 0:
        return Found("capped", 0)
    return _walk(root.joinpath(*literals), rest, max_entries)


def _closure(rest: tuple[str, ...], positions: Collection[int]) -> frozenset[int]:
    found = set(positions)
    for position in sorted(positions):
        while position < len(rest) and rest[position] == "**":
            position += 1
            if position in found:
                break
            found.add(position)
    return frozenset(p for p in found if p < len(rest))


def _file_matches(rest: tuple[str, ...], positions: Collection[int], name: str) -> bool:
    """Does a file called `name` match the last segment from any of the positions."""
    last = len(rest) - 1
    return any(p == last and _wild_match(rest[p], name) for p in positions)


def _enter(rest: tuple[str, ...], positions: Collection[int], name: str) -> frozenset[int]:
    """Positions after entering the directory `name`; a skipped directory is entered only by its literal segment."""
    last = len(rest) - 1
    skipped = name in SKIPPED_DIRS
    following: set[int] = set()
    for position in positions:
        segment = rest[position]
        if segment == "**":
            if not skipped:
                following.add(position)
        elif position < last and _wild_match(segment, name) and (not skipped or (_is_literal(segment) and segment == name)):
            following.add(position + 1)
    return _closure(rest, following) if following else frozenset()


def matches(glob: Glob, parts: Sequence[str]) -> bool:
    """Does the project-relative path `parts` (directories then file name) match `glob`; no disk access."""
    if not parts:
        return False
    rest = glob.segments
    positions = _closure(rest, {0})
    for name in parts[:-1]:
        positions = _enter(rest, positions, name)
        if not positions:
            return False
    return _file_matches(rest, positions, parts[-1])


def _walk(start: Path, rest: tuple[str, ...], max_entries: int) -> Found:
    used = 0
    queue: deque[tuple[Path, frozenset[int]]] = deque([(start, _closure(rest, {0}))])
    while queue:
        directory, positions = queue.popleft()
        listing: list[tuple[str, bool, bool]] = []
        try:
            with os.scandir(directory) as scan:
                for item in scan:
                    used += 1
                    if used > max_entries:
                        return Found("capped", max_entries)
                    try:
                        if item.is_symlink():
                            continue
                        listing.append((item.name, item.is_dir(follow_symlinks=False), item.is_file(follow_symlinks=False)))
                    except OSError:
                        continue
        except OSError:
            continue
        for name, is_dir, is_file in sorted(listing):
            if is_file:
                if _file_matches(rest, positions, name):
                    return Found("matched", used)
            elif is_dir:
                following = _enter(rest, positions, name)
                if following:
                    queue.append((directory / name, following))
    return Found("none", used)
