#!/usr/bin/env python3
"""
Claude Code SessionStart hook for MAS-Flow: prints the compact control panel so every session starts
knowing where the story, the board and the plan are. Silent when MAS-Flow is not configured.

Fail-open: any failure of the panel (import, build, render, time limit, oversized text) falls back to the
one-line pipeline state, and the hook ALWAYS exits 0 with an empty stderr. Set MASFLOW_HOOK_PANEL=0 to
force the one-line state.
"""
import codecs
import json
import os
import re
import signal
import sys
import threading
import unicodedata
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"
PANEL_TIME_LIMIT_S = 2.0
VALUE_MAX = 200
LEGACY_MAX = 600
HANDOFF_MAX_BYTES = 65536
KILL_SWITCH = "MASFLOW_HOOK_PANEL"

_OFF_VALUES = frozenset(("0", "off", "false", "no"))
_SPACES = re.compile(r"\s+")
_DROPPED = frozenset(("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"))
_VARIATION = frozenset(list(range(0xFE00, 0xFE10)) + list(range(0xE0100, 0xE01F0)))
_ANGLES = str.maketrans({"<": "‹", ">": "›"})
_MARK = "…"


class _PanelTimeout(BaseException):
    """Raised by the SIGALRM handler; a BaseException so section error handling cannot swallow it."""


def front_matter(text: str) -> dict:
    """Local on purpose: the one-line fallback must work even when scripts/ cannot be imported."""
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    meta = {}
    for line in text[4:end].splitlines() if end != -1 else []:
        if ":" in line and not line.lstrip().startswith("#"):
            key, value = line.split(":", 1)
            meta[key.strip()] = value.split(" #", 1)[0].strip()
    return meta


def safe(value: object, limit: int = VALUE_MAX) -> str:
    """Make a handoff value safe to print: no control or invisible characters, no angle brackets, bounded."""
    text = _SPACES.sub(" ", str(value))
    text = "".join(
        char for char in text
        if unicodedata.category(char) not in _DROPPED and ord(char) not in _VARIATION
    )
    text = text.translate(_ANGLES).strip()
    if len(text) > limit:
        text = text[: max(limit - len(_MARK), 0)] + _MARK
    return text[:limit]


def read_head(path: Path, limit: int | None = None) -> str:
    """Strict UTF-8 text of at most the first `limit` bytes (the front matter sits at the top of the file).

    One bounded read: a multi-byte character cut by the cap is dropped, any other invalid byte raises.
    """
    cap = HANDOFF_MAX_BYTES if limit is None else limit
    with path.open("rb") as handle:
        raw = handle.read(cap)
    decoder = codecs.getincrementaldecoder("utf-8")()
    return decoder.decode(raw, final=len(raw) < cap)


def legacy_line(handoff: Path) -> str | None:
    meta = front_matter(read_head(handoff))
    if not meta:
        line = (
            f"MAS-Flow: {safe(handoff)} uses a legacy format (no front matter). "
            "Run `python3 MAS-Flow/scripts/masflow.py check`."
        )
    elif meta.get("status") in ("idle", "null", None, ""):
        line = "MAS-Flow: no story in progress. Start one with /masflow <goal|card>; see /masflow board."
    else:
        next_task = safe(str(meta.get("next_task")).rstrip("."))
        line = (
            "MAS-Flow state — "
            f"story {safe(meta.get('story'))} ({safe(meta.get('title'))}), capability {safe(meta.get('capability'))}, "
            f"track {safe(meta.get('track'))}, phase {safe(meta.get('phase'))}, status {safe(meta.get('status'))}, "
            f"slice {safe(meta.get('current_slice'))}. "
            f"Next: {safe(meta.get('next_agent'))} — {next_task}. Continue with /masflow next."
        )
    if len(line) > LEGACY_MAX:
        line = line[: LEGACY_MAX - len(_MARK)] + _MARK
    return line


def load_panel():
    """Import scripts/panel.py from the hook's own checkout, never from the project directory."""
    sys.path.insert(0, str(SCRIPTS_DIR))
    import panel

    return panel


def _on_alarm(signum, frame):
    raise _PanelTimeout()


def compact_panel(state_dir: Path, config: dict) -> str:
    timed = hasattr(signal, "SIGALRM") and threading.current_thread() is threading.main_thread()
    previous = None
    if timed:
        previous = signal.signal(signal.SIGALRM, _on_alarm)
        signal.setitimer(signal.ITIMER_REAL, PANEL_TIME_LIMIT_S)
    try:
        panel = load_panel()
        text = panel.render_compact(panel.build(state_dir, config))
    finally:
        if timed:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, signal.SIG_DFL if previous is None else previous)
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty compact panel")
    if len(text.splitlines()) > panel.COMPACT_MAX_LINES or len(text.encode("utf-8")) > panel.COMPACT_MAX_BYTES:
        raise ValueError("compact panel over budget")
    return text


def _write(text: str) -> None:
    sys.stdout.buffer.write((text + "\n").encode("utf-8", errors="replace"))
    sys.stdout.buffer.flush()


def _run() -> None:
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    config_file = next((d / "masflow.config.json" for d in (root, *root.parents) if (d / "masflow.config.json").exists()), None)
    if config_file is None:
        return
    try:
        config = json.loads(config_file.read_text(encoding="utf-8"))
        state_dir = config_file.parent / config.get("state_dir", ".masflow")
    except (ValueError, OSError, AttributeError, TypeError):
        return
    handoff = state_dir / "handoff.md"
    if not handoff.exists():
        return
    if os.environ.get(KILL_SWITCH, "").strip().lower() not in _OFF_VALUES:
        try:
            text = compact_panel(state_dir, config)
        except BaseException:
            pass
        else:
            _write(text)
            return
    line = legacy_line(handoff)
    if line is not None:
        _write(line)


def main() -> None:
    try:
        _run()
    except BaseException:
        pass


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    sys.exit(0)
