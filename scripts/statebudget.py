"""Size budgets for the long-lived state files: measure them, name the sections to split, validate the config block."""
from __future__ import annotations

import os
import stat
import unicodedata
from pathlib import Path

STATE_FILES: tuple[str, ...] = (
    "core_architecture.md",
    "product_map.md",
    "functional_map.md",
    "repository_map.md",
    "lessons.md",
    "history.md",
)
DEFAULT_STATE_BUDGETS: dict[str, int] = dict(zip(STATE_FILES, (12288, 32768, 24576, 16384, 16384, 32768)))
READ_CAP = 4 * 1024 * 1024
HEADING_LIMIT = 80
_SECTION_COUNT = 3
_BLOCK = "config.state_budgets"
_ESCAPED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"})


def _printable(value: str) -> str:
    """Untrusted text with control, format and line-separator characters escaped; accents and dashes stay readable."""
    out: list[str] = []
    for char in value:
        code = ord(char)
        if char == "\\":
            out.append("\\\\")
        elif unicodedata.category(char) in _ESCAPED_CATEGORIES:
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}")
        else:
            out.append(char)
    return "".join(out)


def config_problems(config: dict) -> list[str]:
    """Problems in `config["state_budgets"]`; an absent block has none."""
    if "state_budgets" not in config:
        return []
    block = config["state_budgets"]
    if not isinstance(block, dict):
        return [f"{_BLOCK} must be an object"]
    problems: list[str] = []
    unknown = sorted(str(key) for key in block if key not in STATE_FILES and key != "strict")
    for key in unknown:
        problems.append(f"{_BLOCK}.{_printable(key)} is not a known key")
    for name in STATE_FILES:
        if name in block:
            value = block[name]
            if type(value) is not int or value <= 0:
                problems.append(f"{_BLOCK}.{name} must be a positive integer")
    if "strict" in block and type(block["strict"]) is not bool:
        problems.append(f"{_BLOCK}.strict must be true or false")
    return problems


def largest_sections(text: str, limit: int = _SECTION_COUNT) -> list[tuple[str, int]]:
    """The `## ` sections of `text` (outside fenced code) as (heading, UTF-8 bytes), largest first."""
    lines = text.split("\n")
    sections: list[list] = []
    fenced = False
    for index, line in enumerate(lines):
        piece = line + ("\n" if index < len(lines) - 1 else "")
        if line.startswith("```") or line.startswith("~~~"):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            sections.append([line, 0])
        if sections:
            sections[-1][1] += len(piece.encode("utf-8"))
    ranked = sorted(sections, key=lambda item: -item[1])
    return [(heading, size) for heading, size in ranked[:limit]]


def _read_regular(path: Path, want_text: bool) -> tuple[int, str]:
    """(size from fstat, capped decoded text or "") of a regular file; OSError or ValueError when refused."""
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("not a regular file")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or (opened.st_ino, opened.st_dev) != (before.st_ino, before.st_dev):
            raise ValueError("changed while it was opened")
        raw = handle.read(READ_CAP) if want_text else b""
    return opened.st_size, raw.decode("utf-8", errors="replace")


def measure(state_dir: Path, config: dict) -> list[dict]:
    """One record per state file. Raises ValueError on an invalid config block."""
    problems = config_problems(config)
    if problems:
        raise ValueError("; ".join(problems))
    block = config.get("state_budgets", {})
    records: list[dict] = []
    for name in STATE_FILES:
        configured = name in block
        budget = block[name] if configured else DEFAULT_STATE_BUDGETS[name]
        record: dict = {
            "file": name,
            "budget": budget,
            "source": "config" if configured else "default",
            "state": "ok",
            "bytes": None,
            "reason": None,
        }
        path = Path(state_dir) / name
        try:
            size, _ = _read_regular(path, False)
            record["bytes"] = size
            if size > budget:
                record["state"] = "over"
                _, text = _read_regular(path, True)
                record["sections"] = largest_sections(text)
        except FileNotFoundError:
            record["state"] = "absent"
        except (OSError, ValueError) as exc:
            record["state"] = "unreadable"
            record["reason"] = _printable(str(exc))
        records.append(record)
    return records


def check(state_dir: Path, config: dict) -> dict:
    """Report lines plus warnings, or problems when `strict` is on."""
    problems = config_problems(config)
    if problems:
        return {"lines": [], "warnings": [], "problems": problems}
    strict = bool(config.get("state_budgets", {}).get("strict", False))
    lines: list[str] = []
    notes: list[str] = []
    for record in measure(state_dir, config):
        name, budget = record["file"], record["budget"]
        tail = f"budget {budget} B ({record['source']})"
        if record["state"] == "absent":
            lines.append(f"{name}: absent, {tail}")
            continue
        if record["state"] == "unreadable":
            lines.append(f"{name}: unreadable: {record['reason']}, {tail}")
            notes.append(f"state budget: {name} is unreadable (state_budgets.{name} = {budget})")
            continue
        lines.append(f"{name}: {record['bytes']} B, {tail}")
        if record["state"] == "over":
            parts = [f"{_printable(heading)[:HEADING_LIMIT]} ({size} B)" for heading, size in record["sections"]]
            if parts:
                lines.append("  split or rotate: " + "; ".join(parts))
            notes.append(f"state budget: {name} is {record['bytes']} B (state_budgets.{name} = {budget})")
    return {"lines": lines, "warnings": [] if strict else notes, "problems": notes if strict else []}
