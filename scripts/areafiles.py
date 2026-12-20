"""Index and area files of split state documents: recognise an index, validate it and its areas, never write."""
from __future__ import annotations

import os
import re
import stat
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, NamedTuple

import areaglobs
import statebudget

MARKER = "<!-- masflow:index v1 -->"
DOCUMENTS: tuple[str, ...] = statebudget.STATE_FILES[:4]
AREA_CAP = 1024 * 1024
INDEX_CAP = statebudget.READ_CAP
MAX_AREAS = 64
MAX_GLOBS = 32
TOTAL_ENTRIES = 500_000
MAX_LISTED = 50
FIRST_TEXT_LINE = "This document is split: read the areas your agent rules select, or every area listed below if they select none."
_SHOWN = 200
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_MARKERISH = re.compile(r"(?:\ufeff)? {0,3}<!--[ ]*masflow:index", re.IGNORECASE)
_AREA_LINE = re.compile(r"[ \t]*- area:", re.IGNORECASE)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_AREAS = "areas"


def _clip(value: object) -> str:
    return statebudget.printable(str(value))[:_SHOWN]


@dataclass
class _Doc:
    state: str
    reason: str = ""
    size: int = 0
    text: str = ""
    utf8: bool = True
    outside: list[tuple[int, str]] = field(default_factory=list)
    unclosed: bool = False
    fence_at: int = 0
    first_ok: bool = False
    bad: list[tuple[int, str]] = field(default_factory=list)
    is_index: bool = False


def _scan(text: str) -> tuple[list[tuple[int, str]], int]:
    """(line number, line without one trailing CR) of every line outside code fences, and the line where a fence stays open (0 if none)."""
    outside: list[tuple[int, str]] = []
    fence: tuple[str, int] | None = None
    opened = 0
    for number, raw in enumerate(text.split("\n"), 1):
        line = raw[:-1] if raw.endswith("\r") else raw
        match = _FENCE.match(line)
        if fence is None:
            if match:
                fence = (match.group(1)[0], len(match.group(1)))
                opened = number
            else:
                outside.append((number, line))
        elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= fence[1] and not line[match.end():].strip():
            fence = None
    return outside, opened if fence is not None else 0


def _load(path: Path) -> _Doc:
    try:
        size, raw = statebudget.read_capped(path, INDEX_CAP)
    except FileNotFoundError:
        return _Doc("absent")
    except (OSError, ValueError) as exc:
        return _Doc("unreadable", reason=_clip(exc.strerror if isinstance(exc, OSError) and exc.strerror else exc))
    doc = _Doc("ok", size=size, text=raw.decode("utf-8", errors="replace"))
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        doc.utf8 = False
    return _analyse(doc)


def _analyse(doc: _Doc) -> _Doc:
    doc.outside, doc.fence_at = _scan(doc.text)
    doc.unclosed = doc.fence_at > 0
    doc.first_ok = bool(doc.outside) and doc.outside[0] == (1, MARKER)
    doc.bad = [(n, line) for n, line in doc.outside if _MARKERISH.match(line) and not (n == 1 and line == MARKER)]
    doc.is_index = doc.first_ok or bool(doc.bad)
    return doc


def _parse_area_line(line: str, stem: str) -> tuple[str | None, str]:
    """(area name, "") for a valid area line, else (None, reason)."""
    prefix = "- area: "
    if not line.startswith(prefix):
        return None, "malformed area line, it must start exactly with '- area: ' at column 0"
    rest = line[len(prefix):]
    if "`" in rest:
        return None, "backtick in an area line"
    token, space, tail = rest.partition(" ")
    if space and tail != "—" and not tail.startswith("— "):
        return None, "text after the path must start with ' — '"
    if not token:
        return None, "empty path"
    if token.startswith("/"):
        return None, "absolute path"
    parts = token.split("/")
    if ".." in parts:
        return None, "'..' segment in the path"
    if len(parts) != 3 or parts[0] != _AREAS or parts[1] != stem:
        return None, f"path is not under {_AREAS}/{stem}/"
    if not parts[2].endswith(".md") or not _NAME.fullmatch(parts[2][:-3]):
        return None, "bad area name (expected [a-z0-9][a-z0-9_-]{0,63}.md)"
    return parts[2][:-3], ""


def _parse_header(text: str) -> tuple[list[str], list[str]]:
    """(covers entries, reasons) of the header block of an area file."""
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]
    if lines[0] != "---":
        return [], ["header has no opening '---' on the first line"]
    closing = next((i for i in range(1, len(lines)) if lines[i] == "---"), None)
    if closing is None:
        return [], ["header has no closing '---'"]
    body = lines[1:closing]
    if not body:
        return [], ["header has no covers line"]
    reasons: list[str] = []
    for index, line in enumerate(body):
        key = line.partition(":")[0]
        if index > 0:
            reasons.append(f"header has a second key or line: '{_clip(key)}'")
        elif ":" not in line or key != "covers":
            return [], [f"header has an unknown key: '{_clip(key)}'"]
    value = body[0].partition(":")[2].strip(" ")
    if not (value.startswith("[") and value.endswith("]") and len(value) >= 2):
        return [], reasons + ["covers is not an inline list [<project>:<glob>, ...]"]
    inner = value[1:-1]
    if not inner.strip(" "):
        return [], reasons + ["covers list is empty"]
    entries: list[str] = []
    seen: set[str] = set()
    for piece in inner.split(","):
        entry = piece.strip(" ")
        if not entry:
            reasons.append("covers list has an empty entry")
        elif entry in seen:
            reasons.append(f"covers entry repeated: '{_clip(entry)}'")
        else:
            seen.add(entry)
            entries.append(entry)
    if len(entries) > MAX_GLOBS:
        reasons.append(f"covers has {len(entries)} entries, more than {MAX_GLOBS}")
        entries = entries[:MAX_GLOBS]
    return entries, reasons


def _cut(items: list[str], label: str, kind: str) -> list[str]:
    if len(items) <= MAX_LISTED:
        return items
    return items[:MAX_LISTED] + [f"{label}: {len(items) - MAX_LISTED} more {kind} not listed"]


def _open_dir(name: str, parent: int | None, stack: ExitStack) -> tuple[str, int | None, list[str]]:
    """(status, descriptor, sorted names): `ok`, `absent`, `link`, `other`, `unlistable` or `skipped`; never follows a link."""
    if parent is None:
        return "skipped", None, []
    try:
        mode = os.lstat(name, dir_fd=parent).st_mode
    except FileNotFoundError:
        return "absent", None, []
    except OSError:
        return "unlistable", None, []
    if stat.S_ISLNK(mode):
        return "link", None, []
    if not stat.S_ISDIR(mode):
        return "other", None, []
    try:
        descriptor = os.open(name, _DIR_FLAGS, dir_fd=parent)
    except OSError:
        return "unlistable", None, []
    stack.callback(os.close, descriptor)
    try:
        return "ok", descriptor, sorted(os.listdir(descriptor))
    except OSError:
        return "unlistable", None, []


def _entry_kind(descriptor: int, entry: str) -> str | None:
    """What an unlisted directory entry is, or None for the entries that are ignored."""
    if entry.startswith("."):
        return None
    try:
        mode = os.lstat(entry, dir_fd=descriptor).st_mode
    except OSError:
        return "an entry that cannot be inspected"
    if stat.S_ISREG(mode):
        return "an area file" if entry.endswith(".md") else None
    if stat.S_ISDIR(mode):
        return "a subdirectory"
    if stat.S_ISLNK(mode):
        return "a symbolic link"
    return "not a regular file"


class _Run:
    def __init__(self, state_dir: Path, projects: Mapping[str, Path]) -> None:
        self.state_dir = state_dir
        self.projects = projects
        self.spent = 0
        self.run: list[str] = []
        self.groups: dict[str, tuple[list[str], list[str]]] = {}
        self.areas: list[dict] = []
        self.texts: dict[str, list[tuple[str, str]]] = {}
        self.indexes: list[str] = []

    def problem(self, group: str, message: str) -> None:
        self.groups.setdefault(group, ([], []))[0].append(message)

    def warning(self, group: str, message: str) -> None:
        self.groups.setdefault(group, ([], []))[1].append(message)

    def execute(self) -> dict:
        docs = {name: _load(self.state_dir / name) for name in DOCUMENTS}
        self.indexes = [name for name in DOCUMENTS if docs[name].is_index]
        stems = {name[:-3]: name for name in DOCUMENTS}
        with ExitStack() as stack:
            try:
                root: int | None = os.open(self.state_dir, os.O_RDONLY | os.O_DIRECTORY)
                stack.callback(os.close, root)
            except FileNotFoundError:
                root = None
            except OSError:
                root = None
                self.run.append("state directory: cannot be opened or listed; no area file is read")
            status, areas_fd, entries = _open_dir(_AREAS, root, stack)
            self._areas_directory(status, areas_fd, entries, stems)
            for name in DOCUMENTS:
                self._document(name, docs[name], status, areas_fd, stack)
        problems = list(self.run)
        warnings: list[str] = []
        for key in (*DOCUMENTS, _AREAS):
            found, noted = self.groups.get(key, ([], []))
            problems += _cut(found, key, "problems")
            warnings += _cut(noted, key, "warnings")
        return {"indexes": self.indexes, "areas": self.areas, "problems": problems, "warnings": warnings, "texts": self.texts}

    def _areas_directory(self, status: str, descriptor: int | None, entries: list[str], stems: dict[str, str]) -> None:
        if status == "link":
            self.run.append(f"{_AREAS}: is a symbolic link; no area file is read")
        elif status == "unlistable":
            self.run.append(f"{_AREAS}: cannot be opened or listed; no area file is read")
        elif status == "other" and self.indexes:
            self.run.append(f"{_AREAS}: is not a directory; no area file is read")
        elif status == "ok" and self.indexes and descriptor is not None:
            for entry in entries:
                if entry in stems:
                    continue
                kind = _entry_kind(descriptor, entry)
                if kind:
                    self.problem(_AREAS, f"{_AREAS}/{_clip(entry)}: {kind} that is not the folder of a state document")

    def _document(self, name: str, doc: _Doc, areas_status: str, areas_fd: int | None, stack: ExitStack) -> None:
        stem = name[:-3]
        status, stem_fd, entries = _open_dir(stem, areas_fd, stack) if areas_status == "ok" else (
            "absent" if areas_status == "absent" else "skipped", None, [])
        folder = f"{_AREAS}/{stem}"
        if status == "link":
            self.problem(name, f"{folder}: is a symbolic link; its area files are not read")
        elif status == "unlistable":
            self.problem(name, f"{folder}: cannot be opened or listed; its area files are not read")
        elif status == "other" and doc.is_index:
            self.problem(name, f"{folder}: is not a directory; its area files are not read")
        if doc.is_index:
            self._index(name, stem, doc, status, stem_fd, entries)
        else:
            self._lost(name, stem, doc, status, entries)

    def _lost(self, name: str, stem: str, doc: _Doc, status: str, entries: list[str]) -> None:
        files = [entry for entry in entries if entry.endswith(".md") and not entry.startswith(".")] if status == "ok" else []
        if not files:
            return
        if doc.state == "absent":
            reason = "the document is absent"
            self.texts[name] = []
        elif doc.state == "unreadable":
            reason = f"the document cannot be read ({doc.reason})"
            self.texts[name] = []
        elif any(_AREA_LINE.match(line) for _, line in doc.outside):
            reason = f"its first line is not exactly '{MARKER}' while area lines remain"
        else:
            reason = f"its first line is not exactly '{MARKER}' and it lists no area"
        self.problem(name, f"{name}: {_AREAS}/{stem}/ holds {len(files)} area file(s) but {name} is not a valid index: {reason}")

    def _index(self, name: str, stem: str, doc: _Doc, status: str, stem_fd: int | None, entries: list[str]) -> None:
        if doc.size > INDEX_CAP:
            self.problem(name, f"{name}: index is {doc.size} bytes, over the read cap of {INDEX_CAP} bytes; it is not validated")
            self.texts[name] = []
            return
        self.texts[name] = [(name, doc.text)]
        if not doc.utf8:
            self.problem(name, f"{name}: index is not valid UTF-8")
        if doc.unclosed:
            self.problem(name, f"{name}: index has a code fence that is never closed")
        for number, line in doc.bad:
            if number == 1:
                reason = f"line 1 looks like the index marker but is not exactly '{MARKER}'"
            elif line == MARKER and doc.first_ok:
                reason = f"marker repeated on line {number}; it belongs on the first line only"
            elif line == MARKER:
                reason = f"index marker on line {number} is not on the first line"
            elif doc.first_ok:
                reason = f"misspelled index marker on line {number}"
            else:
                reason = f"index marker on line {number} is not on the first line, or is misspelled"
            self.problem(name, f"{name}: {reason}")
        listed: list[str] = []
        listed_set: set[str] = set()
        for number, line in doc.outside:
            if not _AREA_LINE.match(line):
                continue
            area, reason = _parse_area_line(line, stem)
            if area is None:
                self.problem(name, f"{name}: line {number}: {reason}: '{_clip(line)}'")
            elif area in listed_set:
                self.problem(name, f"{name}: line {number}: area '{area}' is listed more than once")
            else:
                listed_set.add(area)
                listed.append(area)
        if not listed:
            self.problem(name, f"{name}: index lists no area")
        elif len(listed) > MAX_AREAS:
            self.problem(name, f"{name}: index lists {len(listed)} areas, more than {MAX_AREAS}")
            listed = listed[:MAX_AREAS]
        if status in ("link", "unlistable", "other", "skipped"):
            return
        for area in listed:
            self._area(name, stem, area, stem_fd if status == "ok" else None)
        if status == "ok" and stem_fd is not None:
            known = {f"{area}.md" for area in listed}
            for entry in entries:
                if entry in known:
                    continue
                kind = _entry_kind(stem_fd, entry)
                if kind:
                    self.problem(name, f"{_AREAS}/{stem}/{_clip(entry)}: {kind} that {name} does not list")

    def _area(self, document: str, stem: str, area: str, descriptor: int | None) -> None:
        file = f"{_AREAS}/{stem}/{area}.md"
        if descriptor is None:
            self.problem(document, f"{file}: listed but the file is missing")
            return
        leaf = f"{area}.md"
        try:
            mode = os.lstat(leaf, dir_fd=descriptor).st_mode
        except FileNotFoundError:
            self.problem(document, f"{file}: listed but the file is missing")
            return
        except OSError as exc:
            self.problem(document, f"{file}: cannot be inspected: {_clip(exc.strerror or type(exc).__name__)}")
            return
        refusal = (
            "is a symbolic link, not read" if stat.S_ISLNK(mode)
            else "is a FIFO, not read" if stat.S_ISFIFO(mode)
            else "is a directory, not a file" if stat.S_ISDIR(mode)
            else None if stat.S_ISREG(mode)
            else "is not a regular file"
        )
        if refusal:
            self.problem(document, f"{file}: {refusal}")
            return
        try:
            size, raw = statebudget.read_capped(leaf, AREA_CAP, dir_fd=descriptor)
        except OSError as exc:
            self.problem(document, f"{file}: cannot be read: {_clip(exc.strerror or type(exc).__name__)}")
            return
        except ValueError as exc:
            self.problem(document, f"{file}: cannot be read: {_clip(exc)}")
            return
        if size > AREA_CAP:
            self.problem(document, f"{file}: area is {size} bytes, over the read cap of {AREA_CAP} bytes")
            return
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            self.problem(document, f"{file}: area is not valid UTF-8")
            return
        entries, reasons = _parse_header(text)
        for reason in reasons:
            self.problem(document, f"{file}: {reason}")
        covers = self._covers(document, file, entries)
        self.texts[document].append((file, text))
        self.areas.append({"file": file, "document": document, "bytes": size, "text": text, "covers": covers})

    def _covers(self, document: str, file: str, entries: list[str]) -> list[areaglobs.Glob]:
        parsed: list[areaglobs.Glob] = []
        for entry in entries:
            try:
                glob = areaglobs.parse(entry, self.projects)
            except areaglobs.GlobError as exc:
                self.problem(document, f"{file}: covers entry '{_clip(entry)}': {_clip(exc)}")
                continue
            parsed.append(glob)
            limit = max(0, min(areaglobs.MAX_ENTRIES, TOTAL_ENTRIES - self.spent))
            found = areaglobs.search(Path(self.projects[glob.project]), glob, limit)
            self.spent += found.entries
            if found.outcome == "symlink":
                self.problem(document, f"{file}: covers entry '{_clip(entry)}' goes through a symbolic link")
            elif found.outcome == "none":
                self.warning(document, f"{file}: covers entry '{_clip(entry)}' matches no file")
            elif found.outcome == "capped":
                self.warning(document, f"{file}: covers entry '{_clip(entry)}': search stopped at its limit, the match is unknown")
        return parsed


def inspect(state_dir: Path, projects: Mapping[str, Path]) -> dict:
    """Validate the indexes and area files under `state_dir`; read-only, collects every problem and warning."""
    return _Run(Path(state_dir), projects).execute()


class Unsplit(NamedTuple):
    state: str
    bytes: int
    reason: str


def _unreadable_reason(path: Path, reason: str) -> str:
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return f"cannot be read: {reason}"
    for test, label in ((stat.S_ISLNK, "is a symbolic link"), (stat.S_ISFIFO, "is a FIFO"), (stat.S_ISDIR, "is a directory")):
        if test(mode):
            return f"{label}, not read"
    return f"cannot be read: {reason}"


def read_unsplit(state_dir: Path, name: str) -> Unsplit:
    """`absent`, `ok` (a regular document with no area line outside code fences) or `refused` with a printable reason."""
    path = Path(state_dir) / name
    doc = _load(path)
    if doc.state == "absent":
        return Unsplit("absent", 0, "")
    if doc.state == "unreadable":
        return Unsplit("refused", 0, _clip(_unreadable_reason(path, doc.reason)))
    reason = _unsplit_reason(doc)
    return Unsplit("refused" if reason else "ok", doc.size, reason)


def _unsplit_reason(doc: _Doc) -> str:
    """"" when the document has no area line outside code fences, else why it cannot be treated as unsplit."""
    if doc.size > INDEX_CAP:
        return f"over the read cap of {INDEX_CAP} bytes, so area lines cannot be ruled out"
    if doc.first_ok:
        return "it is an index: its first line is the exact marker"
    if doc.bad:
        return "it has a malformed or misplaced index marker"
    if any(_AREA_LINE.match(line) for _, line in doc.outside):
        return "it has area lines but no index marker on its first line"
    if doc.unclosed:
        after = doc.text.split("\n")[doc.fence_at:]
        if any(_AREA_LINE.match(line) for line in after):
            return "a code fence is never closed and area lines follow it"
    return ""


def unsplit_reason(text: str) -> str:
    """The `read_unsplit` verdict for a document already read: "" when it is unsplit, else the reason."""
    return _unsplit_reason(_analyse(_Doc("ok", size=len(text.encode("utf-8")), text=text)))


outside_fences = _scan
parse_area_line = _parse_area_line
parse_header = _parse_header


def valid_area_name(name: str) -> bool:
    """True when `name` is a whole area name, `[a-z0-9][a-z0-9_-]{0,63}`."""
    return isinstance(name, str) and _NAME.fullmatch(name) is not None
