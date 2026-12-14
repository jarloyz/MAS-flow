"""
MAS-Flow card store: one Markdown file per board card under `<root>/` (open) or `<root>/archive/` (done).

A card is a flat front matter block (`id`, `title`, `status`, then FIELDS, then unknown keys) followed by a free
body whose dated notes are append-only. Pure text functions (codec, `set_field`, `append_note`) plus `CardStore`,
which reads without a lock and writes under one lock per store root, atomically, refusing symlinks. Everything
fails closed: a card that does not parse, or sits in the wrong place, is a `CardError`, never a guess.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import stat
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

import hygiene
import state

LOG = logging.getLogger("masflow.cardstore")

OPEN_STATUSES = ("inbox", "ready", "in_progress", "blocked")
STATUSES = OPEN_STATUSES + ("done",)
FIELDS = ("cap", "track", "epic", "after", "owner", "next", "review", "closes",
          "sev", "phase", "wait", "touches", "files", "footprint", "group", "size", "prio", "blocks", "classified")
SETTABLE = ("title",) + FIELDS
NOTE_PREFIX = "  - "
ARCHIVE_DIR = "archive"
LOCK_NAME = ".lock"

_REQUIRED = ("id", "title", "status")
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_NEW_ID = re.compile(r"[A-Za-z0-9_.+-]+")
_LINE_SEPARATORS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85  ")


class CardError(RuntimeError):
    """A card or the store is not in a state the tool may read or write."""


# --------------------------------------------------------------------------- codec

def bad_text(value: str) -> str | None:
    """Cause when `value` holds a character that splits a line or a control character, else None."""
    for char in value:
        if char in _LINE_SEPARATORS:
            return f"line separator U+{ord(char):04X}"
        if unicodedata.category(char) == "Cc":
            return f"control character U+{ord(char):04X}"
    return None


def _require_clean(value: str, what: str) -> None:
    cause = bad_text(value)
    if cause:
        raise CardError(f"{what} has a {cause}")


def decode_value(raw: str) -> str | None:
    raw = raw.strip()
    if raw in ("", "null", "~"):
        return None
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        try:
            decoded = json.loads(raw)
        except ValueError as exc:
            raise CardError(f"bad double-quoted value {raw!r}: {exc}") from exc
        if not isinstance(decoded, str):
            raise CardError(f"bad double-quoted value {raw!r}")
        return decoded
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw


def encode_value(value: str) -> str:
    _require_clean(value, "value")
    if decode_value(value) == value:
        return value
    return json.dumps(value, ensure_ascii=False)


@dataclass(frozen=True)
class Card:
    id: str
    title: str
    status: str
    fields: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)
    body: str = ""

    def to_render(self) -> dict:
        return {"id": self.id, "title": self.title, "status": self.status,
                "fields": dict(self.fields), "body": self.body}


def _split(text: str) -> tuple[list[str], int]:
    if not text.startswith("---\n"):
        raise CardError("card has no front matter")
    lines = text.split("\n")
    for index in range(1, len(lines)):
        if lines[index] == "---":
            return lines, index
    raise CardError("card front matter is not closed")


def parse_card(text: str) -> Card:
    lines, close = _split(text)
    values: dict[str, str | None] = {}
    for line in lines[1:close]:
        cause = bad_text(line)
        if cause:
            raise CardError(f"front matter has a {cause}")
        if not line.strip() or line.startswith("#"):
            continue
        key, colon, raw = line.partition(":")
        if not colon or not _KEY.fullmatch(key):
            raise CardError(f"bad front matter line {line!r}")
        if key in values:
            raise CardError(f"duplicate front matter key {key!r}")
        values[key] = decode_value(raw)
    for key in _REQUIRED:
        if key not in values:
            raise CardError(f"front matter has no {key!r}")
    if not values["id"]:
        raise CardError("front matter id is empty")
    if values["status"] not in STATUSES:
        raise CardError(f"bad status {values['status']!r}")
    return Card(
        id=values["id"],
        title=values["title"] or "",
        status=values["status"],
        fields={key: values[key] for key in FIELDS if values.get(key) is not None},
        extra={key: value or "" for key, value in values.items() if key not in _REQUIRED + FIELDS},
        body="\n".join(lines[close + 1:]),
    )


def format_card(card_id: str, title: str, status: str, fields: dict, body: str = "",
                extra: dict | None = None) -> str:
    extra = extra or {}
    if not card_id:
        raise CardError("card id is empty")
    if status not in STATUSES:
        raise CardError(f"bad status {status!r}")
    unknown = [key for key in fields if key not in FIELDS]
    if unknown:
        raise CardError(f"unknown card fields {unknown}")
    for key in extra:
        if not _KEY.fullmatch(key) or key in _REQUIRED + FIELDS:
            raise CardError(f"bad extra key {key!r}")
    pairs = [("id", card_id), ("title", title), ("status", status)]
    pairs += [(key, fields[key]) for key in FIELDS if fields.get(key) is not None]
    pairs += [(key, value) for key, value in extra.items()]
    return "---\n" + "".join(f"{key}: {encode_value(value)}\n" for key, value in pairs) + "---\n" + body


def set_field(text: str, key: str, value: str | None) -> str:
    """Replace (or insert before the closing `---`) one front matter line; every other byte is unchanged."""
    if key not in SETTABLE + ("status",):
        raise CardError(f"field {key!r} cannot be set")
    parse_card(text)
    if key == "status" and value not in STATUSES:
        raise CardError(f"bad status {value!r}")
    rendered = f"{key}: null" if value is None else f"{key}: {encode_value(value)}"
    lines, close = _split(text)
    for index in range(1, close):
        if lines[index].partition(":")[0] == key and ":" in lines[index]:
            lines[index] = rendered
            break
    else:
        lines.insert(close, rendered)
    return "\n".join(lines)


def append_note(text: str, note: str, day: str) -> str:
    if not note.strip() or not day.strip():
        raise CardError("note and day must not be empty")
    _require_clean(note, "note")
    _require_clean(day, "day")
    return text + ("" if text.endswith("\n") else "\n") + NOTE_PREFIX + day + " " + note + "\n"


def valid_new_id(card_id: str) -> bool:
    return bool(_NEW_ID.fullmatch(card_id)) and not card_id.startswith("-")


def file_name(card_id: str) -> str:
    return hygiene.card_archive_name(hygiene.card_key(card_id))


# --------------------------------------------------------------------------- store

def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


class CardStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._held = False
        self._lock_identity: tuple[int, int] | None = None
        self._session = False

    # paths ------------------------------------------------------------------

    @property
    def archive_dir(self) -> Path:
        return self.root / ARCHIVE_DIR

    def live_path(self, card_id: str) -> Path:
        return self.root / file_name(card_id)

    def archive_path(self, card_id: str) -> Path:
        return self.archive_dir / file_name(card_id)

    def _check_dir(self, path: Path) -> bool:
        info = _lstat(path)
        if info is None:
            return False
        if not stat.S_ISDIR(info.st_mode):
            raise CardError(f"{path} must be a real directory (not a symlink or a file)")
        return True

    def _check_tree(self) -> None:
        if self._check_dir(self.root):
            self._check_dir(self.archive_dir)
            info = _lstat(self.root / LOCK_NAME)
            if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != 0):
                raise CardError(f"{self.root / LOCK_NAME} must be an empty, unlinked regular file")

    def _same_directories(self, identity: dict[Path, tuple[int, int]]) -> bool:
        """True only if root and archive/ are still the real directories recorded (never follows a swapped path)."""
        if len(identity) != 2:
            return False
        for directory, expected in identity.items():
            try:
                info = os.lstat(directory)
            except OSError:
                return False
            if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != expected:
                return False
        return True

    # reads (no lock, nothing created) ---------------------------------------

    def find(self, card_id: str) -> Path | None:
        if not self._check_dir(self.root):
            return None
        hits = []
        for path in (self.live_path(card_id), self.archive_path(card_id)):
            if path.parent == self.archive_dir and not self._check_dir(self.archive_dir):
                continue
            info = _lstat(path)
            if info is None:
                continue
            if not stat.S_ISREG(info.st_mode):
                raise CardError(f"{path} is not a regular file")
            hits.append(path)
        if len(hits) > 1:
            raise CardError(f"card {card_id!r} exists both live and archived")
        return hits[0] if hits else None

    def _load(self, path: Path) -> tuple[Card, str]:
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as exc:
            raise CardError(f"cannot open {path}: {exc}") from exc
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise CardError(f"{path} is not a regular file")
            raw = handle.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CardError(f"{path} is not UTF-8") from exc
        try:
            card = parse_card(text)
        except CardError as exc:
            raise CardError(f"{path}: {exc}") from exc
        if file_name(card.id) != path.name:
            raise CardError(f"{path} holds card {card.id!r}, whose file name is {file_name(card.id)}")
        archived = path.parent == self.archive_dir
        if archived != (card.status == "done"):
            raise CardError(f"{path} is in the wrong place for status {card.status!r}")
        return card, text

    def read(self, card_id: str) -> tuple[Path, Card, str]:
        path = self.find(card_id)
        if path is None:
            raise CardError(f"card {card_id!r} not found")
        card, text = self._load(path)
        if card.id != card_id:
            raise CardError(f"{path} holds card {card.id!r}, not {card_id!r}")
        return path, card, text

    def cards(self, include_archive: bool = False) -> list[tuple[Path, Card]]:
        if not self._check_dir(self.root):
            return []
        directories = [self.root]
        if include_archive and self._check_dir(self.archive_dir):
            directories.append(self.archive_dir)
        found: list[tuple[Path, Card]] = []
        seen: set[str] = set()
        for directory in directories:
            for path in sorted(directory.iterdir()):
                if path.suffix != ".md":
                    continue
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode):
                    raise CardError(f"{path} is a symlink")
                if not stat.S_ISREG(info.st_mode):
                    continue
                if path.name in seen:
                    raise CardError(f"card file {path.name} exists both live and archived")
                seen.add(path.name)
                found.append((path, self._load(path)[0]))
        return found

    # writes -----------------------------------------------------------------

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        """Take the store lock. Inside `session()` a nested call re-checks the lock file and takes no second flock."""
        if self._held:
            if not self._session:
                raise CardError("the store lock is already held")
            self._check_tree()
            info = _lstat(self.root / LOCK_NAME)
            if info is None or (info.st_dev, info.st_ino) != self._lock_identity:
                raise CardError(f"{self.root / LOCK_NAME} was replaced while the store lock was held")
            yield
            return
        self._check_tree()
        entered = False
        try:
            with state.locked(self.root) as identity:
                entered = True
                self._check_tree()
                self._held = True
                self._lock_identity = identity
                try:
                    yield
                finally:
                    self._held = False
                    self._lock_identity = None
        except state.UnsafeFileError as exc:
            if entered:
                raise
            raise CardError(str(exc)) from exc

    @contextlib.contextmanager
    def session(self) -> Iterator[None]:
        """Hold the store lock across several calls: nested `locked()` on this instance re-checks, never re-locks."""
        if self._held:
            raise CardError("the store lock is already held")
        with self.locked():
            self._session = True
            try:
                yield
            finally:
                self._session = False

    def write(self, path: Path, text: str) -> None:
        """Atomic write; the caller holds the lock."""
        if not self._held:
            raise CardError("write needs the store lock")
        if path.parent not in (self.root, self.archive_dir):
            raise CardError(f"{path} is outside the store")
        self._check_tree()
        if path.parent == self.archive_dir:
            self.archive_dir.mkdir(exist_ok=True)
            self._check_dir(self.archive_dir)
        info = _lstat(path)
        if info is not None and not stat.S_ISREG(info.st_mode):
            raise CardError(f"{path} is not a regular file")
        try:
            state.write_atomic(path, text)
        except state.UnsafeFileError as exc:
            raise CardError(str(exc)) from exc

    def _place(self, card: Card) -> Path:
        return self.archive_path(card.id) if card.status == "done" else self.live_path(card.id)

    def create(self, card_id: str, text: str) -> None:
        card = parse_card(text)
        if card.id != card_id:
            raise CardError(f"card text has id {card.id!r}, not {card_id!r}")
        with self.locked():
            if os.path.lexists(self.live_path(card_id)) or os.path.lexists(self.archive_path(card_id)):
                raise CardError(f"a card file named {file_name(card_id)} already exists")
            self.write(self._place(card), text)

    def create_new(self, path: Path, text: str) -> tuple[int, int]:
        """Create-only write; the caller holds the lock. Never replaces: an existing path raises CardError.

        Returns (st_dev, st_ino) of the created file.
        """
        if not self._held:
            raise CardError("create_new needs the store lock")
        if path.parent not in (self.root, self.archive_dir):
            raise CardError(f"{path} is outside the store")
        self._check_tree()
        if path.parent == self.archive_dir:
            self.archive_dir.mkdir(exist_ok=True)
            self._check_dir(self.archive_dir)
        temporary = path.with_name(path.name + ".tmp")
        if os.path.lexists(temporary):
            info = _lstat(temporary)
            if info is None or not stat.S_ISREG(info.st_mode):
                raise CardError(f"{temporary} is not a regular file")
            if not state.unlink_if_same(temporary, (info.st_dev, info.st_ino)):
                raise CardError(f"{temporary} changed while it was removed")
        linked = False
        identity: tuple[int, int] | None = None
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            opened = os.fstat(descriptor)
            identity = (opened.st_dev, opened.st_ino)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(text.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, path, follow_symlinks=False)
            except FileExistsError as exc:
                raise CardError(f"{path} already exists") from exc
            linked = True
            created = os.lstat(path)
            if not state.unlink_if_same(temporary, identity):
                raise CardError(f"{temporary} changed before it was removed")
        except BaseException:
            if identity is not None:
                with contextlib.suppress(OSError):
                    state.unlink_if_same(temporary, identity)
                if linked:
                    with contextlib.suppress(OSError):
                        state.unlink_if_same(path, identity)
            raise
        LOG.info("card file created: %s", path)
        return created.st_dev, created.st_ino

    def _changed(self, card: Card, text: str, change: Callable[[str], str]) -> tuple[Card, str]:
        new_text = change(text)
        new_card = parse_card(new_text)
        if new_card.id != card.id:
            raise CardError("a change must not alter the card id")
        return new_card, new_text

    def _require_card(self, card_id: str) -> None:
        """Lock-free existence check: a missing root or card is refused before anything is created."""
        if self.find(card_id) is None:
            raise CardError(f"card {card_id!r} not found")

    def update(self, card_id: str, change: Callable[[str], str]) -> str:
        self._require_card(card_id)
        with self.locked():
            path, card, text = self.read(card_id)
            new_card, new_text = self._changed(card, text, change)
            if self._place(new_card) != path:
                raise CardError("a change must not move the card between live and archive: use archive")
            self.write(path, new_text)
            return new_text

    def archive(self, card_id: str, change: Callable[[str], str]) -> str:
        return self.archive_many([(card_id, change)])[0]

    def archive_many(self, changes: list[tuple[str, Callable[[str], str]]]) -> list[str]:
        """Archive several live cards under ONE lock; return the new texts in input order.

        Every card is read and every new text computed and checked (status `done`) before anything is
        written, so a refusal, or a `change` that raises, leaves the store untouched. If a write fails,
        (or the post-write tree check fails) the archive copies this call created, and an `archive/` it
        created, are removed and the original error propagates; live files are never touched on failure.
        The rollback runs only while the root and `archive/` still lstat as the same real directories
        (device, inode) recorded before the writes, else it skips every step; each step ignores OSError.
        Every removal is by recorded identity (`state.unlink_if_same`); a swapped file is kept. If a live card
        was swapped, the call raises after the copies were written: earlier cards stay archived, the swapped
        one is live and archived, and `find` refuses it (fail closed).
        Not atomic across files: a crash between the writes and the unlinks leaves a card both live and
        archived, which `find` refuses (no text is lost).
        """
        if not changes:
            raise CardError("nothing to archive")
        ids = [card_id for card_id, _ in changes]
        if len(set(ids)) != len(ids):
            raise CardError("the same card id appears twice")
        for card_id in ids:
            self._require_card(card_id)
        with self.locked():
            plan: list[tuple[Path, str, str, tuple[int, int]]] = []
            for card_id, change in changes:
                path, card, text = self.read(card_id)
                if path.parent == self.archive_dir:
                    raise CardError(f"card {card_id!r} is already archived")
                new_card, new_text = self._changed(card, text, change)
                if new_card.status != "done":
                    raise CardError("an archived card must have status done")
                live = os.lstat(path)
                plan.append((path, card_id, new_text, (live.st_dev, live.st_ino)))
            created: list[tuple[Path, tuple[int, int]]] = []
            made_archive = False
            identity: dict[Path, tuple[int, int]] = {}
            try:
                if not self._check_dir(self.archive_dir):
                    root_info = _lstat(self.root)
                    self.archive_dir.mkdir()
                    made_archive = True
                    archive_info = _lstat(self.archive_dir)
                    if root_info is not None and archive_info is not None:
                        identity[self.root] = (root_info.st_dev, root_info.st_ino)
                        identity[self.archive_dir] = (archive_info.st_dev, archive_info.st_ino)
                    self._check_dir(self.archive_dir)
                else:
                    for directory in (self.root, self.archive_dir):
                        info = _lstat(directory)
                        if info is not None:
                            identity[directory] = (info.st_dev, info.st_ino)
                for _, card_id, new_text, _ in plan:
                    target = self.archive_path(card_id)
                    self.write(target, new_text)
                    copy = _lstat(target)
                    if copy is None or not stat.S_ISREG(copy.st_mode):
                        raise CardError(f"{target} is not a regular file")
                    created.append((target, (copy.st_dev, copy.st_ino)))
                self._check_tree()
            except BaseException:
                if self._same_directories(identity):
                    for target, copy_identity in created:
                        with contextlib.suppress(OSError):
                            state.unlink_if_same(target, copy_identity)
                    if made_archive:
                        with contextlib.suppress(OSError):
                            self.archive_dir.rmdir()
                else:
                    LOG.warning("archive_many rollback skipped: %s or %s changed identity", self.root,
                                self.archive_dir)
                raise
            for path, card_id, _, live_identity in plan:
                if not state.unlink_if_same(path, live_identity):
                    raise CardError(f"live card {card_id!r} changed before it was removed")
            return [new_text for _, _, new_text, _ in plan]
