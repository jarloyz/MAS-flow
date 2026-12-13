"""
MAS-Flow card field schema: the classifier fields of a board card and their validators.

Pure functions, no I/O. `check` normalises one value or raises `FieldError` naming the key and the cause; the
stores and commands call it before anything is written. Existence of referenced cards is checked elsewhere.
"""
from __future__ import annotations

import re
from datetime import date

import cardstore
import hygiene

SEVERITIES = ("blocker", "high", "med", "low", "info")
FOLLOWUP_SEVERITIES = ("high", "med")
SIZES = ("S", "M", "L", "?")
TOUCHES = ("config",)
CLASSIFIER_FIELDS = ("sev", "phase", "wait", "touches", "files", "footprint", "group", "size", "prio", "blocks",
                     "classified")

MAX_FILES = 20
MAX_FILE_LENGTH = 200
MARKER_LIMIT = 200

_FOOTPRINT = re.compile(r"[0-9a-f]{7,40}")
_PRIO = re.compile(r"[1-9][0-9]{0,5}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SEPARATOR = " · "
_DONE_PHRASES = re.compile(r"falta mover a done|move to done", re.IGNORECASE)
_HASH = re.compile(r"\b[0-9a-f]{7,40}\b", re.IGNORECASE)
_DONE_WORD = re.compile(r"\b(hecho|done)\b", re.IGNORECASE)


class FieldError(ValueError):
    """A card field value is not acceptable."""


def split_list(value: str) -> list[str]:
    """Split on commas and strip; empty tokens are kept so `check` refuses them."""
    return [token.strip() for token in value.split(",")]


def closing_word(text: str) -> str | None:
    match = hygiene._CLOSURE.search(text)
    return match.group(0).lower() if match else None


def done_marker(text: str) -> str | None:
    """First line that says the work is finished, stripped and cut to 200 characters."""
    for line in text.splitlines():
        if (
            hygiene._CLOSURE.search(line)
            or _DONE_PHRASES.search(line)
            or (_HASH.search(line) and _DONE_WORD.search(line))
        ):
            return line.strip()[:MARKER_LIMIT]
    return None


def phases_problems(value: object) -> list[str]:
    """One message per problem of a configured phase list; empty when it is valid."""
    if not isinstance(value, list):
        return ["phases must be a list"]
    if not value:
        return ["phases must not be empty"]
    problems: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            problems.append(f"phase {item!r} is not a string")
            continue
        cause = None
        if not item:
            cause = "is empty"
        elif item != item.strip():
            cause = "has leading or trailing whitespace"
        elif "," in item:
            cause = "holds a comma"
        elif _SEPARATOR in item:
            cause = "holds ' · '"
        elif cardstore.bad_text(item):
            cause = f"has a {cardstore.bad_text(item)}"
        elif closing_word(item):
            cause = f"holds the closing word {closing_word(item)!r}"
        if cause:
            problems.append(f"phase {item!r} {cause}")
        elif item in seen:
            problems.append(f"phase {item!r} is repeated")
        seen.add(item)
    return problems


def _text(key: str, value: str) -> None:
    cause = cardstore.bad_text(value)
    if cause:
        raise FieldError(f"{key}: value has a {cause}")
    if _SEPARATOR in value:
        raise FieldError(f"{key}: value must not hold ' · '")
    word = closing_word(value)
    if word:
        raise FieldError(f"{key}: value must not hold the closing word {word!r}")


def _choice(key: str, value: str, options: tuple[str, ...]) -> str:
    if value not in options:
        raise FieldError(f"{key}: {value!r} is not one of {', '.join(options)}")
    return value


def _files(value: str) -> str:
    entries = split_list(value)
    if len(entries) > MAX_FILES:
        raise FieldError(f"files: at most {MAX_FILES} entries, got {len(entries)}")
    for entry in entries:
        if not entry:
            raise FieldError("files: empty entry")
        if len(entry) > MAX_FILE_LENGTH:
            raise FieldError(f"files: entry longer than {MAX_FILE_LENGTH} characters")
        if entry.startswith("/"):
            raise FieldError(f"files: {entry!r} is absolute")
        if entry[0] in "-:":
            raise FieldError(f"files: {entry!r} starts with {entry[0]!r}")
        if "\\" in entry:
            raise FieldError(f"files: {entry!r} holds a backslash")
        if ".." in entry.split("/"):
            raise FieldError(f"files: {entry!r} holds a '..' segment")
    if len(set(entries)) != len(entries):
        raise FieldError("files: repeated entry")
    return ", ".join(entries)


def _blocks(value: str, owner: str) -> str:
    entries = split_list(value)
    for entry in entries:
        if not cardstore.valid_new_id(entry):
            raise FieldError(f"blocks: {entry!r} is not a card id")
        if entry == owner:
            raise FieldError(f"blocks: a card cannot block itself ({entry!r})")
    if len(set(entries)) != len(entries):
        raise FieldError("blocks: repeated entry")
    return ", ".join(entries)


def _phase(value: str, phases: object) -> str:
    if phases is None:
        raise FieldError("phase: no phases in masflow.config.json")
    problems = phases_problems(phases)
    if problems:
        raise FieldError("phase: invalid phases in masflow.config.json: " + "; ".join(problems))
    if value not in phases:
        raise FieldError(f"phase: {value!r} is not one of {', '.join(phases)}")
    return value


def _classified(value: str) -> str:
    if not _DATE.fullmatch(value):
        raise FieldError(f"classified: {value!r} is not YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise FieldError(f"classified: {value!r} is not a date: {exc}") from exc
    return value


def check(key: str, value: str, *, owner: str = "", phases: object = None) -> str:
    """Return the normalised value of a classifier field or raise `FieldError` naming the key and the cause."""
    if key not in CLASSIFIER_FIELDS:
        raise FieldError(f"{key}: not a classifier field")
    if not isinstance(value, str) or not value.strip():
        raise FieldError(f"{key}: value is empty")
    if key == "sev":
        return _choice(key, value, SEVERITIES)
    if key == "size":
        return _choice(key, value, SIZES)
    if key == "touches":
        return _choice(key, value, TOUCHES)
    if key == "phase":
        return _phase(value, phases)
    if key == "wait":
        if value != "human":
            _text(key, value)
        return value
    if key == "group":
        _text(key, value)
        return value
    if key == "files":
        return _files(value)
    if key == "blocks":
        return _blocks(value, owner)
    if key == "footprint":
        if not _FOOTPRINT.fullmatch(value):
            raise FieldError(f"footprint: {value!r} is not 7-40 lowercase hex digits")
        return value
    if key == "prio":
        if not _PRIO.fullmatch(value):
            raise FieldError(f"prio: {value!r} is not a positive integer without leading zeros")
        return value
    return _classified(value)
