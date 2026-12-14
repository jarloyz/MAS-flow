"""
MAS-Flow card index: a derived SQLite database (`<state>/index.sqlite`) built from the card files.

The cards stay the source of truth; the index is rebuilt whenever it does not match the cards (digest) or its schema
was altered. It is never written with `state.write_atomic`: a build goes to a private `0o700` temporary directory, is
checked and replaced atomically, and a failed build leaves the previous index and no temporary behind. Nothing under
`cards/` is ever written. The index is opened read-only, immutable and with the untrusted-schema features off. It
fails closed (`needs_human`) on an unmigrated board, an old SQLite, no FTS5 or an index path that is not a file.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

import board
import boardview
import cardgraph
import state
from cardstore import ARCHIVE_DIR, Card, CardError, CardStore

LOG = logging.getLogger("masflow.cardindex")

INDEX_NAME = "index.sqlite"
TEMP_PREFIX = "index.sqlite.tmp-"
OWNER_LOCK = ".lock"
TEMP_NAME = re.compile(r"index\.sqlite\.tmp-[a-z0-9_]{8}")
SCHEMA_VERSION = "1"
MIN_SQLITE = (3, 31, 0)
COUNT_TABLES = ("cards", "files", "edges", "groups", "fts")
GROUP_KINDS = ("group", "epic")

_SCHEMA = (
    "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE cards(id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL, "
    "archived INTEGER NOT NULL, cap TEXT, fields TEXT NOT NULL)",
    "CREATE TABLE files(card_id TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY(card_id, path))",
    "CREATE TABLE edges(src TEXT NOT NULL, dst TEXT NOT NULL, kind TEXT NOT NULL, external INTEGER NOT NULL, "
    "PRIMARY KEY(src, dst, kind))",
    "CREATE TABLE groups(kind TEXT NOT NULL, name TEXT NOT NULL, card_id TEXT NOT NULL, "
    "PRIMARY KEY(kind, name, card_id))",
    "CREATE VIRTUAL TABLE fts USING fts5(id UNINDEXED, title, notes)",
)


class IndexRefusal(Exception):
    """The index cannot be used or built; `status` is the envelope status (`needs_human` or `error`)."""

    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class IndexState:
    path: Path
    rebuilt: bool
    digest: str
    cards: tuple[Card, ...]
    archived: frozenset[str]


def fts5_available() -> bool:
    """True when this SQLite has FTS5 with `bm25()` and `MATCH ?`."""
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE probe USING fts5(body)")
            conn.execute("INSERT INTO probe(body) VALUES (?)", ("probe text",))
            conn.execute("SELECT bm25(probe) FROM probe WHERE probe MATCH ?", ("probe",)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return True


def _is_archived(path: Path) -> bool:
    return Path(path).parent.name == ARCHIVE_DIR


def digest(entries: list[tuple[Path, Card]]) -> str:
    """sha256 of the schema version and of every card's content (archive flag included), ordered by id."""
    rows = [
        {"id": card.id, "title": card.title, "status": card.status, "archived": _is_archived(path),
         "fields": card.fields, "extra": card.extra, "body": card.body}
        for path, card in sorted(entries, key=lambda entry: entry[1].id)
    ]
    text = json.dumps([SCHEMA_VERSION, rows], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _line(text: str) -> str:
    return " ".join(str(text).split())[:240]


def _harden(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA trusted_schema=OFF")
    setconfig = getattr(conn, "setconfig", None)
    flag = getattr(sqlite3, "SQLITE_DBCONFIG_DEFENSIVE", None)
    if setconfig is not None and flag is not None:
        setconfig(flag, True)


def _create_schema(conn: sqlite3.Connection) -> None:
    for statement in _SCHEMA:
        conn.execute(statement)


def _schema_rows(conn: sqlite3.Connection) -> list[tuple]:
    return conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()


def _verified(conn: sqlite3.Connection, expect_digest: str) -> bool:
    """True when the schema is exactly the one this module creates and `meta` holds this version and digest."""
    try:
        reference = sqlite3.connect(":memory:")
        try:
            _create_schema(reference)
            wanted = _schema_rows(reference)
        finally:
            reference.close()
        if _schema_rows(conn) != wanted:
            return False
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    except sqlite3.Error:
        return False
    return meta.get("schema_version") == SCHEMA_VERSION and meta.get("digest") == expect_digest


def _ro_uri(path: Path) -> str:
    return Path(os.path.abspath(path)).as_uri() + "?mode=ro&immutable=1"


def _require_regular(path: Path) -> None:
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise IndexRefusal("needs_human", f"{path} must be a regular file (not a symlink)")


def connect_ro(path: Path, expect_digest: str) -> sqlite3.Connection:
    """Read-only, immutable connection to a regular index file whose schema and digest are the expected ones."""
    _require_regular(path)
    conn = sqlite3.connect(_ro_uri(path), uri=True)
    try:
        _harden(conn)
        if not _verified(conn, expect_digest):
            raise IndexRefusal("error", "index changed after build; re-run")
    except BaseException:
        conn.close()
        raise
    return conn


def _fill(conn: sqlite3.Connection, entries: list[tuple[Path, Card]], expect_digest: str) -> None:
    nodes = [{"id": card.id, "fields": {**card.extra, **card.fields}} for _, card in entries]
    conn.executemany("INSERT INTO meta(key, value) VALUES (?, ?)",
                     [("schema_version", SCHEMA_VERSION), ("digest", expect_digest)])
    for path, card in entries:
        merged = {**card.extra, **card.fields}
        cap = merged.get("cap")
        conn.execute(
            "INSERT INTO cards(id, title, status, archived, cap, fields) VALUES (?, ?, ?, ?, ?, ?)",
            (card.id, card.title, card.status, int(_is_archived(path)), cap if isinstance(cap, str) else None,
             json.dumps(merged, sort_keys=True, ensure_ascii=False)),
        )
        conn.executemany("INSERT OR IGNORE INTO files(card_id, path) VALUES (?, ?)",
                         [(card.id, item) for item in cardgraph.footprint(merged)])
        for kind in GROUP_KINDS:
            value = merged.get(kind)
            if isinstance(value, str) and value.strip():
                conn.execute("INSERT OR IGNORE INTO groups(kind, name, card_id) VALUES (?, ?, ?)",
                             (kind, value.strip(), card.id))
        conn.execute("INSERT INTO fts(id, title, notes) VALUES (?, ?, ?)", (card.id, card.title, card.body))
    internal, external = cardgraph.edges(nodes)
    conn.executemany("INSERT INTO edges(src, dst, kind, external) VALUES (?, ?, ?, 0)",
                     [(edge["from"], edge["to"], edge["kind"]) for edge in internal])
    conn.executemany("INSERT INTO edges(src, dst, kind, external) VALUES (?, ?, ?, 1)",
                     [(edge["card"], edge["target"], edge["kind"]) for edge in external])


def _is_single_regular(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _cleanup(tmp: Path | None) -> None:
    """Remove the data files, the owner lock and the directory; runs while the builder still holds the owner lock."""
    if tmp is None:
        return
    for name in (INDEX_NAME, INDEX_NAME + "-journal", OWNER_LOCK):
        try:
            os.lstat(tmp / name)
        except FileNotFoundError:
            continue
        except OSError as exc:
            LOG.warning("index temporary %s not inspected: %s", tmp / name, exc)
            continue
        try:
            os.unlink(tmp / name)
        except OSError as exc:
            LOG.warning("index temporary %s not removed: %s", tmp / name, exc)
    try:
        os.rmdir(tmp)
    except FileNotFoundError:
        pass
    except OSError as exc:
        LOG.warning("index temporary directory %s not removed: %s", tmp, exc)


def _require_owner_lock(tmp: Path, owner: tuple[int, int]) -> None:
    """The lock the builder holds must still be the file named `.lock` in its directory (no sweeper won the race)."""
    try:
        info = os.lstat(tmp / OWNER_LOCK)
    except OSError as exc:
        raise IndexRefusal("needs_human", f"{tmp} was swept before its owner lock was taken; re-run") from exc
    if (info.st_dev, info.st_ino) != owner:
        raise IndexRefusal("needs_human", f"{tmp} owner lock was replaced before it was taken; re-run")


def _has_serialize() -> bool:
    return hasattr(sqlite3.Connection, "serialize")


def _populate(conn: sqlite3.Connection, entries: list[tuple[Path, Card]], expect_digest: str) -> None:
    _harden(conn)
    _create_schema(conn)
    _fill(conn, entries, expect_digest)
    conn.commit()


def _write_serialized(descriptor: int, entries: list[tuple[Path, Card]], expect_digest: str) -> None:
    """Build the index in memory and write its bytes to the already-open private temporary file."""
    conn = sqlite3.connect(":memory:")
    try:
        _populate(conn, entries, expect_digest)
        data = conn.serialize()
    finally:
        conn.close()
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view):]
    os.fsync(descriptor)


def _build(state_dir: Path, entries: list[tuple[Path, Card]], expect_digest: str) -> Path:
    """Build the index in a private temporary directory and replace `index.sqlite` atomically.

    With `Connection.serialize` (Python >= 3.11) SQLite never opens the temporary file by name: the index is built in
    memory and written through a descriptor opened with O_EXCL|O_NOFOLLOW. On older Pythons the file is created the same
    way but SQLite then opens it by name; a symlink swapped in between is only detected afterwards (residual, low).
    """
    state_dir = Path(state_dir)
    tmp: Path | None = None
    cleaned = False
    try:
        tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix=TEMP_PREFIX, dir=state_dir)))
        with state.locked(tmp) as owner:
            try:
                _require_owner_lock(tmp, owner)
                return _build_in(tmp, state_dir, entries, expect_digest)
            finally:
                _cleanup(tmp)
                cleaned = True
    finally:
        if not cleaned:
            _cleanup(tmp)


def _build_in(tmp: Path, state_dir: Path, entries: list[tuple[Path, Card]], expect_digest: str) -> Path:
    built = tmp / INDEX_NAME
    descriptor = os.open(built, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not _is_single_regular(info):
            raise IndexRefusal("needs_human", f"{built} is not a fresh single-link file")
        identity = (info.st_dev, info.st_ino)
        if _has_serialize():
            _write_serialized(descriptor, entries, expect_digest)
    finally:
        os.close(descriptor)
    if not _has_serialize():
        conn = sqlite3.connect(built.as_uri() + "?mode=rw", uri=True)
        try:
            conn.execute("PRAGMA journal_mode=OFF")
            _populate(conn, entries, expect_digest)
        finally:
            conn.close()
    after = os.lstat(built)
    if not _is_single_regular(after) or (after.st_dev, after.st_ino) != identity:
        raise IndexRefusal("needs_human", f"{built} changed while it was built")
    target = state_dir / INDEX_NAME
    try:
        existing = os.lstat(target)
    except FileNotFoundError:
        existing = None
    if existing is not None and not stat.S_ISREG(existing.st_mode):
        raise IndexRefusal("needs_human", f"{target} must be a regular file (not a symlink)")
    os.replace(built, target)
    LOG.info("index built at %s: %d card(s)", target, len(entries))
    return target


_SKIP = "vanished"
_DATA_NAMES = (INDEX_NAME, INDEX_NAME + "-journal")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _identity(info: os.stat_result) -> tuple[int, int]:
    return (info.st_dev, info.st_ino)


def _sweep_dir(parent: int, name: str) -> str | None:
    """Remove one pattern-named temporary directory when its owner is proven dead; else the reason it was kept.

    Everything is reached through descriptors (never a path), so a swapped link cannot redirect a removal. Returns
    None when removed and `_SKIP` when the directory vanished meanwhile (its builder finished).
    """
    try:
        info = os.lstat(name, dir_fd=parent)
    except FileNotFoundError:
        return _SKIP
    if not stat.S_ISDIR(info.st_mode):
        return "not_a_directory"
    if info.st_uid != os.getuid():
        return "not_owned"
    try:
        handle = os.open(name, _DIR_FLAGS, dir_fd=parent)
    except FileNotFoundError:
        return _SKIP
    except OSError:
        return "changed"
    try:
        if _identity(os.fstat(handle)) != _identity(info):
            return "changed"
        try:
            lock = os.open(OWNER_LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=handle)
        except FileNotFoundError:
            return "no_owner_lock"
        except OSError:
            return "unsafe_owner_lock"
        try:
            held = os.fstat(lock)
            if not _is_single_regular(held):
                return "unsafe_owner_lock"
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "in_use"
            return _remove_proven_dead(parent, name, handle, _identity(info), _identity(held))
        finally:
            os.close(lock)
    finally:
        os.close(handle)


def _remove_proven_dead(parent: int, name: str, handle: int, directory: tuple[int, int], owner: tuple[int, int]) -> str | None:
    """With the owner lock held: remove the known files, the lock, then the directory, or keep it untouched."""
    found: dict[str, tuple[int, int]] = {}
    for entry in os.listdir(handle):
        try:
            info = os.lstat(entry, dir_fd=handle)
        except FileNotFoundError:
            return "unexpected_entry"
        if entry not in (*_DATA_NAMES, OWNER_LOCK) or not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            return "unexpected_entry"
        found[entry] = _identity(info)
    if found.get(OWNER_LOCK) != owner:
        return "unexpected_entry"
    try:
        for entry in (*_DATA_NAMES, OWNER_LOCK):
            if entry in found and not state.unlink_if_same(entry, found[entry], dir_fd=handle):
                return "remove_failed"
        if _identity(os.lstat(name, dir_fd=parent)) != directory:
            return "remove_failed"
        os.rmdir(name, dir_fd=parent)
    except OSError as exc:
        LOG.warning("index temporary %s not removed: %s", name, exc)
        return "remove_failed"
    return None


def sweep_stale(state_dir: Path) -> dict:
    """Remove the temporary build directories whose owner is proven dead (its lock is free and nothing else is in it).

    Only names that fully match `TEMP_NAME` are looked at. Never creates, follows a link or recurses. Returns
    `{"removed": [name], "kept": [{"name", "reason"}]}`, both sorted by name.
    """
    removed: list[str] = []
    kept: list[dict] = []
    try:
        parent = os.open(state_dir, _DIR_FLAGS)
    except OSError as exc:
        LOG.warning("index temporaries not swept: %s: %s", state_dir, exc)
        return {"removed": removed, "kept": kept}
    try:
        for name in sorted(os.listdir(parent)):
            if not TEMP_NAME.fullmatch(name):
                continue
            try:
                reason = _sweep_dir(parent, name)
            except OSError as exc:
                LOG.warning("index temporary %s not swept: %s", name, exc)
                reason = "remove_failed"
            if reason is None:
                removed.append(name)
                LOG.info("index temporary %s of a dead build removed", name)
            elif reason != _SKIP:
                kept.append({"name": name, "reason": reason})
    finally:
        os.close(parent)
    return {"removed": removed, "kept": kept}


def ensure(state_dir: Path) -> IndexState:
    """The index of the cards, rebuilt only when it is missing, stale or altered; read-only when current."""
    state_dir = Path(state_dir)
    if not boardview.is_active(state_dir):
        raise IndexRefusal("needs_human", "board is not migrated: run `masflow.py board migrate --apply` first")
    if sqlite3.sqlite_version_info < MIN_SQLITE:
        raise IndexRefusal("needs_human", f"SQLite {'.'.join(map(str, sqlite3.sqlite_version_info))} is older than "
                                          f"{'.'.join(map(str, MIN_SQLITE))}")
    if not fts5_available():
        raise IndexRefusal("needs_human", "this SQLite has no FTS5: the card index cannot be built")
    path = state_dir / INDEX_NAME
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise IndexRefusal("needs_human", f"{path} must be a regular file (not a symlink)")
    entries = CardStore(state_dir / boardview.CARDS_DIR).cards(include_archive=True)
    current = digest(entries)
    rebuilt = True
    if info is not None:
        try:
            connect_ro(path, current).close()
            rebuilt = False
        except (IndexRefusal, sqlite3.Error, OSError) as exc:
            LOG.info("index at %s is stale or unreadable (%s): rebuilding", path, _line(exc))
    if rebuilt:
        path = _build(state_dir, entries, current)
    return IndexState(
        path=path,
        rebuilt=rebuilt,
        digest=current,
        cards=tuple(card for _, card in entries),
        archived=frozenset(card.id for item, card in entries if _is_archived(item)),
    )


def counts(path: Path, expect_digest: str | None = None) -> dict[str, int]:
    """Row count of every `COUNT_TABLES` table, in that order; with `expect_digest` the schema and digest are checked."""
    if expect_digest is not None:
        conn = connect_ro(path, expect_digest)
    else:
        _require_regular(path)
        conn = sqlite3.connect(_ro_uri(path), uri=True)
    try:
        _harden(conn)
        return {table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in COUNT_TABLES}
    finally:
        conn.close()


def run_index(state_dir: Path) -> dict:
    """Envelope of `masflow.py index`: build or reuse the card index and report its row counts."""
    try:
        result = ensure(state_dir)
        totals = counts(result.path, result.digest)
    except IndexRefusal as exc:
        LOG.warning("index refused: %s", exc)
        return board.envelope(exc.status, _line(exc), {})
    except (CardError, OSError) as exc:
        LOG.warning("index: card store unreadable: %s", exc)
        return board.envelope("needs_human", _line(f"index cannot read the card store: {exc}"), {})
    except sqlite3.Error as exc:
        LOG.error("index failed: %s", exc)
        return board.envelope("error", _line(f"index failed: {exc}"), {})
    swept = sweep_stale(state_dir)
    verb = "rebuilt" if result.rebuilt else "already current"
    summary = f"index {verb}: {totals['cards']} card(s)"
    data = {"path": str(result.path), "rebuilt": result.rebuilt, "counts": totals,
            "tmp_removed": swept["removed"], "tmp_kept": swept["kept"]}
    unproven = [item for item in swept["kept"] if item["reason"] != "in_use"]
    if unproven:
        summary += (f"; {len(unproven)} temporary dir(s) not removed (advisory: a build caught before its "
                    f"{OWNER_LOCK} exists also shows no_owner_lock)")
        return board.envelope("warnings", _line(summary), data)
    return board.envelope("success", summary, data)
