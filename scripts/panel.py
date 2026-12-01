"""Read-only data layer of the control panel.

`build` reads the state directory and returns a JSON-serialisable dict. It never writes, never takes a lock,
never spawns a process and never raises on a missing, unreadable or malformed input: the affected section
reports `available: false` with one fixed reason word. Every string that comes from a file or the config
passes `clean` before it leaves this module.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from pathlib import Path

import hygiene
import runs
import state

FIELD_MAX = 120
READY_LIMIT = 7
LINE_CAP = 2000
MAX_FILE_BYTES = 4_000_000
MARK = "…"

PIPELINE_KEYS = ("story", "title", "phase", "status", "current_slice", "next_agent", "next_task")

_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_SPACES = re.compile(r"\s+")
_DROPPED = frozenset(("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"))
_VARIATION = frozenset(list(range(0xFE00, 0xFE10)) + list(range(0xE0100, 0xE01F0)))
_ANGLES = str.maketrans({"<": "‹", ">": "›"})
_LEADING_SPAN = re.compile(r"^\s*\*\*[^*]*\*\*")
_VERIFY_LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) (green|red|error) — ")


def clean(text: object, limit: int = FIELD_MAX) -> str:
    """Make a value safe to render: no control or invisible characters, no angle brackets, bounded length."""
    value = str(text)[:LINE_CAP]
    value = _OSC.sub("", value)
    value = runs.ANSI.sub("", value)
    value = _SPACES.sub(" ", value)
    value = "".join(
        char for char in value
        if unicodedata.category(char) not in _DROPPED and ord(char) not in _VARIATION
    )
    value = value.translate(_ANGLES).strip()
    if len(value) > limit:
        value = value[: max(limit - len(MARK), 0)] + MARK
    return value[:limit]


def _clean_or_none(value: object) -> str | None:
    return None if value is None else clean(value)


def read_text(path: Path) -> tuple[str | None, str | None]:
    """`(text, None)` or `(None, reason)`; the reason is one of the fixed words, never exception text."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None, "too large"
        with path.open("rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "unreadable"
    if len(raw) > MAX_FILE_BYTES:
        return None, "too large"
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "unreadable"


def _capped(text: str) -> str:
    return "\n".join(line[:LINE_CAP] for line in text.splitlines()) + "\n"


def _unavailable(reason: str) -> dict:
    return {"available": False, "reason": reason}


def _read_capped(path: Path) -> tuple[str | None, str | None]:
    text, reason = read_text(path)
    return (None if text is None else _capped(text)), reason


# --------------------------------------------------------------------------- pipeline

def _pipeline(state_dir: Path) -> dict:
    text, reason = _read_capped(state_dir / "handoff.md")
    if text is None:
        return _unavailable(reason or "unreadable")
    meta, _ = state.split_front_matter(text)
    if not meta:
        return _unavailable("malformed")
    result: dict = {"available": True}
    for key in PIPELINE_KEYS:
        value = meta.get(key)
        if value is None:
            result[key] = None
        elif isinstance(value, list):
            result[key] = clean(", ".join(str(item) for item in value))
        else:
            result[key] = clean(value)
    return result


# --------------------------------------------------------------------------- board

def _title(card: hygiene.Card) -> str:
    first = card.text.split("\n", 1)[0][:LINE_CAP]
    start = first.find("[")
    closing = first.find("]", start + 1) if start >= 0 else -1
    rest = first[closing + 1:] if closing >= 0 else ""
    rest = rest.lstrip()
    if rest.startswith("~~"):
        rest = rest[2:]
    while True:
        match = _LEADING_SPAN.match(rest)
        if match is None:
            break
        rest = rest[match.end():]
    return clean(rest.split(" · ", 1)[0])


def _columns_present(text: str) -> list[str]:
    seen = [line[3:].strip() for line in text.splitlines() if line.startswith("## ")]
    return [column for column in hygiene.KNOWN_COLUMNS if column in seen]


def _board_section(text: str, cards: list[hygiene.Card], today: date) -> dict:
    live = [card for card in cards if not card.struck]
    counts = {
        column: sum(1 for card in live if card.column == column) for column in _columns_present(text)
    }
    ready_cards = [card for card in live if card.column == "Ready"]
    blocked = []
    for card in live:
        if card.column != "Blocked":
            continue
        review_date = card.review_date
        blocked.append({
            "id": clean(card.raw_id), "title": _title(card), "owner": _clean_or_none(card.owner),
            "next": _clean_or_none(card.next_action), "review": _clean_or_none(card.review),
            "overdue": review_date is not None and review_date < today,
        })
    return {
        "available": True,
        "counts": counts,
        "ready": [
            {"id": clean(card.raw_id), "priority": _clean_or_none(card.priority), "title": _title(card)}
            for card in ready_cards[:READY_LIMIT]
        ],
        "ready_total": len(ready_cards),
        "blocked": blocked,
        "done_ids": [clean(card_id) for card in cards if card.column == "Done" for card_id in card.ids],
    }


# --------------------------------------------------------------------------- hygiene

def _project_names(config: dict) -> list[str]:
    projects = config.get("projects") if isinstance(config, dict) else None
    if not isinstance(projects, list):
        return []
    return [
        entry["name"] for entry in projects
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    ]


def _hygiene_unknown(reason: str) -> dict:
    return {
        "available": False, "reason": reason, "status": "unknown", "scope": "board_rules", "new": 0,
        "baseline_total": None, "baseline_accepted_at": None, "stored": True,
    }


def _hygiene(
    state_dir: Path, config: dict, cards: list[hygiene.Card] | None, board_reason: str
) -> dict:
    if cards is None:
        return _hygiene_unknown(board_reason)
    try:
        enabled = hygiene.enabled_rules(config)
    except hygiene.HygieneError:
        return _hygiene_unknown("malformed")
    baseline_path = state_dir / hygiene.BASELINE_NAME
    try:
        if baseline_path.stat().st_size > MAX_FILE_BYTES:
            return _hygiene_unknown("too large")
    except OSError:
        return _hygiene_unknown("no baseline")
    try:
        baseline = hygiene.load_baseline(state_dir)
    except hygiene.HygieneError:
        return _hygiene_unknown("no baseline")
    lint = hygiene.lint_board(cards)
    found = {
        rule: [item for item in lint if item.rule == rule]
        for rule in hygiene.BOARD_RULES if enabled[rule]
    }
    report = hygiene.evaluate(found, [], baseline, enabled, _project_names(config))
    total = sum(len(ids) for ids in baseline["findings"].values())
    result = {
        "available": True, "scope": "board_rules",
        "new": sum(len(report.rows[rule]["new"]) for rule in hygiene.BOARD_RULES),
        "baseline_total": total, "baseline_accepted_at": clean(baseline["accepted_at"]), "stored": True,
    }
    if report.drift:
        return {**result, "available": False, "reason": "drift", "status": "unknown"}
    return {**result, "status": "green" if report.green else "red"}


# --------------------------------------------------------------------------- verify

def _age(delta_seconds: float) -> str:
    minutes = max(int(delta_seconds // 60), 0)
    hours, days = minutes // 60, minutes // 1440
    if days:
        return f"{days}d {hours - days * 24}h"
    if hours:
        return f"{hours}h"
    return f"{minutes}m"


def _verify(state_dir: Path, now: datetime) -> dict:
    text, reason = _read_capped(state_dir / "verify_log.md")
    if text is None:
        return _unavailable(reason or "unreadable")
    last: tuple[datetime, str] | None = None
    for line in text.splitlines():
        match = _VERIFY_LINE.match(line)
        if match is None:
            continue
        try:
            last = (datetime.strptime(match.group(1), "%Y-%m-%d %H:%M"), match.group(2))
        except ValueError:
            continue
    if last is None:
        return _unavailable("not found")
    seconds = (now.replace(tzinfo=None) - last[0]).total_seconds()
    return {
        "available": True, "last_run": last[0].strftime("%Y-%m-%d %H:%M"), "result": last[1],
        "age_hours": round(max(seconds, 0) / 3600, 1), "age": _age(seconds),
    }


# --------------------------------------------------------------------------- build

def build(state_dir: Path, config: dict, *, now: datetime | None = None) -> dict:
    moment = now or datetime.now()
    try:
        pipeline = _pipeline(state_dir)
    except Exception:
        pipeline = _unavailable("unreadable")

    cards: list[hygiene.Card] | None = None
    board: dict
    board_reason = "unreadable"
    try:
        text, reason = _read_capped(state_dir / "board.md")
        if text is None:
            board_reason = reason or "unreadable"
            board = _unavailable(board_reason)
        else:
            try:
                cards = hygiene.parse_board(text)
            except hygiene.HygieneError:
                board_reason = "malformed"
                board = _unavailable(board_reason)
            else:
                board = _board_section(text, cards, moment.date())
    except Exception:
        cards = None
        board_reason = "unreadable"
        board = _unavailable(board_reason)

    try:
        hygiene_section = _hygiene(state_dir, config, cards, board_reason)
    except Exception:
        hygiene_section = _hygiene_unknown("unreadable")

    try:
        verify = _verify(state_dir, moment)
    except Exception:
        verify = _unavailable("unreadable")

    return {
        "generated_at": moment.replace(microsecond=0).isoformat(),
        "pipeline": pipeline,
        "board": board,
        "hygiene": hygiene_section,
        "verify": verify,
        "plan": None,
    }
