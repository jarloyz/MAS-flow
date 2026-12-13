"""
MAS-Flow `masflow.py board` command line: argparse wiring and dispatch only.

Behaviour lives in `board.py` (card commands), `boardrender.py` (the board.md view) and `boardmigrate.py`
(board.md -> cards). `run` returns a result envelope, or the rendered text for `render` without `--out`.
Refusals and unsafe store states raised by those modules become envelopes, never tracebacks.

Audit events. After a card command (add, note, set, move, close, followup) returned `success`, `_audit` appends ONE
line to `<state_dir>/events.jsonl` under `state.locked`; the card lock is already released, so the locks never nest.
Keys, fixed: `ts, story (null), agent ("masflow"), mode ("board_<command>"), status, cards (card ids written), message`
(the summary, whitespace-collapsed, at most 300 characters). `board_set` adds `field` and `value` (at most 300
characters); `board_close` adds `closed` and `already_closed`. No other key, no key built from user text, no digest
key. A failure of the audit (import, lock, write) turns the result into `warnings`; the card write stays.
Debt: the ASCII writer is `planlane.append_event` (imported lazily); move it to `state.py` later. Do not change
`state.append_event`, which writes non-ASCII.
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

import board
import boardmigrate
import boardrender
import hygiene
import state
from cardstore import CardError, CardStore

LOG = logging.getLogger("masflow.boardcli")

CARDS_DIR = "cards"
_FIELD_OPTIONS = ("cap", "track", "epic", "after", "owner", "next", "review", "closes")


def register(sub) -> None:
    """Add the `board` parser and its subcommands to the subparsers of `main()`."""
    parser = sub.add_parser("board", help="cards of the board: add, note, set, move, close, followup, query, render, migrate",
                            allow_abbrev=False)
    commands = parser.add_subparsers(dest="board_command", required=True)

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        return commands.add_parser(name, help=help_text, allow_abbrev=False)

    add = command("add", "create a card")
    add.add_argument("id", metavar="ID")
    add.add_argument("--title", required=True)
    add.add_argument("--status", default="inbox")
    for option in _FIELD_OPTIONS:
        add.add_argument(f"--{option}")

    note = command("note", "append a dated note to a card")
    note.add_argument("id", metavar="ID")
    note.add_argument("text", metavar="TEXT")

    set_parser = command("set", "set a field: FIELD=VALUE")
    set_parser.add_argument("id", metavar="ID")
    set_parser.add_argument("assignment", metavar="FIELD=VALUE")

    move = command("move", "move a card to another open status")
    move.add_argument("id", metavar="ID")
    move.add_argument("status", metavar="STATUS")

    close = command("close", "finish a card and archive it")
    close.add_argument("id", metavar="ID")
    close.add_argument("--evidence", help="proof of the work; required when the card has closes")

    followup = command("followup", "add a follow-up to the card STORY-FOLLOWUPS (created on first use)")
    followup.add_argument("story", metavar="STORY")
    followup.add_argument("text", metavar="TEXT")
    followup.add_argument("--cap")
    followup.add_argument("--track")

    query = command("query", "list cards as JSON")
    query.add_argument("--status", default="open")
    query.add_argument("--cap")
    query.add_argument("--fields", help="comma-separated field names")
    query.add_argument("--notes", action="store_true")

    render = command("render", "render the cards as a board.md view (stdout, or create-only --out)")
    render.add_argument("--dir", type=Path, help="card directory (default: <state_dir>/cards)")
    render.add_argument("--out", type=Path, help="create this .md file instead of printing")

    migrate = command("migrate", "check board.md -> cards (check-only unless --target is outside the state dir)")
    migrate.add_argument("--target", type=Path, help="write the cards into this directory")


def _store(state_dir: Path) -> CardStore:
    return CardStore(Path(state_dir) / CARDS_DIR)


def _render(state_dir: Path, args: argparse.Namespace) -> dict | str:
    directory = args.dir if args.dir is not None else Path(state_dir) / CARDS_DIR
    store = CardStore(directory)
    cards = [card.to_render() for _, card in store.cards(include_archive=True)]
    text = boardrender.render(cards, boardrender.load_view(directory))
    if args.out is None:
        return text
    written = boardrender.write_out(state_dir, args.out, text)
    return board.envelope("success", f"rendered {len(cards)} card(s) to {written}",
                          {"path": str(written), "cards": len(cards)})


def _dispatch(state_dir: Path, args: argparse.Namespace) -> dict | str:
    name = args.board_command
    if name == "add":
        fields = {option: getattr(args, option) for option in _FIELD_OPTIONS if getattr(args, option) is not None}
        return board.add(_store(state_dir), args.id, args.title, fields, status=args.status)
    if name == "note":
        return board.note(_store(state_dir), args.id, args.text)
    if name == "set":
        return board.set_field(_store(state_dir), args.id, args.assignment)
    if name == "move":
        return board.move(_store(state_dir), args.id, args.status)
    if name == "close":
        return board.close(_store(state_dir), args.id, evidence=args.evidence)
    if name == "followup":
        fields = {option: getattr(args, option) for option in board.FOLLOWUP_FIELDS if getattr(args, option) is not None}
        return board.followup(_store(state_dir), args.story, args.text, fields)
    if name == "query":
        names = [item for item in (args.fields or "").split(",") if item.strip()] if args.fields else None
        return board.query(_store(state_dir), status=args.status, cap=args.cap, fields=names, notes=args.notes)
    if name == "render":
        return _render(state_dir, args)
    return boardmigrate.migrate(state_dir, args.target)


_AUDITED = frozenset({"add", "note", "set", "move", "close", "followup"})
_LIMIT = 300


def _clip(text: object) -> str:
    return " ".join(str(text).split())[:_LIMIT]


def _audit(state_dir: Path, command: str, result: dict) -> dict:
    """Append one event for a successful card write; return the result, or `warnings` if the event failed."""
    if command not in _AUDITED or result.get("status") != "success":
        return result
    data = result.get("data") or {}
    cards = list(data["closed"]) if command == "close" else [data["id"]]
    event = {"ts": state.now(), "story": None, "agent": "masflow", "mode": f"board_{command}",
             "status": "success", "cards": cards, "message": _clip(result.get("summary", ""))}
    if command == "set":
        event.update({"field": _clip(data.get("field", "")), "value": _clip(data.get("value", ""))})
    if command == "close":
        event.update({"closed": list(data["closed"]), "already_closed": list(data["already_closed"])})
    try:
        import planlane
        with state.locked(state_dir):
            planlane.append_event(state_dir, event)
    except Exception as exc:  # the card is already written: report, never undo
        LOG.warning("board %s: audit event not recorded: %s", command, exc)
        return board.envelope("warnings", f"{result.get('summary', '')}; audit event not recorded: {exc}", data)
    LOG.info("board %s: audit event recorded", command)
    return result


def run(state_dir: Path, args: argparse.Namespace) -> dict | str:
    try:
        result = _dispatch(Path(state_dir), args)
        return _audit(Path(state_dir), args.board_command, result) if isinstance(result, dict) else result
    except (ValueError, hygiene.HygieneError) as exc:
        LOG.info("board %s refused: %s", args.board_command, exc)
        return board.envelope("rejected", str(exc))
    except (CardError, OSError) as exc:
        LOG.warning("board %s: unsafe state: %s", args.board_command, exc)
        return board.envelope("needs_human", f"card store is in an unsafe state: {exc}")
