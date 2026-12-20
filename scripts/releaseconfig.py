"""Validation of the optional per-project `release` config block (pure: no I/O)."""
from __future__ import annotations

import datetime
import math
import re
import unicodedata
from dataclasses import dataclass

CADENCES: tuple[str, ...] = ("weekly", "twice-weekly", "biweekly")
WEEKDAYS: tuple[str, ...] = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
KEYS: tuple[str, ...] = ("cadence", "weekday", "next", "goal", "commit", "capacity_hours_week")
GOAL_LIMIT = 500
COMMIT_ITEM_LIMIT = 120
_OPTIONAL = frozenset({"capacity_hours_week"})
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REJECTED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"})


@dataclass(frozen=True)
class Release:
    cadence: str
    weekday: str
    next: datetime.date
    goal: str
    commit: tuple[str, ...]
    capacity_hours_week: float | None


def escape(text: object, limit: int = 200) -> str:
    """Untrusted text as at most `limit` printable ASCII characters (same semantics as `masflow.escape_ascii`)."""
    return ascii(str(text))[1:-1][:limit]


def _has_rejected_char(text: str) -> bool:
    return any(unicodedata.category(char) in _REJECTED_CATEGORIES for char in text)


def _date_problem(value: object) -> str | None:
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        return "must be a date string YYYY-MM-DD"
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return "is not a valid calendar date"
    return None


def _key_reason(key: str, value: object) -> str | None:
    """Why `value` is wrong for `key` taken on its own, or None."""
    if key == "cadence":
        return None if value in CADENCES and isinstance(value, str) else f"must be one of {', '.join(CADENCES)}"
    if key == "weekday":
        return None if value in WEEKDAYS and isinstance(value, str) else f"must be one of {', '.join(WEEKDAYS)}"
    if key == "next":
        return _date_problem(value)
    if key == "goal":
        if not isinstance(value, str) or not value:
            return "must be a non-empty string"
        return None if len(value) <= GOAL_LIMIT else f"must be at most {GOAL_LIMIT} characters"
    if key == "commit":
        if not isinstance(value, list) or not value:
            return "must be a non-empty list of strings"
        for item in value:
            if not isinstance(item, str) or not item:
                return "items must be non-empty strings"
            if len(item) > COMMIT_ITEM_LIMIT:
                return f"items must be at most {COMMIT_ITEM_LIMIT} characters"
            if _has_rejected_char(item):
                return "items must not contain control or line-separator characters"
        if len(set(value)) != len(value):
            return "items must be unique"
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "must be a number"
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite or value <= 0:
        return "must be a finite number greater than 0"
    return None


def problems(project: object) -> list[str]:
    """One line per problem in `project["release"]`; an absent block has none, a non-object project fails closed."""
    if not isinstance(project, dict):
        return ["project ?: release cannot be validated, project is not an object"]
    if "release" not in project:
        return []
    prefix = f"project {escape(project.get('name', '?'))}: release"
    block = project["release"]
    if not isinstance(block, dict):
        return [f"{prefix} must be an object"]
    lines: list[str] = []
    for key in sorted(str(k) for k in block if k not in KEYS):
        lines.append(f"{prefix}.{escape(key)} is not a known key")
    bad: set[str] = set()
    for key in KEYS:
        if key not in block:
            if key not in _OPTIONAL:
                lines.append(f"{prefix}.{key} is required")
                bad.add(key)
            continue
        reason = _key_reason(key, block[key])
        if reason:
            lines.append(f"{prefix}.{key} {reason}")
            bad.add(key)
    if not bad.intersection(("weekday", "next")):
        expected = WEEKDAYS.index(block["weekday"])
        if datetime.date.fromisoformat(block["next"]).weekday() != expected:
            lines.append(f"{prefix}.next is not a {block['weekday']}")
    return lines


def parse(project: object) -> Release | None:
    """The validated release block as a `Release`, None when absent; raises ValueError with the first problem."""
    found = problems(project)
    if found:
        raise ValueError(found[0])
    if not isinstance(project, dict) or "release" not in project:
        return None
    block = project["release"]
    capacity = block.get("capacity_hours_week")
    return Release(
        cadence=block["cadence"],
        weekday=block["weekday"],
        next=datetime.date.fromisoformat(block["next"]),
        goal=block["goal"],
        commit=tuple(block["commit"]),
        capacity_hours_week=None if capacity is None else float(capacity),
    )
