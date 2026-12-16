"""
MAS-Flow lessons rotation: moves the entries of the rotated sections of lessons.md (Escapes, Log) to lessons_archive.md.

The dry run (default) reads and reports; it locks and creates nothing. `apply` writes the archive first and lessons.md
second, so a crash between the two leaves every entry in at least one file, and a rerun appends nothing twice (entries
are matched by whole block and count against the latest archive section headed "## <Section> (rotated"). Every refusal
happens before the lock; the files are read through one private reader (no links, no FIFOs, size cap, strict UTF-8)
before the lock and again under it. A file that ends inside an open code fence is refused. A byte-identical repeat of an
entry that is in the latest rotated block is taken as a crash-rerun copy and not archived again (no unique text is lost;
the recurrence count can be one short).
"""
from __future__ import annotations

import logging
import os
import stat
from datetime import date
from pathlib import Path

import state

LOG = logging.getLogger("masflow.lessonsrotate")

ARCHIVE_NAME = "lessons_archive.md"
LESSONS_NAME = "lessons.md"
ROTATED = ("Escapes", "Log")
MAX_BYTES = 4 * 1024 * 1024
POINTER = "_Older entries: lessons_archive.md (written only by masflow.py lessons-rotate)._"
ARCHIVE_HEADER = (
    "# Lessons Archive\n\n"
    "_Entries moved here verbatim from lessons.md. Only masflow.py lessons-rotate writes this file._\n"
)

Snapshot = tuple[bytes, tuple[int, int]]


def _envelope(status: str, summary: str, data: dict, log: str) -> dict:
    return {"agent": "masflow", "status": status, "summary": summary, "data": data, "handoff_log": log[:240]}


# --------------------------------------------------------------------------- reading

def _read(path: Path, label: str, *, required: bool) -> Snapshot | None:
    """The bytes and `(st_dev, st_ino)` of a regular, unlinked, capped file; None when optional and missing."""
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        if required:
            raise state.UnsafeFileError(f"{label} {path} is missing") from None
        return None
    except OSError as exc:
        raise state.UnsafeFileError(f"cannot read {label} {path}: {exc}") from exc
    if not stat.S_ISREG(before.st_mode):
        raise state.UnsafeFileError(f"{label} {path} must be a regular file (not a link, pipe or directory)")
    if before.st_nlink > 1:
        raise state.UnsafeFileError(f"{label} {path} is hard-linked")
    if before.st_size > MAX_BYTES:
        raise state.UnsafeFileError(f"{label} {path} is larger than {MAX_BYTES} bytes")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOCTTY)
    except OSError as exc:
        raise state.UnsafeFileError(f"cannot open {label} {path}: {exc}") from exc
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise state.UnsafeFileError(f"{label} {path} changed while it was opened")
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise state.UnsafeFileError(f"{label} {path} is larger than {MAX_BYTES} bytes")
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise state.UnsafeFileError(f"{label} {path} is not valid UTF-8: {exc}") from exc
    return raw, (opened.st_dev, opened.st_ino)


def _precheck(state_dir: Path) -> None:
    """Refusals that need no file content: the directory, the lock file."""
    try:
        info = os.lstat(state_dir)
    except OSError as exc:
        raise state.UnsafeFileError(f"state directory {state_dir} is not usable: {exc}") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise state.UnsafeFileError(f"state directory {state_dir} is a link or not a directory")
    try:
        lock = os.lstat(state_dir / ".lock")
    except FileNotFoundError:
        return
    except OSError as exc:
        raise state.UnsafeFileError(f"cannot inspect {state_dir / '.lock'}: {exc}") from exc
    if not stat.S_ISREG(lock.st_mode):
        raise state.UnsafeFileError(f"{state_dir / '.lock'} is not a regular file")


def _load(state_dir: Path) -> tuple[Snapshot, Snapshot | None]:
    lessons = _read(state_dir / LESSONS_NAME, LESSONS_NAME, required=True)
    archive = _read(state_dir / ARCHIVE_NAME, ARCHIVE_NAME, required=False)
    assert lessons is not None
    return lessons, archive


# --------------------------------------------------------------------------- parsing

def _split_sections(text: str) -> tuple[list[str], list[list[str]]]:
    """The header lines and the sections (each a list of lines starting with its `## ` heading)."""
    header: list[str] = []
    sections: list[list[str]] = []
    fenced = False
    for line in text.split("\n"):
        if line.startswith("```") or line.startswith("~~~"):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            sections.append([line])
        elif sections:
            sections[-1].append(line)
        else:
            header.append(line)
    return header, sections


def _require_closed_fences(text: str, label: str) -> None:
    """Refuse a text that ends inside an open code fence: it would hide every later heading from the parser."""
    fenced = False
    for line in text.split("\n"):
        if line.startswith("```") or line.startswith("~~~"):
            fenced = not fenced
    if fenced:
        raise state.UnsafeFileError(f"{label} ends inside an unclosed code fence")


def _is_format_line(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) > 1 and stripped.startswith("_") and stripped.endswith("_")


def _body(lines: list[str]) -> tuple[str | None, list[str]]:
    """The format line (if any) and the entry blocks of a section body (heading excluded)."""
    format_line: str | None = None
    blocks: list[list[str]] = []
    current: list[str] | None = None
    seen = False
    for line in lines:
        if not line.strip():
            current = None
            continue
        if not seen:
            seen = True
            if _is_format_line(line):
                format_line = line
                continue
        if line == POINTER:
            current = None
            continue
        if line.startswith("- ") or current is None:
            current = [line]
            blocks.append(current)
        else:
            current.append(line)
    return format_line, ["\n".join(block) for block in blocks]


def _section_name(heading: str) -> str:
    return heading[3:].strip()


def _archived_counts(text: str) -> dict[str, dict[str, int]]:
    """For each rotated section, how many copies of each block its latest rotated archive block holds."""
    latest: dict[str, list[str]] = {name: [] for name in ROTATED}
    _, sections = _split_sections(text)
    for lines in sections:
        name = _section_name(lines[0])
        for section in ROTATED:
            if name.startswith(f"{section} (rotated"):
                _, latest[section] = _body(lines[1:])
    counts: dict[str, dict[str, int]] = {name: {} for name in ROTATED}
    for section, blocks in latest.items():
        for block in blocks:
            counts[section][block] = counts[section].get(block, 0) + 1
    return counts


# --------------------------------------------------------------------------- planning

def _plan(lessons_text: str, archive_text: str | None) -> tuple[str, dict[str, int], dict[str, list[str]]]:
    """The new lessons.md, the blocks leaving it per section and the blocks the archive still lacks per section."""
    header, sections = _split_sections(lessons_text)
    held = _archived_counts(archive_text or "")
    moved: dict[str, int] = {}
    appended: dict[str, list[str]] = {}
    out: list[str] = list(header)
    for lines in sections:
        name = _section_name(lines[0])
        if name not in ROTATED:
            out.extend(lines)
            continue
        format_line, blocks = _body(lines[1:])
        if blocks:
            moved[name] = len(blocks)
        remaining = dict(held[name])
        missing: list[str] = []
        for block in blocks:
            if remaining.get(block, 0) > 0:
                remaining[block] -= 1
            else:
                missing.append(block)
        if missing:
            appended[name] = missing
        out.append(lines[0])
        if format_line is not None:
            out.append(format_line)
        out.extend([POINTER, ""])
    return "\n".join(out), moved, appended


def _archive_text(existing: str | None, appended: dict[str, list[str]], today: str) -> str:
    text = ARCHIVE_HEADER if existing is None else existing
    if not text.endswith("\n"):
        text += "\n"
    for section in ROTATED:
        blocks = appended.get(section)
        if blocks:
            text += f"\n## {section} (rotated {today})\n\n" + "\n\n".join(blocks) + "\n"
    return text


# --------------------------------------------------------------------------- applying

def _same(path: Path, label: str, expected: Snapshot | None) -> None:
    now = _read(path, label, required=expected is not None)
    if now != expected:
        raise state.UnsafeFileError(f"{label} {path} changed while lessons-rotate was running")


def _ascii(value: object) -> str:
    """Untrusted text as ASCII for the log: control, bidi, C1 and tag characters are escaped."""
    return ascii(str(value))[1:-1]


def _rejected(reason: str, data: dict) -> dict:
    LOG.warning("lessons-rotate refused: %s", _ascii(reason))
    return _envelope("rejected", reason, {**data, "reason": reason}, f"lessons-rotate rejected: {reason}")


def _apply(state_dir: Path, lessons_path: Path, archive_path: Path, first: tuple[Snapshot, Snapshot | None],
           data: dict) -> dict:
    today = date.today().isoformat()
    undo_text: str | None = None
    archive_identity: tuple[int, int] | None = None
    archived = False
    with state.locked(state_dir):
        lessons, archive = _load(state_dir)
        if (lessons, archive) != first:
            raise state.UnsafeFileError("lessons.md or lessons_archive.md changed before the lock was taken")
        lessons_text = lessons[0].decode("utf-8")
        archive_old = archive[0].decode("utf-8") if archive is not None else None
        new_lessons, moved, appended = _plan(lessons_text, archive_old)
        if not moved:
            return _envelope("success", "nothing to rotate", {**data, "moved": {}, "appended": {}, "applied": False},
                             "lessons-rotate: nothing to rotate")
        data = {**data, "moved": moved, "appended": appended}
        if appended:
            state.write_atomic(archive_path, _archive_text(archive_old, appended, today),
                               check=lambda: _same(archive_path, ARCHIVE_NAME, archive))
            archived = True
            undo_text = archive_old
        try:
            if archived:
                info = os.lstat(archive_path)
                archive_identity = (info.st_dev, info.st_ino)
            state.write_atomic(lessons_path, new_lessons, check=lambda: _same(lessons_path, LESSONS_NAME, lessons))
        except (OSError, ValueError) as exc:
            if archived:
                try:
                    if undo_text is not None:
                        state.write_atomic(archive_path, undo_text)
                    elif archive_identity is not None:
                        state.unlink_if_same(archive_path, archive_identity)
                    else:
                        raise OSError(f"identity of the new {archive_path} is unknown")
                except OSError as restore:
                    LOG.error("lessons-rotate could not restore %s: %s", _ascii(archive_path), _ascii(restore))
                    return _rejected(f"lessons write failed ({exc}) and restoring {archive_path} failed ({restore}); "
                                     f"{lessons_path} is unchanged but {archive_path} holds extra entries", data)
            return _rejected(f"lessons write failed: {exc}; {lessons_path} is unchanged", data)
    LOG.info("lessons-rotate applied: %s", moved)
    return _envelope("success", f"rotated {sum(moved.values())} entries to {archive_path.name}",
                     {**data, "applied": True}, f"lessons-rotate: {sum(moved.values())} entries archived")


def rotate(state_dir: Path, apply: bool = False) -> dict:
    """Dry-run (default) or apply the rotation of the Escapes and Log sections of `<state_dir>/lessons.md`."""
    state_dir = Path(state_dir)
    lessons_path = state_dir / LESSONS_NAME
    archive_path = state_dir / ARCHIVE_NAME
    data: dict = {"archive": str(archive_path), "moved": {}, "appended": {}, "applied": False}
    try:
        _precheck(state_dir)
        first = _load(state_dir)
        if not os.access(state_dir, os.W_OK) or (first[1] is not None and not os.access(archive_path, os.W_OK)):
            raise state.UnsafeFileError(f"{archive_path} or {state_dir} is not writable")
        lessons, archive = first
        lessons_text = lessons[0].decode("utf-8")
        archive_text = archive[0].decode("utf-8") if archive else None
        _require_closed_fences(lessons_text, LESSONS_NAME)
        if archive_text is not None:
            _require_closed_fences(archive_text, ARCHIVE_NAME)
        _, moved, appended = _plan(lessons_text, archive_text)
        data = {**data, "moved": moved, "appended": appended}
        if not moved:
            return _envelope("success", "nothing to rotate", data, "lessons-rotate: nothing to rotate")
        if not apply:
            return _envelope("success", f"dry run: {sum(moved.values())} entries would move to {ARCHIVE_NAME}", data,
                             "lessons-rotate dry run")
        return _apply(state_dir, lessons_path, archive_path, first, data)
    except (state.UnsafeFileError, OSError) as exc:
        return _rejected(str(exc), data)
