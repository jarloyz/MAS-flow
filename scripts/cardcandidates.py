"""
MAS-Flow card candidates: the open cards most related to a card or to a free text, ranked by a weighted score.

Four parts per candidate: same capability, overlapping files, an `after`/`blocks`/`closes` edge with the target, and a
normalised BM25 text match. Ids, titles and every part except BM25 come from the loaded card files, never from the
index; the index is opened once, through `cardindex.connect_ro` (schema and digest verified), and only to run MATCH.
The output and the summary never contain the query text.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path

import board
import cardgraph
import cardindex
from cardstore import Card, CardError

LOG = logging.getLogger("masflow.cardcandidates")

ID_SHAPE = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Za-z0-9_.+]+)+")
WEIGHTS = {"capability": 1.0, "files": 3.0, "graph": 3.0, "bm25": 1.0}
MAX_TOKENS = 32
LIMIT_MAX = 100
ECHO_MAX = 64
_WORD = re.compile(r"[^\W_]+")
_MIN_TOKEN = 2
_MAX_TOKEN = 64


def fts_query(text: str) -> str | None:
    """A safe FTS5 MATCH expression (quoted tokens joined by OR) from free text, or None when it has no words."""
    seen: list[str] = []
    for token in _WORD.findall(text.casefold()):
        if _MIN_TOKEN <= len(token) <= _MAX_TOKEN and token not in seen:
            seen.append(token)
        if len(seen) == MAX_TOKENS:
            break
    if not seen:
        return None
    return " OR ".join(f'"{token}"' for token in seen)


def bm25_scores(conn: sqlite3.Connection, match: str, ids: set[str]) -> dict[str, float]:
    """BM25 of `match` per id in `ids`, scaled so the best match is 1.0; all 0 when SQLite gives no negative rank."""
    rows = conn.execute("SELECT id, bm25(fts) FROM fts WHERE fts MATCH ?", (match,)).fetchall()
    raw: dict[str, float] = {}
    for card_id, value in rows:
        if card_id in ids and (card_id not in raw or value < raw[card_id]):
            raw[card_id] = float(value)
    best = min(raw.values(), default=0.0)
    if best >= 0:
        return {card_id: 0.0 for card_id in raw}
    return {card_id: value / best for card_id, value in raw.items()}


def _node(card: Card) -> dict:
    return {"id": card.id, "fields": {**card.extra, **card.fields}}


def _line(text: object) -> str:
    return " ".join(str(text).split())[:240]


def _echo(text: str) -> str:
    return " ".join(text.split())[:ECHO_MAX]


def _text_of(card: Card) -> str:
    return f"{card.title}\n{card.body}"


def _cap(card: Card) -> str:
    value = {**card.extra, **card.fields}.get("cap")
    return value.strip() if isinstance(value, str) else ""


def _rank(target: Card | None, opened: list[Card], bm25: dict[str, float], limit: int) -> list[dict]:
    linked: set[str] = set()
    related: set[str] = set()
    if target is not None:
        target_node = _node(target)
        nodes = [target_node] + [_node(card) for card in opened]
        internal, _ = cardgraph.edges(nodes)
        for edge in internal:
            if edge["from"] == target.id:
                linked.add(edge["to"])
            elif edge["to"] == target.id:
                linked.add(edge["from"])
        for card in opened:
            if cardgraph.overlaps([target_node, _node(card)]):
                related.add(card.id)
    target_cap = _cap(target) if target is not None else ""
    ranked: list[dict] = []
    for card in opened:
        parts = {
            "capability": WEIGHTS["capability"] if target_cap and _cap(card) == target_cap else 0.0,
            "files": WEIGHTS["files"] if card.id in related else 0.0,
            "graph": WEIGHTS["graph"] if card.id in linked else 0.0,
            "bm25": WEIGHTS["bm25"] * bm25.get(card.id, 0.0),
        }
        parts = {name: round(value, 6) for name, value in parts.items()}
        score = round(sum(parts.values()), 6)
        if score > 0:
            ranked.append({"id": card.id, "title": card.title, "score": score, "parts": parts})
    ranked.sort(key=lambda item: (-item["score"], item["id"]))
    return ranked[:limit]


def run(state_dir: Path, query: str, limit: int = 10, text_only: bool = False) -> dict:
    """Envelope with the open cards most related to the card id `query` (or to the text), best first."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= LIMIT_MAX:
        return board.envelope("rejected", f"limit must be between 1 and {LIMIT_MAX}", {})
    if not isinstance(query, str) or not query.strip():
        return board.envelope("rejected", "query must not be empty", {})
    try:
        state = cardindex.ensure(state_dir)
        by_id = {card.id: card for card in state.cards}
        arg = query.strip()
        if text_only:
            mode = "text"
        elif arg in by_id:
            mode = "card"
        elif ID_SHAPE.fullmatch(arg):
            return board.envelope("rejected", f"unknown card id: {_echo(arg)}", {})
        else:
            mode = "text"
        target = by_id[arg] if mode == "card" else None
        text = _text_of(target) if target is not None else query
        match = fts_query(text)
        if mode == "text" and match is None:
            return board.envelope("rejected", "text has no searchable words", {})
        opened = sorted(
            (card for card in state.cards
             if card.status != "done" and card.id not in state.archived and (target is None or card.id != target.id)),
            key=lambda card: card.id,
        )
        bm25: dict[str, float] = {}
        if match is not None:
            conn = cardindex.connect_ro(state.path, state.digest)
            try:
                bm25 = bm25_scores(conn, match, {card.id for card in opened})
            finally:
                conn.close()
        LOG.info("candidates: mode=%s rebuilt=%s open=%d", mode, state.rebuilt, len(opened))
        candidates = _rank(target, opened, bm25, limit)
    except cardindex.IndexRefusal as exc:
        LOG.warning("candidates refused: %s", exc)
        return board.envelope(exc.status, _line(exc), {})
    except (CardError, OSError) as exc:
        LOG.warning("candidates: card store unreadable: %s", exc)
        return board.envelope("needs_human", _line(f"candidates cannot read the card store: {exc}"), {})
    except sqlite3.Error as exc:
        LOG.error("candidates failed: %s", exc)
        return board.envelope("error", _line(f"candidates failed: {exc}"), {})
    subject = f"card {target.id}" if target is not None else "text"
    return board.envelope("success", f"{len(candidates)} candidate(s) for {subject}",
                          {"mode": mode, "id": target.id if target is not None else None,
                           "candidates": candidates})
