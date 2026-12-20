"""Pace per track, late cards, release verdict and drop list (pure: no file, clock or env access)."""
from __future__ import annotations

from datetime import datetime, timedelta

from stats import parse_time, story_windows

WINDOW_DAYS = 28
NO_TRACK = ""
_TRACK_LIMIT = 32
_STATES = ("done", "in_progress", "not_started")
ARRIVES = "arrives"
AT_RISK = "at risk"
NOT_ARRIVE = "does not arrive"


def normal_track(value: object) -> str:
    """`value` when a non-empty str of at most 32 chars, else NO_TRACK; never raises."""
    if isinstance(value, str) and 0 < len(value) <= _TRACK_LIMIT:
        return value
    return NO_TRACK


def median(values: list[float]) -> float | None:
    """Classic median: mean of the two middle values when n is even, None when empty."""
    ordered = sorted(values)
    if not ordered:
        return None
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2


def _windows(events: object) -> list[dict]:
    # Accepted fail-soft: any error inside story_windows yields [] (no pace, verdict at risk).
    try:
        return list(story_windows(events if isinstance(events, list) else []))
    except (OverflowError, ValueError, TypeError, AttributeError):
        return []


def _story_track(events: list, story: str, start: datetime, end: datetime) -> str:
    """Last valid track among the story's non-plan dict events with start <= ts <= end."""
    found = NO_TRACK
    rows = []
    for item in events:
        if not isinstance(item, dict) or "plan" in item or item.get("story") != story:
            continue
        when = parse_time(item.get("ts"))
        if when is None:
            continue
        try:
            if start <= when <= end:
                rows.append((when, item))
        except (OverflowError, ValueError, TypeError):
            continue
    try:
        rows.sort(key=lambda row: row[0])
    except (OverflowError, ValueError, TypeError):
        return NO_TRACK
    for _, item in rows:
        track = normal_track(item.get("track"))
        if track != NO_TRACK:
            found = track
    return found


def pace(events: list, now: datetime) -> dict[str, dict]:
    """Per track with a story closed in (now - 28 d, now]: closed, throughput_week, median_lead_hours."""
    leads: dict[str, list[float]] = {}
    for window in _windows(events):
        start, end = window.get("start"), window.get("end")
        if end is None:
            continue
        try:
            if not (now - timedelta(days=WINDOW_DAYS) < end <= now):
                continue
            lead = (end - start).total_seconds() / 3600
            track = _story_track(events, window["story"], start, end)
        except (OverflowError, ValueError, TypeError):
            continue
        if track == NO_TRACK:
            continue
        leads.setdefault(track, []).append(lead)
    return {
        track: {"closed": len(values), "throughput_week": len(values) / 4, "median_lead_hours": median(values)}
        for track, values in leads.items()
    }


def starts(events: list) -> dict[str, datetime]:
    """{story: start} for open and closed windows."""
    return {window["story"]: window["start"] for window in _windows(events)}


def late(in_progress: list[tuple[str, str]], starts: dict, paces: dict, now: datetime) -> list[str]:
    """Card ids in input order whose age exceeds twice the median lead of their track."""
    result: list[str] = []
    for card_id, track in in_progress:
        entry = paces.get(track) if isinstance(track, str) else None
        start = starts.get(card_id) if isinstance(card_id, str) else None
        if not isinstance(entry, dict) or start is None:
            continue
        median_hours = entry.get("median_lead_hours")
        if median_hours is None:
            continue
        try:
            if (now - start).total_seconds() / 3600 > 2 * median_hours:
                result.append(card_id)
        except (OverflowError, ValueError, TypeError):
            continue
    return result


def _ordered(rows: list[tuple[int, str, str]]) -> list[str]:
    """Ids with all not_started before all in_progress, each group by commit position ascending."""
    ordered = [row for state in ("not_started", "in_progress") for row in sorted((r for r in rows if r[1] == state), key=lambda r: r[0])]
    return [row[2] for row in ordered]


def forecast(cards: list[dict], paces: dict, days_left: int, late_ids: list[str]) -> dict:
    """Verdict (arrives | at risk | does not arrive) and the drop list for the commit."""
    rows: list[tuple[int, str, str, str]] = []  # position, state, id, track
    for position, card in enumerate(cards if isinstance(cards, list) else []):
        card = card if isinstance(card, dict) else {}
        state = card.get("state") if card.get("state") in _STATES else "not_started"
        rows.append((position, state, str(card.get("id", "")), normal_track(card.get("track"))))
    pending = [row for row in rows if row[1] != "done"]
    if not pending:
        return {"verdict": ARRIVES, "drop": []}
    if not isinstance(days_left, int) or isinstance(days_left, bool) or days_left < 0:
        return {"verdict": NOT_ARRIVE, "drop": _ordered([(r[0], r[1], r[2]) for r in pending])}
    dropped: list[tuple[int, str, str]] = []
    for track, entry in paces.items():
        mine = [row for row in pending if row[3] == track]
        closed = entry.get("closed", 0) if isinstance(entry, dict) else 0
        if not isinstance(closed, int) or isinstance(closed, bool):
            closed = 0
        capacity = (closed * days_left) // WINDOW_DAYS
        excess = max(len(mine) - capacity, 0)
        if excess:
            pick = [row for state in ("not_started", "in_progress") for row in sorted(
                (r for r in mine if r[1] == state), key=lambda r: r[0], reverse=True)]
            dropped.extend((r[0], r[1], r[2]) for r in pick[:excess])
    if dropped:
        return {"verdict": NOT_ARRIVE, "drop": _ordered(dropped)}
    unpaced = any(row[3] not in paces for row in pending)
    return {"verdict": AT_RISK if late_ids or unpaced else ARRIVES, "drop": []}
