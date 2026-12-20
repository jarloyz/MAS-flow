"""
MAS-Flow state operations: the mechanical writes to the handoff that used to cost an agent turn.

Pure text functions (testable without a workspace) plus a few helpers that touch the state directory:
front matter updates, Execution Log lines, slice table rows, the event log, context budgets and
story archiving.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import shutil
import stat
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path

STATUSES = ("success", "warnings", "needs_info", "rejected", "needs_human", "error")
SLICE_STATUSES = ("pending", "in_progress", "closed", "rolled_back")
SLICE_ID = re.compile(r"^[\w.-]+$")

# Context budgets. Every agent re-reads these files on every run, so their size is paid hundreds of times.
DEFAULT_BUDGETS = {
    "story_slices": 6,       # slices per story; more than this is an epic, split it
    "handoff_kb": 40,        # whole handoff.md
    "story_kb": 6,           # handoff §1 (user story + AC)
    "plan_kb": 12,           # handoff §3 (approach, slice table, AC traceability, risks)
    "slice_spec_kb": 6,      # each slices/slice-<id>.md
    "log_line_chars": 240,   # one Execution Log line
    "active_rules": 30,      # lessons.md Active Rules (count)
    "active_rules_kb": 8,    # lessons.md Active Rules (size)
}

HEADING = re.compile(r"^## (\d+)\. .*$", re.M)


def budgets(config: dict) -> dict:
    return {**DEFAULT_BUDGETS, **(config.get("budgets") or {})}


# --------------------------------------------------------------------------- front matter

def parse_scalar(raw: str):
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        return [item.strip().strip("'\"") for item in raw[1:-1].split(",") if item.strip()]
    if raw in ("null", "~", ""):
        return None
    if raw in ("true", "false"):
        return raw == "true"
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    return raw


def split_front_matter(text: str) -> tuple[dict, str]:
    """Parse a flat YAML front matter block (key: value, inline lists). Returns (meta, body)."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    meta: dict = {}
    for line in text[4:end].splitlines():
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        if not value.strip().startswith(('"', "'")):  # a quoted value may contain " #"
            value = value.split(" #", 1)[0]
        meta[key.strip()] = parse_scalar(value)
    return meta, text[end + 5:].lstrip("\n")


def yaml_scalar(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    if text in ("", "null", "true", "false", "~") or re.search(r"[:#\[\]{}\"',|>&*!%@`]|^\s|\s$|^-", text):
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return text


def update_front_matter(text: str, updates: dict) -> str:
    """Replace (or append) keys in the YAML front matter, keeping the order and the other lines."""
    if not text.startswith("---\n"):
        raise ValueError("handoff has no front matter")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise ValueError("handoff front matter is not closed")
    lines = text[4:end].split("\n")
    pending = dict(updates)
    for index, line in enumerate(lines):
        key = line.split(":", 1)[0].strip()
        if ":" in line and key in pending:
            lines[index] = f"{key}: {yaml_scalar(pending.pop(key))}"
    lines += [f"{key}: {yaml_scalar(value)}" for key, value in pending.items()]
    return "---\n" + "\n".join(lines) + text[end:]


# --------------------------------------------------------------------------- sections

def sections(body: str) -> dict[str, str]:
    """{'1': text of '## 1. ...', ...} — numbered second-level sections of the handoff."""
    found = list(HEADING.finditer(body))
    return {m.group(1): body[m.start():(found[i + 1].start() if i + 1 < len(found) else len(body))]
            for i, m in enumerate(found)}


def append_log(text: str, line: str) -> str:
    """Append one line to '## 4. Execution Log' (creating the section if it is missing)."""
    match = re.search(r"^## 4\. .*$", text, re.M)
    if match is None:
        return text.rstrip("\n") + f"\n\n## 4. Execution Log\n{line}\n"
    following = re.search(r"^## ", text[match.end():], re.M)
    cut = match.end() + following.start() if following else len(text)
    head = text[:cut].rstrip("\n")
    tail = text[cut:]
    return head + "\n" + line + "\n" + ("\n" + tail if tail else "")


def log_line(day: str, agent: str, status: str, message: str, limit: int) -> str:
    message = " ".join(message.split())
    prefix = f"- {day} {agent} {status} — "
    room = max(limit - len(prefix), 20)
    if len(message) > room:
        message = message[: room - 1].rstrip() + "…"
    return prefix + message


def slice_rows(body: str) -> list[dict]:
    """Rows of the slice table in §3 as dicts keyed by header name."""
    rows: list[dict] = []
    header: list[str] | None = None
    for line in body.splitlines():
        if not line.lstrip().startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells if cells and cells[0] == "#" else None
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        rows.append(dict(zip(header, cells)))
    return rows


def set_slice_row(text: str, slice_id: str, updates: dict) -> tuple[str, bool]:
    """Update cells (by header name, e.g. Status/Branch/Retries) of one row of the slice table."""
    lines = text.split("\n")
    header: list[str] | None = None
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells if cells and cells[0] == "#" else None
            continue
        if cells and cells[0] == str(slice_id):
            for name, value in updates.items():
                if name in header and header.index(name) < len(cells):
                    cells[header.index(name)] = str(value)
            lines[index] = "| " + " | ".join(cells) + " |"
            return "\n".join(lines), True
    return text, False


# --------------------------------------------------------------------------- safe writes

class UnsafeFileError(OSError):
    """A state file (lock, temporary) is a link, a directory, a FIFO or otherwise not what the writer may touch."""


class LockBusy(UnsafeFileError):
    """The state lock is held by another process and the caller asked not to wait."""


_SAFE_OPEN = os.O_CLOEXEC | os.O_NOCTTY
_REFUSED_ERRNOS = (errno.ELOOP, errno.EISDIR, errno.ENXIO)


@contextlib.contextmanager
def locked(state_dir: Path, *, blocking: bool = True) -> Iterator[tuple[int, int]]:
    """Serialize read-modify-write of the handoff: results of parallel gates are logged at the same time.

    The lock file is opened without following links and never truncated; a link, a directory, a FIFO, a file with
    content or a hard-linked file raises UnsafeFileError. Yields the `(st_dev, st_ino)` of the lock descriptor.
    With `blocking=False` a lock held elsewhere raises LockBusy at once, after the descriptor is closed.
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / ".lock"
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | _SAFE_OPEN
    try:
        descriptor = os.open(path, flags, 0o644)
    except OSError as exc:
        if exc.errno in _REFUSED_ERRNOS:
            raise UnsafeFileError(f"{path} is a link, a directory or a FIFO ({exc.strerror})") from exc
        raise
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != 0:
            raise UnsafeFileError(f"{path} is not an empty, unlinked regular file")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusy(f"{path} is locked by another process") from exc
        try:
            yield (info.st_dev, info.st_ino)
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def unlink_if_same(path: Path | str, identity: tuple[int, int], *, dir_fd: int | None = None) -> bool:
    """Remove `path` only when it is a regular file or a symlink whose own lstat `(st_dev, st_ino)` is `identity`.

    A symlink is removed as a link, never its target. Missing, another type or another inode: False and nothing
    removed. OSError propagates. A residual window remains between the lstat and the unlink. With `dir_fd`, `path` is
    a bare name looked up under that directory handle; a name with a separator, `.` or `..` is refused (False).
    """
    if dir_fd is not None:
        name = str(path)
        if not name or os.sep in name or name in (".", ".."):
            return False
    try:
        info = os.lstat(path, dir_fd=dir_fd) if dir_fd is not None else os.lstat(path)
    except FileNotFoundError:
        return False
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)) or (info.st_dev, info.st_ino) != identity:
        return False
    if dir_fd is not None:
        os.unlink(path, dir_fd=dir_fd)
    else:
        Path(path).unlink()
    return True


def _open_temporary(temporary: Path) -> int:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _SAFE_OPEN
    for attempt in (1, 2):
        try:
            return os.open(temporary, flags, 0o644)
        except FileExistsError as exc:
            if attempt == 2:
                raise UnsafeFileError(f"{temporary} keeps reappearing") from exc
            try:
                info = os.lstat(temporary)
            except FileNotFoundError:
                continue
            removable = (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)) and info.st_nlink == 1
            if not removable or not unlink_if_same(temporary, (info.st_dev, info.st_ino)):
                raise UnsafeFileError(f"{temporary} is not a removable leftover") from exc
    raise UnsafeFileError(f"{temporary} cannot be created")  # pragma: no cover


def write_atomic(path: Path, text: str, check: Callable[[], None] | None = None) -> None:
    """Write `text` to `<path>.tmp` (exclusive, no links) and rename it over `path`; `check` runs before the rename."""
    temporary = path.with_name(path.name + ".tmp")
    descriptor = _open_temporary(temporary)
    info = os.fstat(descriptor)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if check is not None:
            check()
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            unlink_if_same(temporary, (info.st_dev, info.st_ino))
        raise


# --------------------------------------------------------------------------- events

class EventLogError(OSError):
    """events.jsonl is not a regular file, or cannot be opened without following a link."""


def check_event_log(state_dir: Path) -> None:
    """Refuse an events.jsonl that is not a regular file. Missing is fine; creates nothing."""
    path = state_dir / "events.jsonl"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        raise EventLogError(f"{path} is not a regular file")
    if info.st_nlink > 1:
        raise EventLogError(f"{path} is hard-linked")


def _append_line(state_dir: Path, line: str) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "events.jsonl"
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
                             | _SAFE_OPEN, 0o644)
    except OSError as exc:
        if exc.errno in _REFUSED_ERRNOS:
            raise EventLogError(f"{path} is a link, a directory or a FIFO without a reader") from exc
        raise
    with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise EventLogError(f"{path} is not a regular file")
        if info.st_nlink != 1:
            raise EventLogError(f"{path} is hard-linked")
        handle.write(line)


def append_event(state_dir: Path, event: dict) -> None:
    _append_line(state_dir, json.dumps(event, ensure_ascii=False) + "\n")


def append_ascii_event(state_dir: Path, event: dict) -> None:
    """One ASCII JSON line in events.jsonl: the only ASCII event writer. Takes no lock; the caller holds `locked`."""
    _append_line(state_dir, json.dumps(event, ensure_ascii=True) + "\n")


def _open_event_log(state_dir: Path) -> int | None:
    """Open events.jsonl read-only without following a link or blocking on a FIFO; None when it is missing.

    A link, a directory or a non-regular file raises EventLogError. Creates, locks and waits for nothing.
    """
    path = state_dir / "events.jsonl"
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _SAFE_OPEN)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in _REFUSED_ERRNOS:
            raise EventLogError(f"{path} is a link, a directory or a FIFO without a writer") from exc
        raise
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise EventLogError(f"{path} is not a regular file")
    return descriptor


def read_events(state_dir: Path) -> list[dict]:
    descriptor = _open_event_log(state_dir)
    if descriptor is None:
        return []
    with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
        text = handle.read()
    events = []
    for line in text.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def read_events_tail(state_dir: Path, max_bytes: int) -> tuple[list[dict], bool]:
    """Events of the last `max_bytes` of events.jsonl plus whether the file was larger than that.

    Same line splitting as `read_events`. When the file is truncated, everything through the first newline of the
    window is dropped at byte level, so a cut line (or a line that starts exactly at the window start) never
    reaches the parser. OSError and UnicodeDecodeError propagate (EventLogError for a non-regular file); a
    missing file is `([], False)`.
    """
    descriptor = _open_event_log(state_dir)
    if descriptor is None:
        return [], False
    with os.fdopen(descriptor, "rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        truncated = size > max_bytes
        handle.seek(max(size - max_bytes, 0))
        raw = handle.read(max_bytes)
    if truncated:
        newline = raw.find(b"\n")
        raw = b"" if newline < 0 else raw[newline + 1:]
    events = []
    for line in raw.decode("utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events, truncated


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- budgets

def active_rules(lessons: str) -> str:
    match = re.search(r"^## Active Rules\s*$", lessons, re.M)
    if match is None:
        return ""
    following = re.search(r"^## ", lessons[match.end():], re.M)
    return lessons[match.end(): match.end() + following.start() if following else len(lessons)]


def kb(text: str) -> float:
    return len(text.encode("utf-8")) / 1024


def budget_problems(state_dir: Path, config: dict) -> list[str]:
    limits = budgets(config)
    problems: list[str] = []

    def over(label: str, value: float, key: str, unit: str = " KB", fix: str = "") -> None:
        if value > limits[key]:
            shown = f"{value:.1f}" if unit == " KB" else f"{int(value)}"
            problems.append(f"budget: {label} is {shown}{unit} (budgets.{key} = {limits[key]}){'. ' + fix if fix else ''}")

    handoff = state_dir / "handoff.md"
    if handoff.exists():
        text = handoff.read_text(encoding="utf-8")
        parts = sections(text)
        over("handoff.md", kb(text), "handoff_kb", fix="Slice specs belong in slices/slice-<id>.md, not in the handoff")
        over("handoff §1 User Story", kb(parts.get("1", "")), "story_kb")
        over("handoff §3 Technical Plan", kb(parts.get("3", "")), "plan_kb", fix="Keep only approach, slice table, AC traceability and risks")
        planned = [row for row in slice_rows(parts.get("3", "")) if not str(row.get("#", "")).lower().startswith("fix")]
        over("slices in the story", len(planned), "story_slices", unit="", fix="Split the story (epic) into smaller stories")
        long_lines = [l for l in parts.get("4", "").splitlines() if l.startswith("- ") and len(l) > limits["log_line_chars"]]
        if long_lines:
            problems.append(f"budget: {len(long_lines)} Execution Log lines exceed {limits['log_line_chars']} chars "
                            "(budgets.log_line_chars). Write them with `masflow.py log`")
    for spec in sorted((state_dir / "slices").glob("slice-*.md")) if (state_dir / "slices").is_dir() else []:
        over(f"slices/{spec.name}", kb(spec.read_text(encoding="utf-8")), "slice_spec_kb", fix="Specify contracts and tests, not code")
    lessons = state_dir / "lessons.md"
    if lessons.exists():
        rules = active_rules(lessons.read_text(encoding="utf-8"))
        count = len([l for l in rules.splitlines() if re.match(r"^\s*(?:[-*]|\d+\.)\s+\S", l) and "(none yet)" not in l])
        over("lessons.md Active Rules", count, "active_rules", unit=" rules", fix="Retire, merge or graduate rules to a deterministic check")
        over("lessons.md Active Rules", kb(rules), "active_rules_kb")
    return problems


# --------------------------------------------------------------------------- archive

def archive_story(state_dir: Path, template: str, story: str | None) -> Path:
    """Move handoff.md and slices/ to archive/<story>/ and reset the handoff to the idle template."""
    if not story:
        raise ValueError("the handoff has no story to archive (already idle)")
    safe = re.sub(r"[^\w.-]+", "-", str(story)).strip("-") or "story"
    target = state_dir / "archive" / safe
    if target.exists():
        target = state_dir / "archive" / f"{safe}-{datetime.now():%Y%m%d-%H%M%S}"
    target.mkdir(parents=True)
    shutil.move(str(state_dir / "handoff.md"), str(target / "handoff.md"))
    if (state_dir / "slices").is_dir():
        shutil.move(str(state_dir / "slices"), str(target / "slices"))
    (state_dir / "handoff.md").write_text(template, encoding="utf-8")
    return target
