"""Board hygiene: parse `board.md` into cards and lint the open ones.

Pure functions over text: no git, no baseline, no CLI. Standard library only; never imports `masflow`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

RULES = (
    "no_track", "closure_marker", "blocked_incomplete", "duplicate_id",
    "parked_orphan", "unmerged_branch", "uncommitted_slice",
)
KNOWN_COLUMNS = ("In Progress", "Blocked", "Ready", "Inbox", "Done")

_CARD_START = re.compile(r"^\s*- (~~)?\[")
_CLOSURE = re.compile(
    r"\b(resolved|absorbed|duplicate|resuelt[oa]|absorbid[oa]|duplicad[oa])\b", re.IGNORECASE
)
_BOLD_LABEL = re.compile(r"^\*\*[^*\n]*:\*\*\s*")
_FIELD = re.compile(r"^([a-z_]+):[ \t]*(.*)$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_SEPARATOR = " · "


class HygieneError(RuntimeError):
    """The board cannot be evaluated; the message is the cause."""


@dataclass(frozen=True)
class Card:
    raw_id: str
    ids: tuple[str, ...]
    column: str
    line: int
    text: str
    struck: bool

    @property
    def is_open(self) -> bool:
        return self.column != "Done"


@dataclass(frozen=True)
class Finding:
    rule: str
    id: str
    detail: str = ""


def _ends_card(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped == "---" or line.startswith("#"):
        return True
    return len(stripped) > 1 and stripped.startswith("_") and stripped.endswith("_")


def _make_card(raw_id: str, struck: bool, column: str, line: int, lines: list[str]) -> Card:
    ids = tuple(part.strip() for part in raw_id.split("+") if part.strip())
    return Card(raw_id, ids, column, line, "\n".join(lines), struck)


def parse_board(text: str) -> list[Card]:
    cards: list[Card] = []
    column: str | None = None
    saw_known = False
    current: tuple[str, bool, str, int, list[str]] | None = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            cards.append(_make_card(*current))
            current = None

    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("## "):
            flush()
            column = line[3:].strip()
            saw_known = saw_known or column in KNOWN_COLUMNS
            continue
        start = _CARD_START.match(line)
        if start:
            struck = start.group(1) is not None
            rest = line[start.end():]
            closing = rest.find("]")
            if closing >= 0:
                raw_id = rest[:closing].strip()
                if raw_id and (struck or raw_id not in ("x", "X")):
                    flush()
                    if column is None:
                        raise HygieneError(f"line {number}: card before any '## ' column heading")
                    current = (raw_id, struck, column, number, [line])
                    continue
        if _ends_card(line):
            flush()
        elif current is not None:
            current[4].append(line)
    flush()
    if not saw_known:
        raise HygieneError("board has no known column heading (" + ", ".join(KNOWN_COLUMNS) + ")")
    return cards


def _fields(card: Card) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for index, line in enumerate(card.text.split("\n")):
        segments = line.split(_SEPARATOR)
        for position, segment in enumerate(segments):
            if index == 0 and position == 0:
                continue
            if position == 0:
                segment = segment.lstrip()
                if segment.startswith("- "):
                    segment = segment[2:].lstrip()
            segment = _BOLD_LABEL.sub("", segment.lstrip())
            match = _FIELD.match(segment)
            if match:
                found.append((match.group(1), match.group(2).strip()))
    return found


def _field(card: Card, name: str) -> str | None:
    for key, value in _fields(card):
        if key == name:
            return value
    return None


def track_of(card: Card) -> str | None:
    return _field(card, "track")


def has_capability(card: Card) -> bool:
    value = _field(card, "cap")
    return bool(value) and value != "?"


def open_ids(cards: list[Card]) -> set[str]:
    return {card_id for card in cards if card.is_open for card_id in card.ids}


def _ids_of(card: Card) -> tuple[str, ...]:
    return card.ids or (card.raw_id,)


def _missing_blocked_fields(card: Card) -> list[str]:
    missing = []
    if not _field(card, "owner"):
        missing.append("owner")
    if not _field(card, "next"):
        missing.append("next")
    review = (_field(card, "review") or "")[:10]
    try:
        if not _ISO_DATE.match(review):
            raise ValueError(review)
        date.fromisoformat(review)
    except ValueError:
        missing.append("review")
    return missing


def lint_board(cards: list[Card]) -> list[Finding]:
    findings: list[Finding] = []
    for card in cards:
        if not card.is_open:
            continue
        ids = _ids_of(card)
        track = track_of(card)
        if track is None or track == "" or track == "?":
            findings.extend(Finding("no_track", card_id) for card_id in ids)
        closure = "struck-through id" if card.struck else None
        if closure is None:
            match = _CLOSURE.search(card.text)
            closure = match.group(1).lower() if match else None
        if closure is not None:
            findings.extend(Finding("closure_marker", card_id, closure) for card_id in ids)
        if card.column == "Blocked":
            missing = _missing_blocked_fields(card)
            if missing:
                detail = "missing: " + ", ".join(missing)
                findings.extend(Finding("blocked_incomplete", card_id, detail) for card_id in ids)
    lines_by_id: dict[str, list[int]] = {}
    for card in cards:
        for card_id in dict.fromkeys(_ids_of(card)):
            lines_by_id.setdefault(card_id, []).append(card.line)
    for card_id, lines in lines_by_id.items():
        if len(lines) > 1:
            findings.append(Finding("duplicate_id", card_id, "lines " + ", ".join(str(n) for n in lines)))
    findings.sort(key=lambda f: (RULES.index(f.rule), f.id))
    return findings
