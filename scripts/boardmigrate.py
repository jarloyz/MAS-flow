"""
MAS-Flow board migration: turns `board.md` plus `board_archive/` into card files and proves nothing was lost.

`build` is pure: parsing is done only by `hygiene.parse_board`, and the result is a `Plan` (card file texts plus the
view that keeps everything that is not a card). `migrate` is check-only unless given a `target`: it proves that every
text line of the board and of the archive is contained in a rendered card (or in the rendered view) and that
`hygiene.text_loss` is empty, and with a `target` it writes the cards there, never inside `.masflow/`, then reads
them back and runs both proofs again on the files. It fails closed with a result envelope and never writes
`board.md`, `board_archive/`, `board_snapshot.json` or `.masflow/cards/`.
"""
from __future__ import annotations

import json
import logging
import os
import stat
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import boardrender
import cardstore
import hygiene
import state
from cardstore import CardError, CardStore

LOG = logging.getLogger("masflow.boardmigrate")

BOARD_NAME = "board.md"
_STATUS_OF_COLUMN = {name: status for status, name in boardrender.COLUMNS.items()}
_SEPARATOR = " · "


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

def _read_utf8(path: Path, what: str) -> str:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise hygiene.HygieneError(f"cannot read {what} {path}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise hygiene.HygieneError(f"{what} {path} must be a regular file (not a symlink)")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as handle:
            return handle.read().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise hygiene.HygieneError(f"{what} {path} is not valid UTF-8: {exc}") from exc
    except OSError as exc:
        raise hygiene.HygieneError(f"cannot read {what} {path}: {exc}") from exc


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
        if match and match.group(1) in cardstore.FIELDS:
            fields.setdefault(match.group(1), match.group(2).strip())
        else:
            kept.append(segment)
    for key, value in hygiene._fields(card):
        if key in cardstore.FIELDS:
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
