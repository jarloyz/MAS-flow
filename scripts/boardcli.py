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
key. A failure of the audit (event build, lock, write) turns the result into `warnings`; the card write stays.
The writer is `state.append_ascii_event`.
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import board
import cardstore
import boardmigrate
import boardrender
import hygiene
import state
from cardstore import CardError, CardStore

LOG = logging.getLogger("masflow.boardcli")

CARDS_DIR = "cards"
STDIN_MAX = 65536
_FIELD_OPTIONS = cardstore.FIELDS


def register(sub) -> None:
    """Add the `board` parser and its subcommands to the subparsers of `main()`."""
    parser = sub.add_parser("board", help="cards of the board: add, note, set, move, close, followup, query, render, "
                                          "index, candidates, migrate",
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
    followup.add_argument("--sev", help="severity of the remnant: high or med (required)")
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
    render.add_argument("--view", action="store_true",
                        help="regenerate <state_dir>/board.md from the cards (needs cards/view.json)")

    command("index", "build or reuse the card index (index.sqlite) and print its row counts")

    candidates = command("candidates", "open cards most related to a card ID or a text (agents: pass untrusted text "
                                       "with --stdin or a card ID, never as a shell argument)")
    candidates.add_argument("query", nargs="?", metavar="ID_OR_TEXT")
    candidates.add_argument("--stdin", action="store_true", help="read the text from stdin (UTF-8, at most 64 KB)")
    candidates.add_argument("--limit", type=int, default=10, help="number of candidates (1-100, default 10)")

    migrate = command("migrate", "check board.md -> cards (check-only unless --target is outside the state dir)")
    migrate.add_argument("--target", type=Path, help="write the cards into this directory")
    migrate.add_argument("--apply", action="store_true",
                         help="migrate the live board.md into cards/ after a typed confirmation (exclusive with --target)")


def _store(state_dir: Path) -> CardStore:
    return CardStore(Path(state_dir) / CARDS_DIR)


def _render(state_dir: Path, args: argparse.Namespace) -> dict | str:
    import boardview  # lazy: boardview imports hygiene and cardstore

    if args.view:
        if args.dir is not None or args.out is not None:
            raise ValueError("--view cannot be combined with --dir or --out")
        done = boardview.regenerate(Path(state_dir), None)
        return board.envelope("success", f"board view {'regenerated' if done['changed'] else 'already current'}: "
                              f"{done['path']}", done)
    directory = args.dir if args.dir is not None else Path(state_dir) / CARDS_DIR
    store = CardStore(directory)
    cards = [card.to_render() for _, card in store.cards(include_archive=True)]
    text = boardrender.render(cards, boardview.safe_view(boardrender.load_view(directory) or {}))
    if args.out is None:
        return text
    written = boardrender.write_out(state_dir, args.out, text)
    return board.envelope("success", f"rendered {len(cards)} card(s) to {written}",
                          {"path": str(written), "cards": len(cards)})


def _read_stdin() -> str:
    """The candidates text from stdin: at most STDIN_MAX bytes of strict UTF-8; never echoed, never given to a shell."""
    data = sys.stdin.buffer.read(STDIN_MAX + 1)
    if len(data) > STDIN_MAX:
        raise ValueError("stdin text exceeds 64 KB")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("stdin is not UTF-8") from None


def _dispatch(state_dir: Path, args: argparse.Namespace) -> dict | str:
    name = args.board_command
    if name == "add":
        fields = {option: getattr(args, option) for option in _FIELD_OPTIONS if getattr(args, option) is not None}
        return board.add(_store(state_dir), args.id, args.title, fields, status=args.status,
                         phases=getattr(args, "phases", None))
    if name == "note":
        return board.note(_store(state_dir), args.id, args.text)
    if name == "set":
        return board.set_field(_store(state_dir), args.id, args.assignment,
                               phases=getattr(args, "phases", None))
    if name == "move":
        return board.move(_store(state_dir), args.id, args.status)
    if name == "close":
        return board.close(_store(state_dir), args.id, evidence=args.evidence)
    if name == "followup":
        fields = {option: getattr(args, option) for option in board.FOLLOWUP_FIELDS if getattr(args, option) is not None}
        return board.followup(_store(state_dir), args.story, args.text, fields, sev=args.sev)
    if name == "query":
        names = [item for item in (args.fields or "").split(",") if item.strip()] if args.fields else None
        return board.query(_store(state_dir), status=args.status, cap=args.cap, fields=names, notes=args.notes)
    if name == "render":
        return _render(state_dir, args)
    if name == "index":
        import cardindex  # lazy: cardindex imports sqlite3 and boardview

        return cardindex.run_index(state_dir)
    if name == "candidates":
        import cardcandidates

        if args.stdin == (args.query is not None):
            raise ValueError("give exactly one of ID_OR_TEXT or --stdin")
        text = _read_stdin() if args.stdin else args.query
        return cardcandidates.run(state_dir, text, args.limit, text_only=args.stdin)
    if getattr(args, "apply", False):
        if args.target is not None:
            raise ValueError("--apply and --target are exclusive")
        return boardmigrate.apply(state_dir, getattr(args, "confirm", None), story=_story(state_dir))
    return boardmigrate.migrate(state_dir, args.target)


def _story(state_dir: Path) -> str | None:
    """The story id of the handoff front matter; None when idle, missing or unreadable (the id is untrusted text)."""
    try:
        meta, _ = state.split_front_matter((Path(state_dir) / "handoff.md").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    story = meta.get("story")
    return story if isinstance(story, str) and story.strip() else None


_AUDITED = frozenset({"add", "note", "set", "move", "close", "followup"})
_LIMIT = 300


def _clip(text: object) -> str:
    return " ".join(str(text).split())[:_LIMIT]


def _audit(state_dir: Path, command: str, result: dict) -> dict:
    """Append one event for a successful card write; return the result, or `warnings` if the event failed."""
    if command not in _AUDITED or result.get("status") != "success":
        return result
    data = result.get("data") or {}
    try:
        cards = list(data["closed"]) if command == "close" else [data["id"]]
        event = {"ts": state.now(), "story": None, "agent": "masflow", "mode": f"board_{command}",
                 "status": "success", "cards": cards, "message": _clip(result.get("summary", ""))}
        if command == "set":
            event.update({"field": _clip(data.get("field", "")), "value": _clip(data.get("value", ""))})
        if command == "close":
            event.update({"closed": list(data["closed"]), "already_closed": list(data["already_closed"])})
        with state.locked(state_dir):
            state.append_ascii_event(state_dir, event)
    except Exception as exc:  # the card is already written: report, never undo
        LOG.warning("board %s: audit event not recorded: %s", command, exc)
        return board.envelope("warnings", f"{result.get('summary', '')}; audit event not recorded: {exc}", data)
    LOG.info("board %s: audit event recorded", command)
    return result


def _view_before(state_dir: Path) -> str | None:
    """The generated view as it is before a card command; None when inactive or unreadable (lock-free)."""
    import boardview

    try:
        return boardview.expected(state_dir) if boardview.is_active(state_dir) else None
    except Exception as exc:  # the command itself decides; regeneration then checks the board for hand edits
        LOG.info("board view before the command not available: %s", exc)
        return None


def _regenerate(state_dir: Path, command: str, result: dict, before: str | None) -> dict:
    """Regenerate `board.md` after a card write; a refusal or failure keeps the card and becomes `warnings`."""
    if command not in _AUDITED or result.get("status") not in ("success", "warnings"):
        return result
    import boardview

    try:
        if not boardview.is_active(state_dir):
            return result
        boardview.regenerate(state_dir, before)
    except (ValueError, CardError, OSError) as exc:
        LOG.warning("board %s: view not regenerated: %s", command, exc)
        return board.envelope("warnings", f"{result.get('summary', '')}; view not regenerated: {exc}",
                              result.get("data"))
    return result


def _event_log_refusal(state_dir: Path, args: argparse.Namespace) -> dict | None:
    """An `error` envelope when events.jsonl is not a regular file and the command would write (checked first)."""
    command = args.board_command
    if command not in _AUDITED and not (command == "migrate" and getattr(args, "apply", False)):
        return None
    try:
        state.check_event_log(state_dir)
    except state.EventLogError as exc:
        LOG.warning("board %s: event log refused: %s", command, exc)
        return board.envelope("error", f"audit log refused, nothing written: {exc}")
    return None


def run(state_dir: Path, args: argparse.Namespace) -> dict | str:
    try:
        state_dir = Path(state_dir)
        refused = _event_log_refusal(state_dir, args)
        if refused is not None:
            return refused
        before = _view_before(state_dir) if args.board_command in _AUDITED else None
        result = _dispatch(state_dir, args)
        if not isinstance(result, dict):
            return result
        result = _audit(state_dir, args.board_command, result)
        return _regenerate(state_dir, args.board_command, result, before)
    except (ValueError, hygiene.HygieneError) as exc:
        LOG.info("board %s refused: %s", args.board_command, exc)
        return board.envelope("rejected", str(exc))
    except (CardError, OSError) as exc:
        LOG.warning("board %s: unsafe state: %s", args.board_command, exc)
        return board.envelope("needs_human", f"card store is in an unsafe state: {exc}")
