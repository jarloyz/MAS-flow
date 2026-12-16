"""
Peak context of the main Claude Code session per story and of each agent role, for `masflow.py stats`.

The main session is every `<directory>/<session>.jsonl` (siblings of the `<session>/subagents/` folders that
`stats.read_transcripts` reads). Files go through the hardened reader of `stats`; only counts, sizes and
sanitized names ever leave this module, never transcript text.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import stats

MAX_CONTEXT = 100_000_000  # a larger sum is not a measurement
MAX_NAME = 64
ROLE_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
UNKNOWN = "?"
LOWER_BOUND = "Lower bound: {files} files and {records} records could not be read."


def read_main_sessions(directory: Path) -> stats.Loaded:
    """Direct `.jsonl` children of `directory`; unsafe or unreadable ones are counted, never followed."""
    files: list[stats.Transcript] = []
    skipped_files = skipped_records = 0
    try:
        with os.scandir(str(directory)) as entries:
            names = sorted(entry.name for entry in entries if entry.name.endswith(".jsonl"))
    except OSError:
        return stats.Loaded(files, 1, 0)
    for name in names:
        try:
            transcript = stats._read_transcript(os.path.join(str(directory), name), "main", skip_sidechain=True)
        except OSError:
            skipped_files += 1
            continue
        files.append(transcript)
        skipped_records += transcript.skipped_records
    return stats.Loaded(files, skipped_files, skipped_records)


def _context(row: tuple) -> int | None:
    """Input + cache creation + cache read of a usage row, or None when it is not a measurement."""
    total = row[2] + row[4] + row[5]
    return total if 0 < total <= MAX_CONTEXT else None


def _role(kind: object) -> str:
    return kind if isinstance(kind, str) and ROLE_NAME.fullmatch(kind) else UNKNOWN


def _story(story: object) -> str:
    return stats._printable(story)[:MAX_NAME]


def _main(main: stats.Loaded, windows: list[dict], days: int | None) -> dict:
    ordered = sorted(windows, key=lambda window: window["start"], reverse=True)
    earliest: dict[str, tuple] = {}
    for index, transcript in enumerate(stats.recent(main, days)):
        for row in transcript.usage:
            known = earliest.get(row[1])
            if known is None or row[0] < known[0][0]:
                earliest[row[1]] = (row, index)
    peaks: dict[str | None, int | None] = {}
    sessions: dict[str | None, set[int]] = {}
    for row, index in earliest.values():
        context = _context(row)
        if context is None:
            continue
        window = stats.window_of(ordered, row[0])
        key = window["story"] if window else None
        peaks[key] = max(peaks.get(key) or 0, context)
        sessions.setdefault(key, set()).add(index)
    return {
        "per_story": [{"story": _story(window["story"]), "peak": peaks.get(window["story"]),
                       "sessions": len(sessions.get(window["story"], ())), "open": window["open"]} for window in windows],
        "unattributed": {"peak": peaks.get(None), "sessions": len(sessions.get(None, ()))},
        "skipped_files": main.skipped_files, "skipped_records": main.skipped_records,
        "partial": main.skipped_files > 0 or main.skipped_records > 0,
    }


def _agents(agents: stats.Loaded, days: int | None) -> list[dict]:
    chosen = stats.recent(agents, days) if days else list(agents.files)
    roles: dict[str, dict] = {}
    for transcript in chosen:
        row = roles.setdefault(_role(transcript.kind), {"agent": "", "runs": 0, "measured": 0, "peak": None})
        row["runs"] += 1
        contexts = [context for context in map(_context, transcript.usage) if context is not None]
        if contexts:
            row["measured"] += 1
            row["peak"] = max(row["peak"] or 0, *contexts)
    return [{**row, "agent": name} for name, row in sorted(roles.items())]


def peaks(main: stats.Loaded, agents: stats.Loaded, windows: list[dict], days: int | None) -> dict:
    """The `context_peaks` report: main-session peak per story and peak per agent role (`null` when unmeasured)."""
    return {"main": _main(main, windows, days), "agents": _agents(agents, days)}


def _peak(value: int | None) -> object:
    return "unavailable" if value is None else value


def render(report: dict | None) -> str:
    if report is None:
        return "Peak context: no Claude Code transcripts found for this workspace (pass --transcripts <dir>)."
    main = report["main"]
    rows = [[story["story"], _peak(story["peak"]), story["sessions"], "open" if story["open"] else "closed"]
            for story in main["per_story"]]
    rows.append(["(unattributed)", _peak(main["unattributed"]["peak"]), main["unattributed"]["sessions"], "-"])
    parts = ["Peak context of the main session per story (input + cache write + cache read)\n"
             + stats.table(["story", "peak ctx", "sessions", "window"], rows)
             + "\n  includes every main session active in the story window"]
    parts.append("Peak context per agent role\n" + stats.table(
        ["agent", "runs", "measured", "peak ctx"],
        [["(unattributed)" if role["agent"] == UNKNOWN else role["agent"], role["runs"], role["measured"], _peak(role["peak"])]
         for role in report["agents"]]))
    if main["partial"]:
        parts.append("  " + LOWER_BOUND.format(files=main["skipped_files"], records=main["skipped_records"]))
    return "\n\n".join(parts)
