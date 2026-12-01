"""Shared fixtures of the control panel tests (slices 2, 3, 4 and 6)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hygiene  # noqa: E402

CONFIG = {"projects": [{"name": "p"}]}

HANDOFF = (
    "---\nmasflow: 1\nstory: HU-1\ntitle: A title\ncapability: CAP-X-01\ntrack: full\nphase: 4\n"
    "status: in_progress\ncurrent_slice: 2\nnext_agent: executor\nnext_task: Do the thing\n"
    "updated_by: guard\nupdated_at: 2026-12-01\n---\n\n## 1. User Story\n"
)

READY_CARDS = "".join(
    f"- [R-{n}] **(P{n % 3})** Ready card {n} · track: full · cap: X\n" for n in range(1, 10)
)

BOARD = (
    "# Board\n\n## In Progress\n- [A-1] Active card · track: full · cap: X\n\n"
    "## Blocked\n"
    "- [B-1] Blocked one · track: full · owner: me · next: unblock it · review: 2026-12-10\n\n"
    "## Ready\n" + READY_CARDS + "\n## Inbox\n- [I-1] Inbox card · track: full\n\n"
    "## Done\n- [D-1] Done card · track: full\n- [D-2] Another done · track: full\n"
)

VERIFY_LOG = (
    "# Verify log\n\nKnown baseline failures:\n- core (19): SomeTest x2\n\n"
    "- 2026-11-30 10:00 red — mudrais@abc 3 failed\n"
    "- 2026-12-01 08:00 green — mudrais@def 0 failed\n"
)


def hostile() -> str:
    """Hostile characters built at runtime: ESC sequences, BEL, bidi override, C1 CSI, tag, variation selector."""
    esc, bel = chr(0x1B), chr(0x07)
    return (
        "a" + esc + "[31m" + "b" + esc + "]0;title" + bel + chr(0x202E) + "c" + chr(0x9B) + chr(0xE0041)
        + chr(0xFE0F) + chr(0x0A) + "<script>" + chr(0x00) + "d"
    )


def make_state(tmp: Path, **overrides: object) -> Path:
    """Write a complete state dir under `tmp`. Overrides: handoff, board, verify_log, plan (str);
    baseline=False skips the baseline. Returns the state dir."""
    state_dir = tmp / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    board = str(overrides.get("board", BOARD))
    (state_dir / "handoff.md").write_text(str(overrides.get("handoff", HANDOFF)), encoding="utf-8")
    (state_dir / "board.md").write_text(board, encoding="utf-8")
    (state_dir / "verify_log.md").write_text(str(overrides.get("verify_log", VERIFY_LOG)), encoding="utf-8")
    if overrides.get("plan") is not None:
        (state_dir / "plan.md").write_text(str(overrides["plan"]), encoding="utf-8")
    if overrides.get("baseline", True):
        hygiene.accept(
            state_dir, {}, [], {rule: True for rule in hygiene.RULES}, [], "test", board_text=board
        )
    return state_dir
