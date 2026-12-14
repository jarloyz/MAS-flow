"""
MAS-Flow generated board view: `<state>/board.md` as the view of `<state>/cards/`.

A workspace is *active* when `cards/view.json` is a regular file. Then every card command regenerates `board.md`
from the cards (`regenerate`), refusing to overwrite text a person added by hand (`dirty_lines`), and `hygiene`
reports a view that differs from the cards (`drift`). Nothing here creates `cards/`, `archive/` or `.lock`.
`view.json` is untrusted: `safe_view` keeps its preamble, section lines and section headings from injecting a card
or a column. This module never imports `boardmigrate`.
"""
from __future__ import annotations

import hashlib
import logging
import os
import stat
from pathlib import Path

import boardrender
import hygiene
import state
from cardstore import CardError, CardStore

LOG = logging.getLogger("masflow.boardview")

BOARD_NAME = "board.md"
CARDS_DIR = "cards"


def _cards_dir(state_dir: Path) -> Path:
    return Path(state_dir) / CARDS_DIR


def is_active(state_dir: Path) -> bool:
    """True when `cards/` is a real directory and `cards/view.json` a regular file; creates nothing."""
    cards = _cards_dir(state_dir)
    try:
        info = os.lstat(cards)
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    try:
        view = os.lstat(cards / boardrender.VIEW_NAME)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(view.st_mode):
        raise CardError(f"{cards / boardrender.VIEW_NAME} must be a regular file (not a symlink)")
    return True


def _check_heading(key: str) -> None:
    if len(key.splitlines()) != 1:
        raise CardError(f"view.json section heading {key!r} must be a single line")
    folded = " ".join(key.split()).casefold()
    for known in hygiene.KNOWN_COLUMNS:
        if key != known and folded == known.casefold():
            raise CardError(f"view.json section heading {key!r} imitates the column {known!r}")


def _safe_lines(entries: list[str], keep_blank: bool) -> list[str]:
    lines: list[str] = []
    for entry in entries:
        if not entry.strip():
            if keep_blank:
                lines.append("")
            continue
        for piece in entry.splitlines():
            repaired = boardrender.safe_line(piece)
            if repaired is not None:
                lines.append(repaired)
            elif keep_blank:
                lines.append("")
    return lines


def safe_view(view: dict) -> dict:
    """Copy of `view` that cannot inject a card or a column into the rendered board.

    Preamble and section entries are split with `str.splitlines()` (the splitter of `parse_board`) and each piece is
    repaired by `boardrender.safe_line`. A section heading that is not one line, or that differs from a known column
    only by case or spacing, raises `CardError`.
    """
    safe = dict(view)
    if "preamble" in view:
        safe["preamble"] = _safe_lines(view["preamble"], keep_blank=True)
    if "sections" in view:
        sections: dict[str, list[str]] = {}
        for key, entries in view["sections"].items():
            _check_heading(key)
            sections[key] = _safe_lines(entries, keep_blank=False)
        safe["sections"] = sections
    return safe


def expected(state_dir: Path) -> str:
    """The board text rendered from every card, archive included."""
    directory = _cards_dir(state_dir)
    cards = [card.to_render() for _, card in CardStore(directory).cards(include_archive=True)]
    view = boardrender.load_view(directory) or {}
    return boardrender.render(cards, safe_view(view))


def dirty_lines(board_text: str, rendered: str) -> list[str]:
    """Lines of `board_text` with a text unit that `rendered` does not carry."""
    known = hygiene.text_units(rendered)
    return [line for line in board_text.splitlines() if not hygiene.text_units(line) <= known]


def _read_board(path: Path) -> str | None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise CardError(f"{path} must be a regular file (not a symlink)")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as handle:
            return handle.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CardError(f"cannot read {path}: {exc}") from exc


UNCHECKED = object()


class ViewChangedError(ValueError):
    """`board.md` changed between the read and the replace."""


def write_view(state_dir: Path, text: str, expected_current: str | None | object = UNCHECKED) -> Path:
    """Atomic replace of `board.md`; on failure the old file is intact and no temporary is left.

    With `expected_current` (None: the file must still be absent) the file is re-read right before the replace and
    `ViewChangedError` is raised when it differs; the default `UNCHECKED` replaces without that check.
    """
    path = Path(state_dir) / BOARD_NAME
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise CardError(f"{path} must be a regular file (not a symlink)")

    def unchanged() -> None:
        if _read_board(path) != expected_current:
            LOG.warning("board view not replaced: %s changed while it was written", BOARD_NAME)
            raise ViewChangedError(f"{BOARD_NAME} changed while the view was written; it was left as edited, "
                                   "repair with `board render --view`")

    state.write_atomic(path, text, check=None if expected_current is UNCHECKED else unchanged)
    LOG.info("board view written to %s", path)
    return path


def regenerate(state_dir: Path, before: str | None, store: CardStore | None = None) -> dict:
    """Rewrite `board.md` from the cards under the card lock; refuse when it holds hand-added text.

    `before` is the view as it was rendered before the command: a `board.md` equal to it is clean. Any other content
    is written over only when every line of it is still carried by the new render. `store` is the card store of
    `<state>/cards` when the caller already holds it; the replace is refused when `board.md` changed since it was read.
    """
    if not is_active(state_dir):
        raise ValueError(f"{state_dir} has no cards/{boardrender.VIEW_NAME}: the board view is not generated")
    if store is None:
        store = CardStore(_cards_dir(state_dir))
    elif Path(store.root) != _cards_dir(state_dir):
        raise ValueError(f"the card store {store.root} is not {_cards_dir(state_dir)}")
    with store.locked():
        path = Path(state_dir) / BOARD_NAME
        current = _read_board(path)
        rendered = expected(state_dir)
        if current is not None and not (before is not None and current == before):
            dirty = dirty_lines(current, rendered)
            if dirty:
                LOG.warning("board view not regenerated: %d hand-added line(s)", len(dirty))
                raise ValueError(f"{BOARD_NAME} has text that is not on a card; add it with `board note` first: "
                                 + " | ".join(line.strip()[:80] for line in dirty[:5]))
        if current == rendered:
            return {"path": str(path), "changed": False}
        write_view(state_dir, rendered, expected_current=current)
    return {"path": str(path), "changed": True}


def drift(state_dir: Path, board_text: str) -> hygiene.Finding | None:
    """A finding when an active workspace's `board.md` differs from the view rendered from its cards."""
    if not is_active(state_dir):
        return None
    rendered = expected(state_dir)
    if board_text == rendered:
        return None
    digest = hashlib.sha256(board_text.encode("utf-8", errors="surrogatepass")).hexdigest()[:12]
    detail = (f"{BOARD_NAME} is the generated view of {CARDS_DIR}/ and differs from it; put the text on a card with "
              f"`board note`, then run `board render --view`")
    return hygiene.Finding(hygiene.TEXT_LOSS_RULE, f"{BOARD_NAME}#view-{digest}", detail)
