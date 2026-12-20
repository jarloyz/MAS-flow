"""
MAS-Flow release status: a read-only report of each project's release commit (states, pace, verdict).

Writes nothing and takes no lock: no state, card, index or event is created, and `record`/`log` are never called.
It fails closed: an invalid release block gives `needs_human`; an unreadable or hostile store (symlink, FIFO,
directory, oversized `board.md`, deeply nested event line) gives an `error` envelope, never a traceback or a hang.
Every card track goes through `releasepace.normal_track` before it is used.
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from pathlib import Path

import boardview
import hygiene
import releaseconfig
import releasepace
import state
import statebudget
from cardstore import CardError, CardStore
from hygiene import HygieneError
from state import EventLogError

LOG = logging.getLogger("masflow.releasestatus")

ID_LIMIT = 1200
GOAL_LIMIT = 5000
_DONE, _PROGRESS, _NOT_STARTED = "done", "in_progress", "not_started"
_RANK = {_PROGRESS: 2, _NOT_STARTED: 1, _DONE: 0}
_READ_ERRORS = (CardError, HygieneError, EventLogError, OSError, ValueError, UnicodeDecodeError, RecursionError)


def _envelope(status: str, summary: str, data: dict, log: str) -> dict:
    return {"agent": "masflow", "status": status, "summary": summary, "data": data, "handoff_log": log}


def _from_card_store(state_dir: Path) -> dict[str, tuple[str, str]]:
    found: dict[str, tuple[str, str]] = {}
    for _path, card in CardStore(state_dir / boardview.CARDS_DIR).cards(include_archive=True):
        status = _DONE if card.status == "done" else _PROGRESS if card.status == "in_progress" else _NOT_STARTED
        found[card.id] = (status, releasepace.normal_track(card.fields.get("track")))
    return found


def _from_board_md(state_dir: Path) -> dict[str, tuple[str, str]]:
    size, raw = statebudget.read_capped(state_dir / boardview.BOARD_NAME, statebudget.READ_CAP)
    if size > statebudget.READ_CAP:
        raise ValueError(f"{boardview.BOARD_NAME} is larger than {statebudget.READ_CAP} bytes")
    found: dict[str, tuple[str, str]] = {}
    for card in hygiene.parse_board(raw.decode("utf-8")):
        status = _DONE if card.column == "Done" else _PROGRESS if card.column == "In Progress" else _NOT_STARTED
        track = releasepace.normal_track(hygiene.track_of(card))
        for card_id in card.ids:
            if card_id not in found or _RANK[status] > _RANK[found[card_id][0]]:
                found[card_id] = (status, track)
    return found


def _read_cards(state_dir: Path) -> dict[str, tuple[str, str]]:
    if boardview.is_active(state_dir):
        return _from_card_store(state_dir)
    return _from_board_md(state_dir)


def _report(release: releaseconfig.Release, cards: dict, events: list, today: date, now: datetime) -> dict:
    rows: list[dict] = []
    unknown: list[str] = []
    for card_id in release.commit:
        if card_id in cards:
            status, track = cards[card_id]
        else:
            status, track = _NOT_STARTED, releasepace.NO_TRACK
            unknown.append(card_id)
        rows.append({"id": card_id, "state": status, "track": track})
    paces = releasepace.pace(events, now)
    in_progress = [(row["id"], row["track"]) for row in rows if row["state"] == _PROGRESS]
    late = releasepace.late(in_progress, releasepace.starts(events), paces, now)
    days_left = (release.next - today).days
    outcome = releasepace.forecast(rows, paces, days_left, late)
    tracks: dict[str, dict] = {}
    for row in rows:
        if row["state"] == _DONE or row["track"] in tracks:
            continue
        entry = paces.get(row["track"])
        tracks[row["track"]] = (
            {"closed": entry["closed"], "throughput_week": entry["throughput_week"],
             "median_lead_hours": entry["median_lead_hours"], "pace": True}
            if entry else {"closed": 0, "throughput_week": 0.0, "median_lead_hours": None, "pace": False}
        )
    ids = {name: [row["id"] for row in rows if row["state"] == name] for name in (_DONE, _PROGRESS, _NOT_STARTED)}
    return {
        "date": release.next.isoformat(), "cadence": release.cadence, "weekday": release.weekday, "goal": release.goal,
        "capacity_hours_week": release.capacity_hours_week, "days_left": days_left,
        "counts": {name: len(values) for name, values in ids.items()}, "ids": ids,
        "unknown": unknown, "late": late, "tracks": tracks, "verdict": outcome["verdict"], "drop": outcome["drop"],
    }


def run(state_dir: Path, projects: list, *, today: date, now: datetime) -> dict:
    """Envelope with `data.projects` in config order, or `needs_human` (invalid config) or `error` (unreadable store)."""
    state_dir = Path(state_dir)
    found = [line for project in projects for line in releaseconfig.problems(project)]
    if found:
        return _envelope("needs_human", "release config is invalid", {"problems": found}, "release status: config invalid")
    try:
        releases = [releaseconfig.parse(project) for project in projects]
        cards: dict = {}
        events: list = []
        if any(release is not None for release in releases):
            cards = _read_cards(state_dir)
            events = state.read_events(state_dir)
        result = []
        for project, release in zip(projects, releases):
            name = project.get("name", "?")
            result.append({"project": name, "release": None if release is None else _report(release, cards, events, today, now)})
    except _READ_ERRORS as exc:
        cause = releaseconfig.escape(f"{type(exc).__name__}: {exc}", 500)
        LOG.warning("release status: store unreadable: %s", cause)
        return _envelope("error", f"release status cannot read the state: {cause}", {"error": cause},
                         "release status: state unreadable")
    return _envelope("success", f"release status for {len(result)} project(s)", {"projects": result},
                     "release status: ok")


def _esc(items: list, limit: int = ID_LIMIT) -> str:
    return ", ".join(releaseconfig.escape(item, limit) for item in items)


def _release_lines(release: dict) -> list[str]:
    days = release["days_left"]
    when = f"{days} days left" if days >= 0 else f"overdue by {-days} days"
    lines = [
        f"  release: {releaseconfig.escape(release['date'])} {releaseconfig.escape(release['cadence'])} "
        f"{releaseconfig.escape(release['weekday'])}",
        f"  goal: {releaseconfig.escape(release['goal'], GOAL_LIMIT)}",
        f"  {when}",
    ]
    if release["capacity_hours_week"] is not None:
        lines.append(f"  capacity: {release['capacity_hours_week']:g} h/week (information)")
    counts = release["counts"]
    lines.append(f"  done: {counts['done']}, in progress: {counts['in_progress']}, not started: {counts['not_started']}")
    if release["unknown"]:
        lines.append(f"  unknown: {_esc(release['unknown'])}")
    if release["late"]:
        lines.append(f"  late: {_esc(release['late'])}")
    for track, entry in release["tracks"].items():
        label = releaseconfig.escape(track, ID_LIMIT) or "(no track)"
        if entry["pace"]:
            lines.append(f"  {label}: closed {entry['closed']}, throughput {entry['throughput_week']:g}/week, "
                         f"median lead {entry['median_lead_hours']:.1f} h")
        else:
            lines.append(f"  {label} no pace")
    verdict = release["verdict"]
    if verdict == releasepace.NOT_ARRIVE:
        lines.append(f"  verdict: {verdict}: drop {_esc(release['drop'])}")
    else:
        lines.append(f"  verdict: {verdict}")
    return lines


def _line(item: object) -> str:
    """A problem line from `releaseconfig.problems` is already escaped ASCII: keep it, escape anything else."""
    text = str(item)
    return text if text.isascii() and text.isprintable() else releaseconfig.escape(text, 5000)


def render_text(result: dict) -> str:
    """The envelope as ASCII text: each untrusted value is escaped on its own and joined afterwards."""
    data = result.get("data", {}) if isinstance(result, dict) else {}
    status = result.get("status") if isinstance(result, dict) else None
    if status == "needs_human":
        return "\n".join(_line(item) for item in data.get("problems", []))
    if status != "success":
        return f"error: {releaseconfig.escape(data.get('error', '?'), 5000)}"
    lines: list[str] = []
    for entry in data.get("projects", []):
        lines.append(f"project {releaseconfig.escape(entry['project'], ID_LIMIT)}")
        if entry["release"] is None:
            lines.append("  no release configured")
        else:
            lines.extend(_release_lines(entry["release"]))
    return "\n".join(lines)
