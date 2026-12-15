"""
MAS-Flow gate yield: how often each gate changed the outcome of a story, crossed with the defects it missed.

Sources (read only): events.jsonl events (passed in) and the `## Escapes` entries of lessons.md plus the
`## Escapes (rotated YYYY-MM-DD)` blocks of lessons_archive.md. Writes nothing.
"""
from __future__ import annotations

import logging
import os
import re
import stat
from pathlib import Path

import lessonsrotate
import state

LOG = logging.getLogger("masflow.gateyield")

GATE_AGENTS = ("guard", "security", "tester", "masflow")
MASFLOW_MODES = ("checks", "verify")
LABEL_MAX = 80
SEVERITY = re.compile(r"(?<![A-Za-z])sev:\s*(blocker|high|med|low|info)\b", re.IGNORECASE)
MISSED_BY = re.compile(r"missed by:[ \t]*([^;·)\n]*)", re.IGNORECASE)
ROTATED_ESCAPES = re.compile(r"^Escapes \(rotated \d{4}-\d{2}-\d{2}\)$")
LESSONS_NAME = "lessons.md"


def ascii_only(text: str) -> str:
    """Keep newlines and printable ASCII; every other character becomes `?` (nothing is truncated)."""
    return "".join(ch if ch == "\n" or " " <= ch <= "~" else "?" for ch in text)


# --------------------------------------------------------------------------- classification

def gate_label(event: object) -> str | None:
    """The gate row an event belongs to (same label as `stats.gate_stats`), or None when it is not a gate event."""
    if not isinstance(event, dict):
        return None
    agent, mode = event.get("agent"), event.get("mode")
    if not isinstance(agent, str) or (mode is not None and not isinstance(mode, str)):
        return None
    if agent not in GATE_AGENTS or (agent == "masflow" and mode not in MASFLOW_MODES):
        return None
    return f"{agent} {mode}" if mode else agent


def classify(event: object) -> str | None:
    """`rejected`, `return` (warnings naming sev med/high), `neither`, `unclassified` (warnings without sev) or None."""
    if gate_label(event) is None:
        return None
    assert isinstance(event, dict)
    status = event.get("status")
    if not isinstance(status, str):
        return None
    if status == "rejected":
        return "rejected"
    if status != "warnings":
        return "neither"
    message = event.get("message")
    if not isinstance(message, str):
        return "unclassified"
    levels = {match.lower() for match in SEVERITY.findall(message)}
    if levels & {"med", "high"}:
        return "return"
    if levels & {"low", "info"}:
        return "neither"
    return "unclassified"


def gate_yield(events: list, by_gate: dict[str, int] | None = None) -> list[dict]:
    """One row per gate: runs, rejected, returns, unclassified, changed (= rejected + returns), changed_pct, escapes."""
    counts: dict[str, dict[str, int]] = {}
    for event in events:
        label = gate_label(event)
        kind = classify(event)
        if label is None or kind is None:
            continue
        row = counts.setdefault(label, {"runs": 0, "rejected": 0, "returns": 0, "unclassified": 0})
        row["runs"] += 1
        if kind == "rejected":
            row["rejected"] += 1
        elif kind == "return":
            row["returns"] += 1
        elif kind == "unclassified":
            row["unclassified"] += 1
    rows = []
    for gate in sorted(counts):
        row = counts[gate]
        changed = row["rejected"] + row["returns"]
        rows.append({"gate": gate, **row, "changed": changed,
                     "changed_pct": int(round(100 * changed / row["runs"])) if row["runs"] else 0,
                     "escapes": int((by_gate or {}).get(gate, 0))})
    return rows


def evidence_table(rows: list[dict]) -> list[dict]:
    return [{"gate": r["gate"], "runs": r["runs"], "changed": r["changed"], "changed_pct": r["changed_pct"]} for r in rows]


# --------------------------------------------------------------------------- escapes

def _read(path: Path) -> str | None:
    """Text of a regular, unlinked, capped, UTF-8 file; None when missing. Same checks as `lessonsrotate._read`."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOCTTY)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise state.UnsafeFileError(f"cannot read {path.name} {path}: {exc}") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise state.UnsafeFileError(f"{path.name} {path} must be a regular file (not a link, pipe or directory)")
        if info.st_nlink > 1:
            raise state.UnsafeFileError(f"{path.name} {path} is hard-linked")
        if info.st_size > lessonsrotate.MAX_BYTES:
            raise state.UnsafeFileError(f"{path.name} {path} is larger than {lessonsrotate.MAX_BYTES} bytes")
        raw = os.read(descriptor, lessonsrotate.MAX_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(raw) > lessonsrotate.MAX_BYTES:
        raise state.UnsafeFileError(f"{path.name} {path} is larger than {lessonsrotate.MAX_BYTES} bytes")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise state.UnsafeFileError(f"{path.name} {path} is not valid UTF-8: {exc}") from exc


def _entries(text: str, rotated: bool) -> list[str]:
    """Top-level `- ` bullets (with their continuation lines) of the Escapes sections of a lessons file."""
    entries: list[list[str]] = []
    inside = fenced = False
    current: list[str] | None = None
    for line in text.split("\n"):
        if line.startswith("```") or line.startswith("~~~"):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            name = line[3:].strip()
            inside = bool(ROTATED_ESCAPES.match(name)) if rotated else name == "Escapes"
            current = None
        elif not inside:
            continue
        elif line.startswith("- "):
            current = [line]
            entries.append(current)
        elif not line.strip():
            current = None
        elif current is not None:
            current.append(line)
    return [" ".join("\n".join(block).split()) for block in entries]


def _label(entry: str) -> str | None:
    match = MISSED_BY.search(entry)
    if match is None:
        return None
    return ascii_only(match.group(1).strip().lower())[:LABEL_MAX].strip()


def read_escapes(state_dir: Path) -> dict:
    """Escapes per gate: `sources` (files read), `by_gate` label -> count, `unattributed` count."""
    sources: list[str] = []
    seen: set[str] = set()
    by_gate: dict[str, int] = {}
    unattributed = 0
    for name, rotated in ((LESSONS_NAME, False), (lessonsrotate.ARCHIVE_NAME, True)):
        text = _read(state_dir / name)
        if text is None:
            continue
        sources.append(name)
        for entry in _entries(text, rotated):
            if entry in seen:
                continue
            seen.add(entry)
            label = _label(entry)
            if not label:
                unattributed += 1
            else:
                by_gate[label] = by_gate.get(label, 0) + 1
    return {"sources": sources, "by_gate": by_gate, "unattributed": unattributed}


def attribute(escapes: dict, row_labels: list[str]) -> tuple[dict[str, int], dict[str, int]]:
    """Split `by_gate` into counts per existing gate row (longest row label the label starts with) and the rest."""
    mapped: dict[str, int] = {}
    others: dict[str, int] = {}
    for label, count in escapes["by_gate"].items():
        matches = [row for row in row_labels if label.startswith(row)]
        if matches:
            best = max(matches, key=len)
            mapped[best] = mapped.get(best, 0) + count
        else:
            others[label] = count
    return mapped, others


# --------------------------------------------------------------------------- rendering

def render_text(rows: list[dict], escapes: dict, table) -> str:
    """Yield table, evidence table and lessons-sources line; `table` is `stats.table`."""
    parts = []
    if rows:
        parts.append("Gate yield (rejected + returned with sev med/high = changed the outcome)\n" + table(
            ["gate", "runs", "rejected", "returns", "unclassified", "changed %", "escapes"],
            [[r["gate"], r["runs"], r["rejected"], r["returns"], r["unclassified"], f"{r['changed_pct']}%", r["escapes"]]
             for r in rows]))
        parts.append("Evidence table\n" + table(
            ["gate", "runs", "changed", "changed %"],
            [[r["gate"], r["runs"], r["changed"], f"{r['changed_pct']}%"] for r in evidence_table(rows)]))
    else:
        parts.append("Gate yield: no gate events.")
    sources = ", ".join(escapes["sources"]) or "none"
    parts.append(f"Escapes read from: {sources}; unattributed: {escapes['unattributed']}; "
                 f"not matching a gate row: {sum(escapes['by_gate'].values())}")
    return "\n\n".join(parts)
