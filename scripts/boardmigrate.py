"""
MAS-Flow board migration: turns `board.md` plus `board_archive/` into card files and proves nothing was lost.

`build` is pure: parsing is done only by `hygiene.parse_board`, and the result is a `Plan` (card file texts plus the
view that keeps everything that is not a card). `migrate` is check-only unless given a `target`: it proves that every
text line of the board and of the archive is contained in a rendered card (or in the rendered view) and that
`hygiene.text_loss` is empty, and with a `target` it writes the cards there, never inside `.masflow/`, then reads
them back and runs both proofs again on the files. It fails closed with a result envelope and never writes
`board.md`, `board_archive/`, `board_snapshot.json` or `.masflow/cards/`.

`apply` is the only writer of the live workspace. It proves everything lock-free, asks the Human (`confirm`), writes a
create-only backup of `board.md`, then under the card lock re-checks that nothing changed, creates every card and
`cards/view.json` with `CardStore.create_new` (never replacing a file), reads them back, and regenerates `board.md`
last. A failure after the first created file removes only the paths it created (matched by device and inode).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

import boardrender
import cardstore
import hygiene
import state
from cardstore import CardError, CardStore

LOG = logging.getLogger("masflow.boardmigrate")

BOARD_NAME = "board.md"
_STATUS_OF_COLUMN = {name: status for status, name in boardrender.COLUMNS.items()}
_SEPARATOR = " · "
# Field names the legacy board text carried before classifier fields existed: only these are lifted out of prose.
LIFTED_FIELDS = ("cap", "track", "epic", "after", "owner", "next", "review", "closes")


@dataclass
class Plan:
    cards: list[tuple[str, str]] = field(default_factory=list)
    view: dict = field(default_factory=dict)
    unknown_columns: list[dict] = field(default_factory=list)
    duplicates: list[dict] = field(default_factory=list)
    collisions: list[dict] = field(default_factory=list)
    refused: list[dict] = field(default_factory=list)


def envelope(status: str, summary: str, data: dict | None = None) -> dict:
    return {"agent": "masflow", "status": status, "summary": summary, "data": data or {},
            "handoff_log": f"boardmigrate: {summary}"[:240]}


# --------------------------------------------------------------------------- reading

def _read_raw(path: Path, what: str) -> bytes:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise hygiene.HygieneError(f"cannot read {what} {path}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise hygiene.HygieneError(f"{what} {path} must be a regular file (not a symlink)")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise hygiene.HygieneError(f"cannot read {what} {path}: {exc}") from exc


def _decode(raw: bytes, path: Path, what: str) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise hygiene.HygieneError(f"{what} {path} is not valid UTF-8: {exc}") from exc


def _read_utf8(path: Path, what: str) -> str:
    return _decode(_read_raw(path, what), path, what)


def read_archive(state_dir: Path) -> dict[str, str]:
    """File name -> text of `board_archive/*.md`, with the refusals of `hygiene.archive_units`."""
    directory = Path(state_dir) / hygiene.CARD_ARCHIVE_DIR
    if directory.is_symlink():
        raise hygiene.HygieneError(f"card archive {directory} is a symlink")
    if not directory.exists():
        return {}
    try:
        entries = sorted(directory.iterdir())
    except OSError as exc:
        raise hygiene.HygieneError(f"cannot read card archive {directory}: {exc}") from exc
    archive: dict[str, str] = {}
    for path in entries:
        if path.suffix != ".md":
            continue
        if path.is_symlink():
            raise hygiene.HygieneError(f"card archive file {path} is a symlink")
        if not path.is_file():
            continue
        archive[path.name] = _read_utf8(path, "card archive file")
    return archive


# --------------------------------------------------------------------------- build

def _head_parts(head: str) -> tuple[str, list[str]]:
    """Title proper and the segments after it, from a card head line (text after the closing `]`)."""
    start = hygiene._CARD_START.match(head)
    rest = head[start.end():] if start else head
    remainder = rest[rest.find("]") + 1:].strip()
    if remainder.startswith("~~"):
        remainder = remainder[2:].strip()
    segments = remainder.split(_SEPARATOR)
    return segments[0], segments[1:]


def _card_parts(card: hygiene.Card) -> tuple[str, dict, list[str]]:
    lines = card.text.split("\n")
    first, rest = _head_parts(lines[0])
    kept = [first]
    fields: dict[str, str] = {}
    for segment in rest:
        match = hygiene._FIELD.match(segment.strip())
        if match and match.group(1) in LIFTED_FIELDS and match.group(1) not in fields:
            fields.setdefault(match.group(1), match.group(2).strip())
        else:
            kept.append(segment)
    for key, value in hygiene._fields(card):
        if key in LIFTED_FIELDS:
            fields.setdefault(key, value)
    return _SEPARATOR.join(kept).strip(), fields, lines


def _status_of(column: str) -> str:
    return _STATUS_OF_COLUMN.get(column, "inbox")


def _body(lines: list[str]) -> str:
    return "\n".join(lines) + "\n" if lines else ""


def _view(board_text: str, parsed: list[hygiene.Card]) -> dict:
    in_card: set[int] = set()
    for card in parsed:
        in_card.update(range(card.line, card.line + len(card.text.split("\n"))))
    preamble: list[str] = []
    sections: dict[str, list[str]] = {}
    heading: str | None = None
    for number, line in enumerate(board_text.splitlines(), start=1):
        if line.startswith("## "):
            heading = line[3:].strip()
            sections.setdefault(heading, [])
        elif heading is None:
            preamble.append(line)
        elif number not in in_card and line.strip():
            sections[heading].append(line)
    return {"version": boardrender.VIEW_VERSION, "preamble": preamble, "sections": sections}


def _cause(card_id: str, title: str, fields: dict, extra: dict) -> str | None:
    values = [("id", card_id), ("title", title)]
    values += [(key, value) for key, value in fields.items()]
    values += [(key, value) for key, value in extra.items()]
    for what, value in values:
        cause = cardstore.bad_text(value)
        if cause:
            return f"{what} has a {cause}"
    return None


def build(board_text: str, archive: dict[str, str], day: str) -> Plan:
    parsed = hygiene.parse_board(board_text)
    plan = Plan(view=_view(board_text, parsed))
    groups: dict[str, list[hygiene.Card]] = {}
    for card in parsed:
        groups.setdefault(hygiene.card_key(card.raw_id), []).append(card)

    entries: dict[str, dict] = {}
    for key, group in groups.items():
        primary = next((card for card in group if card.is_open), group[0])
        title, fields, lines = _card_parts(primary)
        body_lines = lines[1:]
        extra: dict[str, str] = {}
        if primary.column not in hygiene.KNOWN_COLUMNS:
            extra["column"] = primary.column
            plan.unknown_columns.append({"id": key, "column": primary.column})
        others = [card for card in group if card is not primary]
        for other in others:
            other_lines = other.text.split("\n")
            body_lines.append("  " + other_lines[0])
            body_lines.extend(other_lines[1:])
        if others:
            plan.duplicates.append({"id": key, "lines": [card.line for card in group]})
        entries[key] = {"id": key, "title": title, "status": _status_of(primary.column),
                        "fields": fields, "extra": extra, "lines": body_lines}

    by_name = {cardstore.file_name(key): key for key in entries}
    for name in sorted(archive):
        lines = [f"{cardstore.NOTE_PREFIX}{day} folded from {hygiene.CARD_ARCHIVE_DIR}/{name}"]
        lines += ["  " + line for line in archive[name].splitlines() if line.strip()]
        key = by_name.get(name)
        if key is not None:
            entries[key]["lines"].extend(lines)
            continue
        stem = name[: -len(".md")]
        entries[stem] = {"id": stem, "title": stem, "status": "done", "fields": {}, "extra": {},
                         "lines": lines[1:]}

    seen: dict[str, str] = {}
    for key, entry in entries.items():
        cause = _cause(entry["id"], entry["title"], entry["fields"], entry["extra"])
        if cause:
            plan.refused.append({"id": key, "cause": cause})
            continue
        name = cardstore.file_name(key)
        path = f"{cardstore.ARCHIVE_DIR}/{name}" if entry["status"] == "done" else name
        if name in seen:
            plan.collisions.append({"path": name, "ids": [seen[name], key]})
            continue
        seen[name] = key
        try:
            text = cardstore.format_card(entry["id"], entry["title"], entry["status"], entry["fields"],
                                         _body(entry["lines"]), entry["extra"])
        except CardError as exc:
            plan.refused.append({"id": key, "cause": str(exc)})
            continue
        plan.cards.append((path, text))
    return plan


# --------------------------------------------------------------------------- proofs

def uncontained(board_text: str, archive: dict[str, str], cards: list[dict], view: dict) -> list[dict]:
    """Board and archive lines whose text units are not in the card (or the view) that must carry them."""
    card_units = {card["id"]: hygiene.text_units(boardrender.render_card(card)) for card in cards}
    name_to_id = {cardstore.file_name(card["id"]): card["id"] for card in cards}
    whole = hygiene.text_units(boardrender.render(cards, view))
    owner: dict[int, str] = {}
    for card in hygiene.parse_board(board_text):
        key = hygiene.card_key(card.raw_id)
        for number in range(card.line, card.line + len(card.text.split("\n"))):
            owner[number] = key
    missing: list[dict] = []
    for number, line in enumerate(board_text.splitlines(), start=1):
        units = hygiene.text_units(line)
        if not units:
            continue
        available = card_units.get(owner[number], frozenset()) if number in owner else whole
        if units - available:
            missing.append({"source": f"{BOARD_NAME}:{number}", "text": line})
    for name in sorted(archive):
        available = card_units.get(name_to_id.get(name, ""), frozenset())
        for number, line in enumerate(archive[name].splitlines(), start=1):
            if hygiene.text_units(line) - available:
                missing.append({"source": f"{hygiene.CARD_ARCHIVE_DIR}/{name}:{number}", "text": line})
    return missing


def _text_loss(state_dir: Path, board_text: str, cards: list[dict], view: dict) -> list[str]:
    earlier = {"cards": hygiene.board_texts(board_text), "archive": hygiene.archive_units(state_dir)}
    current = {"cards": hygiene.board_texts(boardrender.render(cards, view)), "archive": {}}
    return [finding.id for finding in hygiene.text_loss(earlier, current)]


# --------------------------------------------------------------------------- target

def _inside(path: Path, directory: Path) -> bool:
    return path == directory or directory in path.parents


def _target_refusal(state_dir: Path, target: Path) -> tuple[Path | None, str | None]:
    """The resolved target when it may be written, else the cause of the refusal."""
    if str(target).startswith("-") or target.name.startswith("-"):
        return None, f"target {target} is option-like (starts with '-')"
    cause = boardrender.claude_refusal(target)
    if cause:
        return None, f"target {target} refused: {cause}"
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        info = None
    if info is not None and stat.S_ISLNK(info.st_mode):
        return None, f"target {target} is a symlink"
    if info is not None and not stat.S_ISDIR(info.st_mode):
        return None, f"target {target} is not a directory"
    try:
        resolved = target.parent.resolve(strict=True) / target.name
    except (OSError, RuntimeError) as exc:
        return None, f"target {target} parent does not resolve: {exc}"
    state = Path(state_dir).resolve()
    if _inside(resolved, state):
        return None, f"target {resolved} is inside the state directory {state}"
    if ".git" in resolved.parts:
        return None, f"target {resolved} is inside a .git directory"
    if info is not None:
        try:
            entries = [entry.name for entry in resolved.iterdir() if entry.name != cardstore.LOCK_NAME]
        except OSError as exc:
            return None, f"cannot read target {resolved}: {exc}"
        if entries:
            return None, f"target {resolved} is not empty"
    return resolved, None


def _list_files(root: Path) -> set[str]:
    found: set[str] = set()
    for entry in root.iterdir():
        if entry.name == cardstore.LOCK_NAME:
            continue
        if entry.name == cardstore.ARCHIVE_DIR and entry.is_dir() and not entry.is_symlink():
            found.update(f"{cardstore.ARCHIVE_DIR}/{child.name}" for child in entry.iterdir())
        else:
            found.add(entry.name)
    return found


def _write_view(resolved: Path, plan: Plan) -> None:
    state.write_atomic(resolved / boardrender.VIEW_NAME, json.dumps(plan.view, ensure_ascii=False, indent=2) + "\n")


# --------------------------------------------------------------------------- migrate

def _proofs(state_dir: Path, board_text: str, archive: dict[str, str], cards: list[dict], view: dict) -> tuple[list, list]:
    return uncontained(board_text, archive, cards, view), _text_loss(state_dir, board_text, cards, view)


def _data(plan: Plan, paths: list[str], target: Path | None) -> dict:
    return {"cards": paths, "uncontained": [], "text_loss": [], "collisions": plan.collisions,
            "refused": plan.refused, "unknown_columns": plan.unknown_columns,
            "duplicates": plan.duplicates, "target": str(target) if target else None}


def _recheck_parent(resolved: Path) -> str | None:
    try:
        return boardrender.claude_refusal(resolved.parent.resolve(strict=True) / resolved.name)
    except (OSError, RuntimeError) as exc:
        return f"target {resolved} parent does not resolve: {exc}"


def _recheck_target(resolved: Path) -> str | None:
    try:
        return boardrender.claude_refusal(resolved.resolve(strict=True))
    except (OSError, RuntimeError) as exc:
        return f"target {resolved} does not resolve: {exc}"


def _swapped(data: dict, cause: str) -> dict:
    LOG.warning("board migration refused at re-check: %s", cause)
    data["refused"] = [{"id": "target", "cause": cause}]
    return envelope("rejected", f"target refused: {cause}", data)


def migrate(state_dir: Path, target: Path | None = None, day: str | None = None) -> dict:
    state_dir = Path(state_dir)
    day = day or date.today().isoformat()
    data: dict = {}
    try:
        board_text = _read_utf8(state_dir / BOARD_NAME, "board")
        archive = read_archive(state_dir)
        plan = build(board_text, archive, day)
        data = _data(plan, [path for path, _ in plan.cards], None)
        if plan.refused:
            return envelope("rejected", f"{len(plan.refused)} card(s) refused", data)
        rendered = [cardstore.parse_card(text).to_render() for _, text in plan.cards]
        data["uncontained"], data["text_loss"] = _proofs(state_dir, board_text, archive, rendered, plan.view)
        if data["uncontained"] or data["text_loss"] or plan.collisions:
            return envelope("rejected", _problem_summary(data), data)
        if target is None:
            LOG.info("board migration check passed: %d card(s)", len(plan.cards))
            return envelope("success", f"check passed: {len(plan.cards)} card(s), nothing written", data)
        resolved, cause = _target_refusal(state_dir, Path(target))
        if resolved is None:
            data["refused"] = plan.refused + [{"id": "target", "cause": cause}]
            return envelope("rejected", f"target refused: {cause}", data)
        data["target"] = str(resolved)
        cause = _recheck_parent(resolved)
        if cause:
            return _swapped(data, cause)
        created = not os.path.lexists(resolved)
        resolved.mkdir(exist_ok=True)
        if not stat.S_ISDIR(os.lstat(resolved).st_mode):
            raise CardError(f"{resolved} must be a real directory (not a symlink)")
        cause = _recheck_target(resolved)
        if cause:
            if created:
                try:
                    resolved.rmdir()
                except OSError:
                    pass
            return _swapped(data, cause)
        store = CardStore(resolved)
        with store.locked():
            for path, text in sorted(plan.cards):
                store.write(resolved / path, text)
        _write_view(resolved, plan)
        loaded = [card.to_render() for _, card in store.cards(include_archive=True)]
        view = boardrender.load_view(resolved)
        expected = {path for path, _ in plan.cards} | {boardrender.VIEW_NAME}
        if view is None or _list_files(resolved) != expected or len(loaded) != len(plan.cards):
            data["refused"] = [{"id": "target", "cause": "files read back differ from the plan"}]
            return envelope("rejected", "files read back differ from the plan", data)
        data["uncontained"], data["text_loss"] = _proofs(state_dir, board_text, archive, loaded, view)
        if data["uncontained"] or data["text_loss"]:
            return envelope("rejected", _problem_summary(data), data)
        LOG.info("board migrated to %s: %d card(s)", resolved, len(plan.cards))
        return envelope("success", f"{len(plan.cards)} card(s) written to {resolved}", data)
    except (hygiene.HygieneError, CardError, ValueError, OSError) as exc:
        LOG.warning("board migration stopped: %s", exc)
        return envelope("needs_human", f"cannot migrate: {exc}", data)


def _problem_summary(data: dict) -> str:
    parts = [f"{len(data[key])} {key}" for key in ("uncontained", "text_loss", "collisions") if data[key]]
    return "migration not proven: " + ", ".join(parts)


# --------------------------------------------------------------------------- apply

_FOLLOWUPS_SUFFIX = "-FOLLOWUPS"
_STORY_LIMIT = 300
_BACKUP_PREFIX = "board.pre-cards-"


class _Refusal(Exception):
    """A precondition of `apply` failed; nothing has been written."""

    def __init__(self, summary: str, data: dict) -> None:
        super().__init__(summary)
        self.summary = summary
        self.data = data


@dataclass
class _Proved:
    board: bytes
    board_text: str
    archive: dict[str, str]
    archive_sums: dict[str, str]
    plan: Plan
    cards: list[dict]
    generated: str
    root_set: set[str]
    data: dict


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _archive_sums(state_dir: Path) -> dict[str, str]:
    """File name -> sha256 of `board_archive/`; anything that is not a regular file is marked by its type."""
    directory = Path(state_dir) / hygiene.CARD_ARCHIVE_DIR
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        return {}
    if not stat.S_ISDIR(info.st_mode):
        return {"!": f"not a directory ({stat.S_IFMT(info.st_mode)})"}
    sums: dict[str, str] = {}
    for path in sorted(directory.iterdir()):
        mode = os.lstat(path).st_mode
        if stat.S_ISREG(mode):
            sums[path.name] = hashlib.sha256(_read_raw(path, "card archive file")).hexdigest()
        else:
            sums[path.name] = f"!{stat.S_IFMT(mode)}"
    return sums


def _foreign_entries(cards_dir: Path) -> list[str]:
    """Entries of the store root (and its `archive/`) that are neither `*.md`, `archive/` nor `.lock`."""
    foreign: list[str] = []
    if not os.path.lexists(cards_dir):
        return foreign
    for entry in sorted(cards_dir.iterdir()):
        is_archive = entry.name == cardstore.ARCHIVE_DIR and entry.is_dir() and not entry.is_symlink()
        if is_archive or entry.name == cardstore.LOCK_NAME or entry.suffix == ".md":
            continue
        foreign.append(entry.name)
    archive = cards_dir / cardstore.ARCHIVE_DIR
    if archive.is_dir() and not archive.is_symlink():
        foreign.extend(f"{cardstore.ARCHIVE_DIR}/{entry.name}" for entry in sorted(archive.iterdir())
                       if entry.suffix != ".md")
    return foreign


def _prove(state_dir: Path, day: str) -> _Proved:
    """Every lock-free proof and precondition of `apply`; raises `_Refusal` (or the errors of the readers)."""
    import boardview  # lazy: boardview imports hygiene and cardstore

    cards_dir = state_dir / "cards"
    board = _read_raw(state_dir / BOARD_NAME, "board")
    board_text = _decode(board, state_dir / BOARD_NAME, "board")
    archive = read_archive(state_dir)
    archive_sums = _archive_sums(state_dir)
    plan = build(board_text, archive, day)
    data = _data(plan, [path for path, _ in plan.cards], None)
    data.update({"backup": None, "leftovers": []})
    if plan.refused:
        raise _Refusal(f"{len(plan.refused)} card(s) refused", data)
    if os.path.lexists(cards_dir / boardrender.VIEW_NAME):
        raise _Refusal(f"already migrated: {cards_dir / boardrender.VIEW_NAME} exists", data)
    existing = CardStore(cards_dir).cards(include_archive=True)
    foreign = _foreign_entries(cards_dir)
    if foreign:
        raise _Refusal("cards/ holds entries that are not card files: " + ", ".join(foreign), data)
    on_board = {hygiene.card_key(card.raw_id) for card in hygiene.parse_board(board_text)}
    planned_names = {Path(path).name for path, _ in plan.cards}
    for _, card in existing:
        if not card.id.endswith(_FOLLOWUPS_SUFFIX):
            raise _Refusal(f"store card {card.id!r} is not a {_FOLLOWUPS_SUFFIX} card: migrate refuses to mix", data)
        if hygiene.card_key(card.id) in on_board:
            raise _Refusal(f"store card {card.id!r} is also on board.md", data)
        if cardstore.file_name(card.id) in planned_names:
            raise _Refusal(f"store card {card.id!r} has the file name of a planned card", data)
    rendered = [cardstore.parse_card(text).to_render() for _, text in plan.cards]
    rendered += [card.to_render() for _, card in existing]
    data["uncontained"], data["text_loss"] = _proofs(state_dir, board_text, archive, rendered, plan.view)
    if data["uncontained"] or data["text_loss"] or plan.collisions:
        raise _Refusal(_problem_summary(data), data)
    kind, _ = hygiene.snapshot_state(state_dir)
    if kind != "verified":
        raise _Refusal(f"board snapshot is {kind}: it must be verified before migrating", data)
    generated = boardrender.render(rendered, boardview.safe_view(plan.view))
    lost = hygiene.text_loss(hygiene.load_snapshot(state_dir), hygiene.build_snapshot(state_dir, generated))
    if lost:
        raise _Refusal("the generated board would lose text of the snapshot: " + ", ".join(i.id for i in lost), data)
    root_set = _list_files(cards_dir) if os.path.lexists(cards_dir) else set()
    return _Proved(board, board_text, archive, archive_sums, plan, rendered, generated, root_set, data)


def _write_backup(path: Path, raw: bytes) -> None:
    """Create-only copy of the board; a partial file is removed by identity."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    made = os.fstat(descriptor)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        _unlink_if_same(path, (made.st_dev, made.st_ino))
        raise


def _unlink_if_same(path: Path, identity: tuple[int, int]) -> None:
    try:
        info = os.lstat(path)
        if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == identity:
            os.unlink(path)
    except OSError as exc:
        LOG.warning("rollback: %s not removed: %s", path, exc)


def _dir_identity(path: Path) -> tuple[int, int] | None:
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None


def _rollback(created: dict[Path, tuple[int, int]], archive_dir: Path, archive_identity: tuple[int, int] | None) -> None:
    for path, identity in reversed(list(created.items())):
        _unlink_if_same(path, identity)
    if archive_identity is not None and _dir_identity(archive_dir) == archive_identity:
        try:
            archive_dir.rmdir()
        except OSError as exc:
            LOG.warning("rollback: %s not removed: %s", archive_dir, exc)


def _leftovers(state_dir: Path, backup: Path) -> list[str]:
    cards_dir = state_dir / "cards"
    found = [str(path) for path in (cards_dir, cards_dir / cardstore.LOCK_NAME, backup) if os.path.lexists(path)]
    for directory in (cards_dir, cards_dir / cardstore.ARCHIVE_DIR):
        if directory.is_dir() and not directory.is_symlink():
            found.extend(str(path) for path in sorted(directory.glob("*.tmp")))
    return found


def _changed_since(state_dir: Path, proved: _Proved) -> str | None:
    """Why the board or the stores differ from what was proved, or None. The card lock is held."""
    cards_dir = state_dir / "cards"
    if _read_raw(state_dir / BOARD_NAME, "board") != proved.board:
        return f"{BOARD_NAME} changed"
    if os.path.lexists(cards_dir / boardrender.VIEW_NAME):
        return f"{boardrender.VIEW_NAME} appeared"
    if _list_files(cards_dir) != proved.root_set:
        return "cards/ changed"
    for path, _ in proved.plan.cards:
        if os.path.lexists(cards_dir / path):
            return f"{path} appeared"
    if _archive_sums(state_dir) != proved.archive_sums:
        return f"{hygiene.CARD_ARCHIVE_DIR}/ changed"
    return None


def _read_back(state_dir: Path, store: CardStore, proved: _Proved) -> str | None:
    """Why the files on disk are not the plan (cause text), or None when both proofs hold on them."""
    import boardview

    cards_dir = state_dir / "cards"
    planned = {path for path, _ in proved.plan.cards}
    if _list_files(cards_dir) != proved.root_set | planned | {boardrender.VIEW_NAME}:
        return "files read back differ from the plan"
    loaded = [card.to_render() for _, card in store.cards(include_archive=True)]
    view = boardrender.load_view(cards_dir)
    if view is None or len(loaded) != len(proved.cards):
        return "cards or view read back differ from the plan"
    uncontained, lost = _proofs(state_dir, proved.board_text, proved.archive, loaded, view)
    if uncontained or lost:
        return f"read-back proof failed: {len(uncontained)} uncontained, {len(lost)} text_loss"
    if boardview.expected(state_dir) != proved.generated:
        return "the view rendered from the files differs from the proved view"
    return None


def _create_all(state_dir: Path, store: CardStore, proved: _Proved, created: dict[Path, tuple[int, int]],
                archive_made: list[tuple[int, int]]) -> None:
    import boardview

    cards_dir = state_dir / "cards"
    archive_absent = not os.path.lexists(store.archive_dir)
    for path, text in sorted(proved.plan.cards):
        target = cards_dir / path
        try:
            created[target] = store.create_new(target, text)
        finally:
            if archive_absent and not archive_made and target.parent == store.archive_dir:
                identity = _dir_identity(store.archive_dir)
                if identity is not None:
                    archive_made.append(identity)
    view_path = cards_dir / boardrender.VIEW_NAME
    created[view_path] = store.create_new(view_path, json.dumps(proved.plan.view, ensure_ascii=False, indent=2) + "\n")
    cause = _read_back(state_dir, store, proved)
    if cause:
        raise CardError(cause)
    if _read_raw(state_dir / BOARD_NAME, "board") != proved.board:
        raise CardError(f"{BOARD_NAME} changed while the cards were written")
    boardview.write_view(state_dir, boardview.expected(state_dir))


def _write_cards(state_dir: Path, proved: _Proved, backup: Path) -> tuple[str, dict]:
    """Steps 5 of `apply`: (outcome, envelope). Anything written is removed again on failure.

    An Exception during the writes becomes a `rolled_back` envelope. A KeyboardInterrupt or SystemExit is rolled
    back the same way and then re-raised unchanged: `apply` lets it propagate, so no `board_migrate` event is
    written for it. Residual (low): an interrupt landing after `create_new` returned but before `_create_all`
    stores the identity leaves that one file; `find` and hygiene still see it and nothing pre-existing is lost.
    """
    data = proved.data
    store = CardStore(state_dir / "cards")
    created: dict[Path, tuple[int, int]] = {}
    archive_made: list[tuple[int, int]] = []
    try:
        with store.locked():
            cause = _changed_since(state_dir, proved)
            if cause is None:
                try:
                    _create_all(state_dir, store, proved, created, archive_made)
                except BaseException as exc:  # any failure or interrupt after the first write: undo what was created
                    _rollback(created, store.archive_dir, archive_made[0] if archive_made else None)
                    LOG.warning("board migration rolled back: %r", exc)
                    if not isinstance(exc, Exception):
                        raise
                    data["leftovers"] = _leftovers(state_dir, backup)
                    return "rolled_back", envelope("needs_human", f"migration rolled back: {exc}", data)
    except (hygiene.HygieneError, CardError, OSError) as exc:
        cause = str(exc)
    if cause is not None:
        LOG.warning("board migration refused, changed during confirmation: %s", cause)
        data["leftovers"] = _leftovers(state_dir, backup)
        return "changed_during_confirm", envelope("rejected", f"changed during confirmation: {cause}", data)
    return "migrated", envelope("success", f"{len(proved.plan.cards)} card(s) written to {state_dir / 'cards'}", data)


def _record(state_dir: Path, outcome: str, result: dict, story: object, backup: Path, count: int) -> str | None:
    """One ASCII `board_migrate` event, written after the card lock is released; the error text, or None."""
    name = " ".join(story.split())[:_STORY_LIMIT] if isinstance(story, str) and story.strip() else None
    event = {"ts": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "story": name, "agent": "masflow",
             "mode": "board_migrate", "status": result["status"], "outcome": outcome, "cards": count,
             "backup": backup.name, "message": f"board_migrate: {outcome}"}
    try:
        with state.locked(state_dir):
            state.append_ascii_event(state_dir, event)
    except Exception as exc:  # the files are already in their final state: report, never undo
        LOG.warning("board_migrate: event not recorded: %s", exc)
        return str(exc)
    return None


def apply(state_dir: Path, confirm: Callable[[str, str], bool] | None, day: str | None = None,
          story: str | None = None) -> dict:
    """Migrate the live `board.md` and `board_archive/` into `cards/` after proof and Human confirmation.

    `story` is the story id of the handoff (None when idle); it only goes into the audit event.
    """
    state_dir = Path(state_dir)
    day = day or date.today().isoformat()
    try:
        proved = _prove(state_dir, day)
    except _Refusal as refusal:
        LOG.info("board migrate --apply refused: %s", refusal.summary)
        return envelope("rejected", refusal.summary, refusal.data)
    except (hygiene.HygieneError, CardError, ValueError, OSError) as exc:
        LOG.info("board migrate --apply refused: %s", exc)
        return envelope("rejected", f"cannot migrate: {exc}")
    count = len(proved.plan.cards)
    if confirm is None:
        return envelope("rejected", "migrate --apply needs a terminal to confirm; nothing was written", proved.data)
    question = (f"Migrate board.md and board_archive/ into {count} card file(s) under {state_dir / 'cards'}? "
                f"A backup of board.md is kept. Type exactly MIGRATE {count} to proceed:")
    if confirm(f"MIGRATE {count}", question) is not True:
        return envelope("rejected", "not confirmed; nothing was written", proved.data)
    backup = state_dir / f"{_BACKUP_PREFIX}{_utcnow().strftime('%Y%m%dT%H%M%S')}.md"
    proved.data["backup"] = str(backup)
    try:
        _write_backup(backup, proved.board)
    except OSError as exc:
        return envelope("needs_human", f"cannot write the backup {backup}: {exc}", proved.data)
    outcome, result = _write_cards(state_dir, proved, backup)
    problems: list[str] = []
    event_error = _record(state_dir, outcome, result, story, backup, count if outcome == "migrated" else 0)
    if event_error:
        problems.append(f"audit event not recorded: {event_error}")
    if outcome == "migrated":
        try:
            hygiene.advance_snapshot(state_dir, proved.generated)
        except (hygiene.HygieneError, OSError) as exc:
            problems.append(f"board snapshot not advanced: {exc}")
        LOG.info("board migrated in place: %d card(s), backup %s", count, backup)
    if problems and outcome == "migrated":
        return envelope("warnings", f"{result['summary']}; " + "; ".join(problems), result["data"])
    return result
