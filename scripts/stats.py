"""
MAS-Flow stats: where the time goes and what each gate catches.

Two sources:
  - <state_dir>/events.jsonl, written by `masflow.py log` (one event per agent result): lead time per
    story, runs and rejections per gate.
  - Claude Code subagent transcripts (optional): active time, peak context and runs per agent.
"""
from __future__ import annotations

import collections
import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

IDLE_GAP_SECONDS = 300  # a longer pause inside a transcript is waiting (limits, permissions, sleep), not work
GATES = ("guard", "security", "tester", "masflow")
MAX_LINE = 8 * 1024 * 1024  # a longer transcript line is skipped, never parsed
MAX_META = 64 * 1024
OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOCTTY
TOKEN_KINDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
LOG_LINE = re.compile(r"^- \S+ (?:\S+ )?([\w-]+)(?::[\w-]+)? (success|warnings|needs_info|rejected|needs_human|error)\b")


def parse_time(raw: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- events

def story_stats(events: list[dict]) -> list[dict]:
    stories: dict[str, dict] = {}
    for event in events:
        story = event.get("story")
        when = parse_time(event.get("ts", ""))
        if not story or when is None:
            continue
        entry = stories.setdefault(story, {"story": story, "track": event.get("track"), "first": when, "last": when,
                                           "events": 0, "rejected": 0, "needs_human": 0, "slices_closed": set()})
        entry["first"], entry["last"] = min(entry["first"], when), max(entry["last"], when)
        entry["track"] = event.get("track") or entry["track"]
        entry["events"] += 1
        entry["rejected"] += event.get("status") == "rejected"
        entry["needs_human"] += event.get("status") == "needs_human"
        if event.get("slice_status") == "closed":
            entry["slices_closed"].add(str(event.get("slice")))
    result = []
    for entry in stories.values():
        result.append({**entry, "lead_hours": round((entry["last"] - entry["first"]).total_seconds() / 3600, 1),
                       "first": entry["first"].isoformat(), "last": entry["last"].isoformat(),
                       "slices_closed": len(entry["slices_closed"])})
    return sorted(result, key=lambda e: e["last"], reverse=True)


def gate_stats(events: list[dict]) -> list[dict]:
    """Runs and rejections per gate: a gate that never rejects is a candidate to run less often."""
    gates: dict[str, collections.Counter] = {}
    for event in events:
        agent = event.get("agent")
        if agent not in GATES or (agent == "masflow" and event.get("mode") not in ("checks", "verify")):
            continue
        name = f"{agent} {event['mode']}" if event.get("mode") else agent
        gates.setdefault(name, collections.Counter())[event.get("status")] += 1
    rows = []
    for name, counts in sorted(gates.items()):
        runs = sum(counts.values())
        rows.append({"gate": name, "runs": runs, "rejected": counts["rejected"], "warnings": counts["warnings"],
                     "needs_human": counts["needs_human"], "reject_rate": round(counts["rejected"] / runs, 2) if runs else 0})
    return rows


def log_stats(handoff_body: str) -> dict:
    """Agent/status counts from Execution Log lines (for stories logged before events.jsonl existed)."""
    agents: collections.Counter = collections.Counter()
    statuses: collections.Counter = collections.Counter()
    for line in handoff_body.splitlines():
        match = LOG_LINE.match(line)
        if match:
            agents[match.group(1)] += 1
            statuses[match.group(2)] += 1
    return {"agents": dict(agents.most_common()), "statuses": dict(statuses.most_common())}


# --------------------------------------------------------------------------- transcripts

def transcripts_dir(workspace: Path, explicit: str | None = None) -> Path | None:
    if explicit:
        return Path(explicit) if Path(explicit).is_dir() else None
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(workspace))
    home = Path.home()
    bases = [Path(os.environ["CLAUDE_CONFIG_DIR"])] if os.environ.get("CLAUDE_CONFIG_DIR") else []
    bases += [home / ".claude", *sorted((home / ".config" / "claude").glob("*")), home / ".config" / "claude"]
    for base in bases:
        candidate = base / "projects" / slug
        if candidate.is_dir():
            return candidate
    return None


class _Refused(OSError):
    """A path that is not a plain, unlinked, regular file."""


class Transcript(NamedTuple):
    """What one subagent transcript contributes; raw lines and records are never kept."""
    kind: str
    first: datetime | None
    active: float
    idle: float
    peak: int
    output: int
    usage: tuple  # one (when, message id, input, output, cache_creation, cache_read, type) per message id
    skipped_records: int


class Loaded(NamedTuple):
    files: list
    skipped_files: int
    skipped_records: int


def _open_regular(path: str) -> tuple[int, int]:
    """Read-only no-follow open of a regular, unlinked file; returns (descriptor, size at open)."""
    descriptor = os.open(path, OPEN_FLAGS)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise _Refused(f"{path} is not a regular file")
        if info.st_nlink != 1:
            raise _Refused(f"{path} is hard-linked")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor, info.st_size


def _fdopen(descriptor: int):
    try:
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def _read_kind(path: str) -> tuple[str, bool]:
    """(agent type, refused): a missing meta file is `?` and not a refusal; an unsafe or oversize one is both."""
    try:
        descriptor, _ = _open_regular(path)
    except FileNotFoundError:
        return "?", False
    except OSError:
        return "?", True
    try:
        with _fdopen(descriptor) as handle:
            raw = handle.read(MAX_META + 1)
    except OSError:
        return "?", True
    if len(raw) > MAX_META:
        return "?", True
    try:
        meta = json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        return "?", False
    kind = meta.get("agentType") if isinstance(meta, dict) else None
    return (kind if isinstance(kind, str) else "?"), False


def _usage_row(entry: dict, when: datetime) -> tuple | None:
    """(when, message id as recorded, 4 token ints, type) of an assistant record, or None when its usage is unusable."""
    message = entry.get("message")
    if not isinstance(message, dict):
        return None
    usage, message_id = message.get("usage"), message.get("id")
    if not isinstance(usage, dict):
        return None
    values = []
    for kind in TOKEN_KINDS:
        value = usage.get(kind, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        values.append(value)
    return (when, message_id, *values, "assistant")


def _read_transcript(path: str, kind: str, skip_sidechain: bool = False) -> Transcript:
    """Bounded read: lines over MAX_LINE are discarded in chunks, reading stops at the size seen at open.

    With `skip_sidechain` a record marked `isSidechain: true` adds no time, peak or usage.
    """
    descriptor, size = _open_regular(path)
    previous = first = None
    active = idle = 0.0
    peak = skipped = consumed = 0
    output: dict[str, int] = {}
    rows: dict[str, tuple] = {}
    with _fdopen(descriptor) as handle:
        while consumed < size:
            raw = handle.readline(MAX_LINE + 1)
            if not raw:
                break
            consumed += len(raw)
            if len(raw) > MAX_LINE and not raw.endswith(b"\n"):
                skipped += 1
                while True:
                    chunk = handle.readline(MAX_LINE)
                    consumed += len(chunk)
                    if not chunk or chunk.endswith(b"\n"):
                        break
                continue
            text = raw.decode("utf-8", errors="replace")
            if not text.strip():
                continue
            try:
                entry = json.loads(text)
            except (ValueError, RecursionError):
                skipped += 1
                continue
            if skip_sidechain and isinstance(entry, dict) and entry.get("isSidechain") is True:
                continue
            when = parse_time(entry.get("timestamp")) if isinstance(entry, dict) else None
            if when is None:
                if not isinstance(entry, dict) or entry.get("type") == "assistant":
                    skipped += 1
                continue
            first = first or when
            if previous is not None:
                gap = (when - previous).total_seconds()
                if gap > IDLE_GAP_SECONDS:
                    idle += gap
                else:
                    active += gap
            previous = when
            if entry.get("type") != "assistant":
                continue
            row = _usage_row(entry, when)
            if row is None:
                skipped += 1
                continue
            peak = max(peak, row[2] + row[4] + row[5])
            output[str(row[1])] = row[3]
            if isinstance(row[1], str):
                rows[row[1]] = row  # the last record of an id, as `output` keeps
            else:
                skipped += 1  # no dedupe key: counted in the stats above, left out of tokens per story
    return Transcript(kind, first, active, idle, peak, sum(output.values()), tuple(rows.values()), skipped)


def read_transcripts(directory: Path) -> Loaded:
    """Every `*/subagents/*.jsonl` under `directory`, read once; unsafe or unreadable files are counted, never followed."""
    refused = [0]

    def walk_error(_: OSError) -> None:
        refused[0] += 1

    files: list[Transcript] = []
    skipped_records = 0
    for dirpath, dirnames, filenames in os.walk(str(directory), followlinks=False, onerror=walk_error):
        dirnames.sort()
        if os.path.basename(dirpath) != "subagents":
            continue
        refused[0] += sum(name.endswith(".jsonl") for name in dirnames)
        for name in sorted(filenames):
            if not name.endswith(".jsonl"):
                continue
            path = os.path.join(dirpath, name)
            kind, bad_meta = _read_kind(path[: -len(".jsonl")] + ".meta.json")
            refused[0] += bad_meta
            try:
                transcript = _read_transcript(path, kind)
            except OSError:
                refused[0] += 1
                continue
            files.append(transcript)
            skipped_records += transcript.skipped_records
    return Loaded(files, refused[0], skipped_records)


def recent(loaded: Loaded, days: int | None) -> list[Transcript]:
    """Transcripts whose first record is within the last `days` (all of them without `days`)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days) if days else None
    return [t for t in loaded.files if t.first is not None and not (cutoff and t.first < cutoff)]


def transcript_stats(directory: Path, days: int | None = None, loaded: Loaded | None = None) -> dict:
    """Active time, runs, peak context and output tokens per agent type, from subagent transcripts."""
    loaded = loaded or read_transcripts(directory)
    agents: dict[str, dict] = {}
    for transcript in recent(loaded, days):
        row = agents.setdefault(transcript.kind, {"agent": transcript.kind, "runs": 0, "active_s": 0.0, "idle_s": 0.0,
                                                  "peak": 0, "out": 0})
        row["runs"] += 1
        row["active_s"] += transcript.active
        row["idle_s"] += transcript.idle
        row["peak"] += transcript.peak
        row["out"] += transcript.output
    total = sum(row["active_s"] for row in agents.values()) or 1.0
    rows = [{"agent": row["agent"], "runs": row["runs"], "share": round(row["active_s"] / total, 3),
             "active_min": round(row["active_s"] / 60, 1), "avg_min": round(row["active_s"] / row["runs"] / 60, 1),
             "avg_peak_context": round(row["peak"] / row["runs"]), "avg_output_tokens": round(row["out"] / row["runs"])}
            for row in agents.values()]
    return {"directory": str(directory), "active_hours": round(total / 3600, 1),
            "idle_hours": round(sum(row["idle_s"] for row in agents.values()) / 3600, 1),
            "agents": sorted(rows, key=lambda r: -r["active_min"]),
            "skipped_files": loaded.skipped_files, "skipped_records": loaded.skipped_records}


# --------------------------------------------------------------------------- humans and tokens per story

def _story_events(events: list) -> list[tuple[str, datetime, dict]]:
    """(story, time, event) of attributable, timed, non-plan events, in time order."""
    rows = []
    for item in events:
        if not isinstance(item, dict) or "plan" in item:
            continue
        story, when = item.get("story"), parse_time(item.get("ts"))
        if isinstance(story, str) and story and when is not None:
            rows.append((story, when, item))
    rows.sort(key=lambda row: row[1])
    return rows


def _nearest_rank(ordered: list[float], percent: int) -> float:
    return ordered[max(-(-percent * len(ordered) // 100), 1) - 1]


def human_waits(events: list) -> dict:
    """Wall-clock waits: first `needs_human` of a story to its next `human` event (no idle cut); unanswered ones are open."""
    pending: dict[str, datetime] = {}
    minutes: list[float] = []
    for story, when, item in _story_events(events):
        if item.get("agent") == "human":
            started = pending.pop(story, None)
            if started is not None:
                minutes.append((when - started).total_seconds() / 60)
        elif item.get("status") == "needs_human":
            pending.setdefault(story, when)
    minutes.sort()
    return {"count": len(minutes), "p50_min": round(_nearest_rank(minutes, 50), 1) if minutes else None,
            "p75_min": round(_nearest_rank(minutes, 75), 1) if minutes else None, "open_waits": len(pending)}


def human_contacts(events: list) -> dict:
    """`human` events per story (every story seen, 0 allowed); events without a usable story are `unattributed`."""
    per_story: dict[str, int] = {}
    unattributed = 0
    for item in events:
        if not isinstance(item, dict) or "plan" in item:
            continue
        story = item.get("story")
        human = item.get("agent") == "human"
        if isinstance(story, str) and story:
            per_story[story] = per_story.get(story, 0) + human
        else:
            unattributed += human
    return {"per_story": per_story, "unattributed": unattributed}


def story_windows(events: list) -> list[dict]:
    """[{story, start, end, open}]: first event of the story to its successful `archive_story`, else to the last record.

    `end` is None while open. A record inside several windows belongs to the one that started last.
    """
    starts: dict[str, datetime] = {}
    archived: dict[str, list[datetime]] = {}
    for story, when, item in _story_events(events):
        starts.setdefault(story, when)
        if item.get("agent") == "masflow" and item.get("mode") == "archive_story" and item.get("status") == "success":
            archived.setdefault(story, []).append(when)
    windows = []
    for story, start in starts.items():
        end = next((when for when in archived.get(story, []) if when >= start), None)
        windows.append({"story": story, "start": start, "end": end, "open": end is None})
    return sorted(windows, key=lambda window: window["start"])


def token_records(loaded: Loaded, days: int | None) -> list[tuple]:
    return [row for transcript in recent(loaded, days) for row in transcript.usage]


def window_of(ordered: list[dict], when: datetime) -> dict | None:
    """The window of `ordered` (latest start first) that holds `when`: the one that started last wins, else None."""
    for window in ordered:
        if window["start"] <= when and (window["end"] is None or when <= window["end"]):
            return window
    return None


def tokens_per_story(windows: list[dict], records: list[tuple]) -> dict:
    """Tokens of `message.usage` per story, once per message id, by record timestamp; the rest is `unattributed`."""
    ordered = sorted(windows, key=lambda window: window["start"], reverse=True)
    per_story = {window["story"]: {**dict.fromkeys(TOKEN_KINDS, 0), "open": window["open"]} for window in windows}
    unattributed = dict.fromkeys(TOKEN_KINDS, 0)
    seen: set[str] = set()
    for when, message_id, *values, _type in records:
        if message_id in seen:
            continue
        seen.add(message_id)
        window = window_of(ordered, when)
        target = per_story[window["story"]] if window else unattributed
        for kind, value in zip(TOKEN_KINDS, values):
            target[kind] += value
    return {"per_story": per_story, "unattributed": unattributed}


# --------------------------------------------------------------------------- rendering

def table(headers: list[str], rows: list[list]) -> str:
    cells = [headers] + [[str(c) for c in row] for row in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(headers))]
    return "\n".join("  " + "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in cells)


def render(report: dict) -> str:
    parts = []
    if report.get("stories"):
        parts.append("Stories (from events.jsonl)\n" + table(
            ["story", "track", "lead h", "events", "slices closed", "rejected", "needs_human"],
            [[_printable(s["story"]), _printable(s["track"] or "—"), s["lead_hours"], s["events"], s["slices_closed"], s["rejected"], s["needs_human"]]
             for s in report["stories"]]))
    if report.get("gates"):
        parts.append("Gates — runs vs rejections (a gate that never rejects can run less often)\n" + table(
            ["gate", "runs", "rejected", "warnings", "needs_human", "reject rate"],
            [[g["gate"], g["runs"], g["rejected"], g["warnings"], g["needs_human"], f"{g['reject_rate']:.0%}"] for g in report["gates"]]))
    if not report.get("stories") and report.get("log", {}).get("agents"):
        log = report["log"]
        parts.append("Current handoff Execution Log (no events.jsonl yet)\n"
                     + table(["agent", "runs"], [[a, n] for a, n in log["agents"].items()]) + "\n"
                     + table(["status", "count"], [[s, n] for s, n in log["statuses"].items()]))
    transcripts = report.get("transcripts")
    if transcripts:
        parts.append(f"Agent time (Claude Code transcripts, {transcripts['active_hours']} active hours; "
                     f"{transcripts['idle_hours']} h of pauses > 5 min excluded)\n" + table(
            ["agent", "runs", "% time", "avg min", "avg peak ctx", "avg out tok"],
            [[_printable(a["agent"]), a["runs"], f"{a['share']:.0%}", a["avg_min"], a["avg_peak_context"], a["avg_output_tokens"]]
             for a in transcripts["agents"]]))
    elif "transcripts" in report:
        parts.append("Agent time: no Claude Code transcripts found for this workspace (pass --transcripts <dir>).")
    if report.get("budgets"):
        parts.append("Context budgets exceeded\n" + "\n".join(f"  - {p}" for p in report["budgets"]))
    return "\n\n".join(parts) if parts else "No data yet: events are recorded by `masflow.py log`."


def _printable(value: object) -> str:
    """Printable ASCII only (newline and every other control or non-ASCII character becomes `?`)."""
    return "".join(ch if " " <= ch <= "~" else "?" for ch in str(value))


def render_story(report: dict) -> str:
    """Human waits, human contacts and tokens per story, printed after the existing sections."""
    waits = report["human_waits"]
    parts = ["Human waits (needs_human to next human event, wall clock)\n  "
             + (f"{waits['count']} answered, p50 {waits['p50_min']} min, p75 {waits['p75_min']} min, {waits['open_waits']} still open"
                if waits["count"] else f"no human waits ({waits['open_waits']} still open)")]
    contacts = report["human_contacts"]
    parts.append("Human contacts per story\n" + table(
        ["story", "contacts"], [[_printable(s), n] for s, n in contacts["per_story"].items()]
        + [["(unattributed)", contacts["unattributed"]]]))
    tokens = report.get("tokens_per_story")
    if tokens is None:
        parts.append("Tokens per story: no Claude Code transcripts found for this workspace (pass --transcripts <dir>).")
    else:
        rows = [[_printable(s), *[v[k] for k in TOKEN_KINDS], "open" if v["open"] else "closed"]
                for s, v in tokens["per_story"].items()]
        rows.append(["(unattributed)", *[tokens["unattributed"][k] for k in TOKEN_KINDS], "-"])
        parts.append("Tokens per story (message.usage by timestamp, once per message id)\n" + table(
            ["story", "input", "output", "cache write", "cache read", "window"], rows))
    transcripts = report.get("transcripts") or {}
    if transcripts.get("skipped_files") or transcripts.get("skipped_records"):
        parts.append(f"Transcripts skipped: {transcripts['skipped_files']} files, {transcripts['skipped_records']} records")
    return "\n\n".join(parts)
