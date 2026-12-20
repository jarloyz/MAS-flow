"""Apply a map split: archive the original, create the area files, replace the document with its index, and undo all of it when a step fails.

Order: refusals, the state lock (never waited for), the archive, the area files, the index last, a final inspect. Every file and
directory this module creates is recorded by `(st_dev, st_ino)` at creation, so a rollback removes only what it made."""
from __future__ import annotations

import logging
import os
import re
import stat
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from typing import Callable, Collection, Mapping

import areafiles
import gitops
import mapsplit
import state
import statebudget

LOG = logging.getLogger(__name__)

MANUAL_STEPS = "docs/area-files.md, section Split steps"
_ARCHIVE_DIR = "areas_archive"
_AREAS_DIR = "areas"
_HANDOFF = "handoff.md"
_HANDOFF_CAP = 65536
_SHOWN = 200
_TODAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC

Identity = tuple[int, int]


class _Failed(Exception):
    """A step of the apply failed or its result did not hold; the message is already printable."""


def _ascii(value: object) -> str:
    return ascii(str(value))[1:-1][:_SHOWN]


def _identity(info: os.stat_result) -> Identity:
    return (info.st_dev, info.st_ino)


class _Journal:
    """What this run created: directories by relative path, the archive file and the area files, each with its identity."""

    def __init__(self) -> None:
        self.dirs: dict[str, Identity] = {}
        self.archive: Identity | None = None
        self.files: list[tuple[str, Identity]] = []


def _create_file(dir_fd: int, name: str, data: bytes, record: Callable[[Identity], None]) -> None:
    """Create `name` under `dir_fd` exclusively, never through a link; its identity is recorded before any byte is written."""
    descriptor = os.open(name, _FILE_FLAGS, 0o644, dir_fd=dir_fd)
    try:
        record(_identity(os.fstat(descriptor)))
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view):]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _ensure_dir(parent_fd: int, name: str, key: str, journal: _Journal) -> int:
    """A no-follow descriptor of the directory `name`, created (and recorded) when it is absent."""
    created = True
    try:
        os.mkdir(name, 0o755, dir_fd=parent_fd)
    except FileExistsError:
        created = False
    descriptor = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    if created:
        journal.dirs[key] = _identity(os.fstat(descriptor))
    return descriptor


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _handoff_reason(state_dir: Path) -> str:
    try:
        _, raw = statebudget.read_capped(state_dir / _HANDOFF, _HANDOFF_CAP)
        meta, _ = state.split_front_matter(raw.decode("utf-8"))
    except (OSError, ValueError):
        return f"{_HANDOFF} cannot be read, so it is not known that no story is in progress"
    if "story" not in meta or meta["story"] is not None or meta.get("status") != "idle":
        return "a story is in progress (the handoff is not idle)"
    return ""


def _directory_reasons(state_dir: Path, stem: str, archive_name: str) -> list[str]:
    reasons: list[str] = []
    lock = _lstat(state_dir / ".lock")
    if lock is not None and not stat.S_ISREG(lock.st_mode):
        reasons.append(".lock is not a regular file")
    for relative in (_AREAS_DIR, f"{_AREAS_DIR}/{stem}", _ARCHIVE_DIR):
        info = _lstat(state_dir / relative)
        if info is not None and not stat.S_ISDIR(info.st_mode):
            reasons.append(f"{relative} is a link or not a directory")
            return reasons
    if _lstat(state_dir / _AREAS_DIR / stem) is not None and os.listdir(state_dir / _AREAS_DIR / stem):
        reasons.append(f"{_AREAS_DIR}/{stem} is not empty")
    if _lstat(state_dir / _ARCHIVE_DIR / archive_name) is not None:
        reasons.append(f"{_ARCHIVE_DIR}/{archive_name} already exists")
    return reasons


def _preconditions(state_dir: Path, name: str, archive_name: str, projects: Mapping[str, Path]) -> list[str]:
    """Every reason the apply must not start; evaluated before the lock and again under it."""
    info = _lstat(state_dir)
    if info is None or not stat.S_ISDIR(info.st_mode):
        return ["the state directory is not a real directory"]
    reasons = [reason for reason in (_handoff_reason(state_dir),) if reason]
    try:
        reasons += _directory_reasons(state_dir, Path(name).stem, archive_name)
        if not reasons:
            found = areafiles.inspect(state_dir, projects)["problems"]
            reasons += [f"areafiles.inspect: {_ascii(problem)}" for problem in found[:5]]
            if len(found) > 5:
                reasons.append(f"areafiles.inspect: {len(found) - 5} more problems not listed")
    except OSError as exc:
        reasons.append(f"cannot inspect the state directory: {_ascii(exc.strerror or type(exc).__name__)}")
    return reasons


def _rejected(reason: str, problems: list[str] | None = None, status: str = "rejected", data: dict | None = None) -> dict:
    listed = problems if problems is not None else [reason]
    LOG.warning("map split %s: %s", status, reason)
    return gitops.envelope(status, reason, {**(data or {}), "problems": listed}, f"map split {status}: {reason}")


def _read_document(path: Path) -> tuple[bytes, Identity]:
    _, raw = statebudget.read_capped(path, statebudget.READ_CAP)
    return raw, _identity(os.lstat(path))


def _remove_dir(parent_fd: int, name: str, expected: Identity) -> str:
    """"" when the directory was removed or is gone, else why it was left; only a directory of the recorded identity is removed."""
    try:
        descriptor = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except FileNotFoundError:
        return ""
    except OSError as exc:
        return f"{name}: {_ascii(exc.strerror)}"
    try:
        if _identity(os.fstat(descriptor)) != expected:
            return f"{name}: replaced by another directory, left in place"
    finally:
        os.close(descriptor)
    try:
        os.rmdir(name, dir_fd=parent_fd)
    except OSError as exc:
        return f"{name}: not removed ({_ascii(exc.strerror)})"
    return ""


def _open_known(parent_fd: int, name: str, key: str, journal: _Journal, left: list[str]) -> int | None:
    """A descriptor of `name` when it is the directory this run recorded or an earlier one; None (reported) when it was swapped."""
    try:
        descriptor = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        left.append(f"{key}: {_ascii(exc.strerror)}")
        return None
    expected = journal.dirs.get(key)
    if expected is not None and _identity(os.fstat(descriptor)) != expected:
        os.close(descriptor)
        left.append(f"{key}: replaced by another directory, left in place")
        return None
    return descriptor


def _rollback(state_dir: Path, name: str, prepared: mapsplit.Prepared, archive_name: str, journal: _Journal) -> list[str]:
    """Undo what the journal recorded; the list of what is still on disk (empty when the tree is as before)."""
    left: list[str] = []
    stem = Path(name).stem
    document = state_dir / name
    index_bytes = prepared.layout.index_text.encode("utf-8")
    try:
        current, _ = _read_document(document)
    except (OSError, ValueError) as exc:
        return [f"{name}: cannot be read to decide on a restore ({_ascii(exc)}); every other file was left in place"]
    if current == index_bytes:
        def ours() -> None:
            now, _ = _read_document(document)
            if now != index_bytes:
                raise _Failed("the document is no longer the index this run wrote")

        try:
            state.write_atomic(document, prepared.raw.decode("utf-8"), check=ours)
            restored, _ = _read_document(document)
            if restored != prepared.raw:
                raise _Failed("the document read back differs from the original")
        except (OSError, ValueError, _Failed) as exc:
            return [f"{name}: still holds the index, restore failed ({_ascii(exc)}); the archive and the area files were kept"]
    elif current != prepared.raw:
        return [f"{name}: holds neither the original nor the index; every other file was left in place"]
    with ExitStack() as stack:
        try:
            root = os.open(state_dir, _DIR_FLAGS)
        except OSError as exc:
            return [f"state directory cannot be opened for the cleanup ({_ascii(exc.strerror)})"]
        stack.callback(os.close, root)
        areas = _open_known(root, _AREAS_DIR, _AREAS_DIR, journal, left)
        stem_fd = None
        if areas is not None:
            stack.callback(os.close, areas)
            stem_fd = _open_known(areas, stem, f"{_AREAS_DIR}/{stem}", journal, left)
        if stem_fd is not None:
            stack.callback(os.close, stem_fd)
            for file_name, identity in journal.files:
                if file_name.startswith(f"{_AREAS_DIR}/") and not _remove_file(stem_fd, file_name.rpartition("/")[2], identity):
                    left.append(f"{file_name}: another file is there now, left in place")
            if f"{_AREAS_DIR}/{stem}" in journal.dirs:
                _record(left, _remove_dir(areas, stem, journal.dirs[f"{_AREAS_DIR}/{stem}"]))
        if areas is not None and _AREAS_DIR in journal.dirs:
            _record(left, _remove_dir(root, _AREAS_DIR, journal.dirs[_AREAS_DIR]))
        if left:
            return left + [f"{_ARCHIVE_DIR}/{archive_name}: kept because the rollback is incomplete"] * (journal.archive is not None)
        archive_dir = _open_known(root, _ARCHIVE_DIR, _ARCHIVE_DIR, journal, left)
        if archive_dir is not None:
            stack.callback(os.close, archive_dir)
            if journal.archive is not None and not _remove_file(archive_dir, archive_name, journal.archive):
                left.append(f"{_ARCHIVE_DIR}/{archive_name}: another file is there now, left in place")
            if _ARCHIVE_DIR in journal.dirs and not left:
                _record(left, _remove_dir(root, _ARCHIVE_DIR, journal.dirs[_ARCHIVE_DIR]))
    return left


def _record(left: list[str], reason: str) -> None:
    if reason:
        left.append(reason)


def _remove_file(dir_fd: int, name: str, identity: Identity) -> bool:
    """True when the file is gone: removed by its recorded identity, or never there."""
    try:
        if state.unlink_if_same(name, identity, dir_fd=dir_fd):
            return True
        os.lstat(name, dir_fd=dir_fd)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _write_all(state_dir: Path, name: str, prepared: mapsplit.Prepared, archive_name: str, journal: _Journal,
               projects: Mapping[str, Path]) -> dict:
    """The writes of steps 3 to 6; raises on any failure and leaves the cleanup to the caller."""
    stem = Path(name).stem
    layout = prepared.layout
    document = state_dir / name
    with ExitStack() as stack:
        root = os.open(state_dir, _DIR_FLAGS)
        stack.callback(os.close, root)
        archive_dir = _ensure_dir(root, _ARCHIVE_DIR, _ARCHIVE_DIR, journal)
        stack.callback(os.close, archive_dir)
        _create_file(archive_dir, archive_name, prepared.raw, lambda identity: setattr(journal, "archive", identity))
        size, copy = statebudget.read_capped(archive_name, statebudget.READ_CAP, dir_fd=archive_dir)
        if copy != prepared.raw or size != len(prepared.raw):
            raise _Failed("the archive copy read back differs from the original")
        areas = _ensure_dir(root, _AREAS_DIR, _AREAS_DIR, journal)
        stack.callback(os.close, areas)
        stem_fd = _ensure_dir(areas, stem, f"{_AREAS_DIR}/{stem}", journal)
        stack.callback(os.close, stem_fd)
        for area in layout.areas:
            file_name = f"{area.name}.md"
            _create_file(stem_fd, file_name, area.text.encode("utf-8"),
                         lambda identity, label=f"{_AREAS_DIR}/{file_name}": journal.files.append((label, identity)))

    def unchanged() -> None:
        raw, identity = _read_document(document)
        if raw != prepared.raw or identity != prepared.identity:
            raise _Failed(f"{name} changed while the split was running")

    state.write_atomic(document, layout.index_text, check=unchanged)
    report = areafiles.inspect(state_dir, projects)
    if report["problems"]:
        shown = "; ".join(_ascii(problem) for problem in report["problems"][:3])
        raise _Failed(f"the result does not pass areafiles.inspect: {shown}")
    return report


def apply(state_dir: Path, name: str, plan_path: Path, projects: Mapping[str, Path], config: dict, *, today: str | None = None) -> dict:
    """Split `name` into its index and area files as `plan_path` says, or change nothing; a result envelope."""
    state_dir = Path(state_dir)
    if name == "core_architecture.md":
        return _rejected(f"core_architecture.md is split by hand, never by this command: see {MANUAL_STEPS}")
    today = today or date.today().isoformat()
    if not _TODAY.fullmatch(today):
        return _rejected("today: not a YYYY-MM-DD date")
    archive_name = f"{Path(name).stem}.original-{today}.md"
    try:
        prepared = mapsplit.prepare(state_dir, name, plan_path, projects, config)
    except mapsplit.MapSplitError as exc:
        return _rejected(f"split plan refused: {len(exc.problems)} problem(s)", exc.problems)
    if prepared.status == "rejected":
        return _rejected("the split exceeds a strict budget", prepared.layout.report["over_budget"])
    reasons = _preconditions(state_dir, name, archive_name, projects)
    if reasons:
        return _rejected(f"split refused: {reasons[0]}", reasons)
    journal = _Journal()
    try:
        with state.locked(state_dir, blocking=False):
            try:
                raw, identity = mapsplit.read_document(state_dir, name)
            except mapsplit.MapSplitError as exc:
                return _rejected("the document changed before the lock was taken", exc.problems)
            if (raw, identity) != (prepared.raw, prepared.identity):
                return _rejected("the document changed before the lock was taken")
            reasons = _preconditions(state_dir, name, archive_name, projects)
            if reasons:
                return _rejected(f"split refused under the lock: {reasons[0]}", reasons)
            try:
                report = _write_all(state_dir, name, prepared, archive_name, journal, projects)
            except BaseException as exc:
                left = _rollback(state_dir, name, prepared, archive_name, journal)
                cause = _ascii(exc) or type(exc).__name__
                LOG.error("map split of %s failed (%s); %s", name, cause, "rolled back" if not left else f"left: {left}")
                if not isinstance(exc, Exception):
                    raise
                if left:
                    return _rejected(f"split failed ({cause}) and the rollback is incomplete", left, "needs_human",
                                     {"archive": f"{_ARCHIVE_DIR}/{archive_name}"})
                return _rejected(f"split failed and was rolled back: {cause}")
    except state.LockBusy:
        return _rejected("state lock is held")
    except state.UnsafeFileError as exc:
        return _rejected(f"split refused: {_ascii(exc)}")
    layout = prepared.layout
    status = "warnings" if prepared.status == "warnings" or report["warnings"] else "success"
    data = {
        "document": name,
        "archive": f"{_ARCHIVE_DIR}/{archive_name}",
        "areas": [{"name": f"{_AREAS_DIR}/{Path(name).stem}/{a.name}.md", "bytes": len(a.text.encode("utf-8"))} for a in layout.areas],
        "index_bytes": len(layout.index_text.encode("utf-8")),
        "warnings": list(report["warnings"]),
        "budget": layout.report,
    }
    LOG.info("map split applied: %s into %d areas, archive %s", name, len(layout.areas), archive_name)
    return gitops.envelope(status, f"{name} split into {len(layout.areas)} area(s); the original is in {data['archive']}", data,
                           f"map split applied {name}: {len(layout.areas)} areas")
