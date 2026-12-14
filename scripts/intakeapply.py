"""
MAS-Flow intake apply, read side: reads a classifier proposal, validates it against the open cards and prints a plan.

Nothing here locks, creates or appends anything. The proposal file is untrusted: it is read once (regular file,
no symlink, size cap, strict UTF-8, no duplicate keys, no NaN) and every value passes the same schema the board
commands use before it reaches a plan. Card text only leaves as JSON values. `plan` is pure over the bytes it is
given and the store it loads, so a later writer can re-plan the same bytes against a fresh snapshot.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
from pathlib import Path

import boardview
import cardfields
import cardgraph
import cardstore
from cardstore import CardError, CardStore

LOG = logging.getLogger("masflow.intakeapply")

MAX_BYTES = 262144
DIGEST_LENGTH = 16
REASON_LIMIT = 300
EVIDENCE_LIMIT = 200
VERSION = 1

_TOP_KEYS = ("version", "cards", "merges", "closes", "debt", "human_sessions", "pinned", "unknown", "order")
_CARD_KEYS = ("id", "group", "size", "prio", "phase", "cap", "blocks", "wait", "reason")
_MERGE_KEYS = ("card", "into", "reason")
_CLOSE_KEYS = ("card", "evidence")
_DEBT_KEYS = ("card", "cap", "reason")
_SESSION_KEYS = ("cards", "reason")
_CAP = re.compile(r"CAP-[A-Z0-9]+-[0-9]{2,3}")
_NOTE_DAY = re.compile(r"  - (\d{4}-\d{2}-\d{2})")
_SEPARATOR = " · "
_NO_PRIO = 10 ** 7
_NO_AGE = "9999-12-31"
_EDITABLE = ("inbox", "ready")


class ProposalError(ValueError):
    """The proposal file is not safe or not readable JSON; nothing was planned."""


def _envelope(status: str, summary: str, data: dict, log: str) -> dict:
    return {"agent": "masflow", "status": status, "summary": summary, "data": data, "handoff_log": log[:240]}


# --------------------------------------------------------------------------- reading

def read_proposal(path: Path) -> tuple[bytes, str]:
    """The bytes of a regular proposal file (at most MAX_BYTES) and the digest of those bytes."""
    path = Path(path)
    try:
        before = os.lstat(path)
    except OSError as exc:
        raise ProposalError(f"cannot read proposal {path}: {exc}") from exc
    if not stat.S_ISREG(before.st_mode):
        raise ProposalError(f"proposal {path} must be a regular file (not a symlink, pipe or directory)")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise ProposalError(f"cannot open proposal {path}: {exc}") from exc
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or (opened.st_ino, opened.st_dev) != (before.st_ino, before.st_dev):
            raise ProposalError(f"proposal {path} changed while it was opened")
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ProposalError(f"proposal {path} is larger than {MAX_BYTES} bytes")
    return raw, _digest(raw)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:DIGEST_LENGTH]


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _no_constant(name: str) -> object:
    raise ValueError(f"JSON constant {name} is not allowed")


def parse_proposal(raw: bytes) -> dict:
    """Strict JSON of the proposal bytes, or `ProposalError`."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ProposalError(f"proposal is not valid UTF-8: {exc}") from exc
    try:
        parsed = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except RecursionError as exc:
        raise ProposalError("proposal is nested too deeply") from exc
    except ValueError as exc:
        raise ProposalError(f"proposal is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ProposalError("proposal must be a JSON object")
    return parsed


# --------------------------------------------------------------------------- validation

class _Problems:
    def __init__(self) -> None:
        self._seen: set[tuple[str, str, str]] = set()

    def add(self, card: str, key: str, cause: str) -> None:
        self._seen.add((card, key, cause))

    def __bool__(self) -> bool:
        return bool(self._seen)

    def listing(self) -> list[dict]:
        return [{"card": card, "key": key, "cause": cause} for card, key, cause in sorted(self._seen)]


def _unclean(value: str) -> str | None:
    cause = cardstore.bad_text(value)
    if cause:
        return f"value has a {cause}"
    if _SEPARATOR in value:
        return f"value must not hold {_SEPARATOR!r}"
    return None


def _string(value: object, card: str, key: str, problems: _Problems) -> str | None:
    if not isinstance(value, str):
        problems.add(card, key, "must be a string")
        return None
    cause = _unclean(value)
    if cause:
        problems.add(card, key, cause)
        return None
    return value


def _reason(entry: dict, card: str, key: str, problems: _Problems, required: bool) -> None:
    if "reason" not in entry:
        if required:
            problems.add(card, f"{key}.reason", "is missing")
        return
    value = entry["reason"]
    if not isinstance(value, str) or not value.strip():
        problems.add(card, f"{key}.reason", "must be a non-empty string")
    elif len(value) > REASON_LIMIT:
        problems.add(card, f"{key}.reason", f"is longer than {REASON_LIMIT} characters")
    elif cardstore.bad_text(value):
        problems.add(card, f"{key}.reason", f"has a {cardstore.bad_text(value)}")


def _entries(proposal: dict, key: str, allowed: tuple[str, ...], required: tuple[str, ...], label: str,
             problems: _Problems) -> list[dict]:
    value = proposal.get(key, [])
    if not isinstance(value, list):
        problems.add("", key, "must be a list")
        return []
    result: list[dict] = []
    for position, item in enumerate(value):
        if not isinstance(item, dict):
            problems.add("", f"{key}[{position}]", "must be an object")
            continue
        owner = item.get(label) if isinstance(item.get(label), str) else ""
        for name in sorted(item):
            if name not in allowed:
                problems.add(owner, f"{key}.{name}", "unknown key")
        for name in required:
            if name not in item:
                problems.add(owner, f"{key}.{name}", "is missing")
        result.append(item)
    return result


def _open_id(value: object, key: str, opens: dict, problems: _Problems, context: str = "") -> str | None:
    if not isinstance(value, str):
        problems.add(context, key, "must be a card id string")
        return None
    if value not in opens:
        problems.add(value, key, "is not an open card")
        return None
    return value


def _id_list(proposal: dict, key: str, opens: dict, problems: _Problems) -> list[str]:
    value = proposal.get(key, [])
    if not isinstance(value, list):
        problems.add("", key, "must be a list")
        return []
    result: list[str] = []
    for item in value:
        card = _open_id(item, key, opens, problems)
        if card is None:
            continue
        if card in result:
            problems.add(card, key, "is repeated")
        else:
            result.append(card)
    return result


def _cap(value: object, card: str, key: str, stored: dict, problems: _Problems) -> str | None:
    if not isinstance(value, str) or not _CAP.fullmatch(value):
        problems.add(card, key, "must match CAP-<AREA>-<NN>")
        return None
    current = stored.get("cap")
    if current and current != value:
        problems.add(card, key, f"conflicts with the card's cap {current!r}")
        return None
    return value


def _card_fields(entry: dict, card: str, stored: dict, opens: dict, phases: object, problems: _Problems) -> dict:
    result: dict[str, str] = {}

    def checked(key: str, text: str) -> None:
        try:
            result[key] = cardfields.check(key, text, owner=card, phases=phases)
        except cardfields.FieldError as exc:
            problems.add(card, f"cards.{key}", str(exc))

    for key in ("group", "size", "phase", "wait"):
        if key in entry:
            text = _string(entry[key], card, f"cards.{key}", problems)
            if text is not None:
                checked(key, text)
    if "prio" in entry:
        value = entry["prio"]
        if type(value) is not int or value <= 0:
            problems.add(card, "cards.prio", "must be a positive integer")
        else:
            checked("prio", str(value))
    if "blocks" in entry:
        value = entry["blocks"]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            problems.add(card, "cards.blocks", "must be a list of card ids")
        elif value:
            clean = True
            for token in value:
                cause = _unclean(token)
                if cause:
                    problems.add(card, "cards.blocks", cause)
                    clean = False
                elif token not in opens:
                    problems.add(card, "cards.blocks", f"{token!r} is not an open card")
                    clean = False
            if clean:
                checked("blocks", ", ".join(value))
    if "cap" in entry:
        cap = _cap(entry["cap"], card, "cards.cap", stored, problems)
        if cap is not None and cap != stored.get("cap"):
            result["cap"] = cap
    _reason(entry, card, "cards", problems, required=False)
    return result


def _fields_of(card: cardstore.Card) -> dict:
    return {**card.extra, **card.fields}


def _age(body: str) -> str:
    for line in body.split("\n"):
        match = _NOTE_DAY.match(line)
        if match:
            return match.group(1)
    return _NO_AGE


def _prio_of(fields: dict) -> int:
    try:
        return int(fields.get("prio", ""))
    except (TypeError, ValueError):
        return _NO_PRIO


def _held(ids: list[str], internal: list[dict], effective: dict[str, dict], unknown: set[str]) -> dict[str, str]:
    """Card -> why it is held: its own `wait`, `unknown`, or the smallest held card it depends on."""
    held: dict[str, str] = {}
    for node in ids:
        if effective[node].get("wait"):
            held[node] = "wait"
        elif node in unknown:
            held[node] = "unknown"
    graph: dict[str, set[str]] = {node: set() for node in ids}
    for edge in internal:
        if edge["from"] in graph and edge["to"] in graph:
            graph[edge["from"]].add(edge["to"])
    pending = sorted(held)
    reached = set(held)
    while pending:
        current = pending.pop()
        for target in graph[current]:
            if target not in reached:
                reached.add(target)
                pending.append(target)
    for node in sorted(reached - set(held)):
        held[node] = min(source for source in reached if node in graph[source])
    return held


def plan(raw: bytes, state_dir: Path, phases: object) -> dict:
    """Validate the proposal bytes against the open cards; `data` of the dry run, or `{digest, problems}`."""
    proposal = parse_proposal(raw)
    state_dir = Path(state_dir)
    if not boardview.is_active(state_dir):
        raise CardError("the card store is not migrated")
    loaded = CardStore(state_dir / boardview.CARDS_DIR).cards(include_archive=False)
    opens = {card.id: card for _, card in loaded if card.status in cardstore.OPEN_STATUSES}
    problems = _Problems()

    for key in sorted(proposal):
        if key not in _TOP_KEYS:
            problems.add("", key, "unknown key")
    if type(proposal.get("version")) is not int or proposal.get("version") != VERSION:
        problems.add("", "version", f"must be the integer {VERSION}")

    claims: dict[str, list[str]] = {}
    fields_of: dict[str, dict[str, str]] = {}
    for entry in _entries(proposal, "cards", _CARD_KEYS, ("id",), "id", problems):
        card = _open_id(entry.get("id"), "cards.id", opens, problems)
        if card is None:
            continue
        claims.setdefault(card, []).append("cards")
        fields_of.setdefault(card, {}).update(
            _card_fields(entry, card, _fields_of(opens[card]), opens, phases, problems))

    merges: list[tuple[str, str]] = []
    for entry in _entries(proposal, "merges", _MERGE_KEYS, ("card", "into"), "card", problems):
        card = _open_id(entry.get("card"), "merges.card", opens, problems)
        target = _open_id(entry.get("into"), "merges.into", opens, problems, card or "")
        _reason(entry, card or "", "merges", problems, required=False)
        if card is None:
            continue
        claims.setdefault(card, []).append("merges.card")
        if target is None:
            continue
        if card == target:
            problems.add(card, "merges.into", "a card cannot be merged into itself")
        merges.append((card, target))
        for side, key in ((card, "merges.card"), (target, "merges.into")):
            if opens[side].status not in _EDITABLE:
                problems.add(side, key, f"is {opens[side].status}: only inbox or ready cards can be merged")

    closes: list[tuple[str, str]] = []
    for entry in _entries(proposal, "closes", _CLOSE_KEYS, ("card", "evidence"), "card", problems):
        card = _open_id(entry.get("card"), "closes.card", opens, problems)
        if card is None:
            continue
        claims.setdefault(card, []).append("closes")
        record = opens[card]
        if record.status not in _EDITABLE:
            problems.add(card, "closes.card", f"is {record.status}: only inbox or ready cards can be closed")
        if _fields_of(record).get("closes"):
            problems.add(card, "closes.card", "already has a `closes` field and cannot be closed here")
        evidence = entry.get("evidence")
        if not isinstance(evidence, str) or not evidence.strip():
            if "evidence" in entry:
                problems.add(card, "closes.evidence", "must be a non-empty string")
            continue
        if len(evidence) > EVIDENCE_LIMIT:
            problems.add(card, "closes.evidence", f"is longer than {EVIDENCE_LIMIT} characters")
        elif cardstore.bad_text(evidence):
            problems.add(card, "closes.evidence", f"has a {cardstore.bad_text(evidence)}")
        elif evidence not in record.title and evidence not in record.body:
            problems.add(card, "closes.evidence", "is not quoted from the card's title or body")
        elif cardfields.done_marker(evidence) is None:
            problems.add(card, "closes.evidence", "does not say the work is done")
        else:
            closes.append((card, evidence))

    debt: list[tuple[str, str, str]] = []
    for entry in _entries(proposal, "debt", _DEBT_KEYS, ("card", "cap", "reason"), "card", problems):
        card = _open_id(entry.get("card"), "debt.card", opens, problems)
        if card is None:
            continue
        claims.setdefault(card, []).append("debt")
        if opens[card].status not in _EDITABLE:
            problems.add(card, "debt.card", f"is {opens[card].status}: only inbox or ready cards can go to debt")
        cap = _cap(entry.get("cap"), card, "debt.cap", _fields_of(opens[card]), problems) if "cap" in entry else None
        _reason(entry, card, "debt", problems, required=False)
        reason = entry.get("reason")
        if cap is not None and isinstance(reason, str):
            debt.append((card, cap, reason))

    sessions: list[tuple[tuple[str, ...], str]] = []
    for entry in _entries(proposal, "human_sessions", _SESSION_KEYS, ("cards", "reason"), "", problems):
        listed = entry.get("cards")
        if not isinstance(listed, list) or not listed:
            problems.add("", "human_sessions.cards", "must be a non-empty list of card ids")
            continue
        _reason(entry, "", "human_sessions", problems, required=False)
        ids = [card for card in (_open_id(item, "human_sessions.cards", opens, problems) for item in listed)
               if card is not None]
        if len(set(ids)) != len(ids):
            problems.add("", "human_sessions.cards", "repeats a card id")
        reason = entry.get("reason")
        if len(ids) == len(listed) and isinstance(reason, str):
            sessions.append((tuple(sorted(set(ids))), reason))

    pinned = set(_id_list(proposal, "pinned", opens, problems))
    unknown = set(_id_list(proposal, "unknown", opens, problems))
    given_order = _id_list(proposal, "order", opens, problems)

    for card, sections in sorted(claims.items()):
        if len(sections) > 1:
            problems.add(card, sorted(sections)[0], "appears more than once: " + ", ".join(sorted(sections)))
    leaving = {card for card, sections in claims.items() if "merges.card" in sections or "closes" in sections}
    for card, target in merges:
        if target in leaving:
            problems.add(target, "merges.into", "is itself merged or closed")

    remaining = sorted(card for card in opens if card not in leaving)
    effective = {card: {**_fields_of(opens[card]), **fields_of.get(card, {})} for card in remaining}
    nodes = [{"id": card, "fields": {"after": effective[card].get("after", ""),
                                     "blocks": effective[card].get("blocks", "")}} for card in remaining]
    internal, _ = cardgraph.edges(nodes)
    internal = [edge for edge in internal if edge["kind"] in ("after", "blocks")]
    for members in cardgraph.cycles(remaining, internal):
        problems.add(members[0], "blocks", "dependency cycle: " + " -> ".join(members))
    position = {card: index for index, card in enumerate(given_order)}
    for edge in internal:
        if edge["from"] in position and edge["to"] in position and position[edge["to"]] < position[edge["from"]]:
            problems.add(edge["to"], "order", f"is placed before {edge['from']}, which it depends on")

    digest = _digest(raw)
    if problems:
        return {"digest": digest, "problems": problems.listing()}

    held = _held(remaining, internal, effective, unknown)
    phase_list = phases if isinstance(phases, list) else []

    def rank(card: str) -> tuple:
        phase = effective[card].get("phase")
        index = phase_list.index(phase) if phase in phase_list else len(phase_list)
        return (index, 0 if card in pinned else 1, _prio_of(effective[card]) if effective[card].get("prio")
                else _NO_PRIO, _age(opens[card].body))

    try:
        ordered = cardgraph.order([card for card in remaining if card not in held], internal,
                                  {card: rank(card) for card in remaining})
    except ValueError as exc:
        return {"digest": digest, "problems": [{"card": "", "key": "order", "cause": str(exc)}]}

    groups: dict[str, list[str]] = {}
    for card in remaining:
        if effective[card].get("group"):
            groups.setdefault(effective[card]["group"], []).append(card)
    changes_fields = sorted(
        ({"card": card, "field": key, "old": _fields_of(opens[card]).get(key), "new": value}
         for card, values in fields_of.items() for key, value in values.items()
         if _fields_of(opens[card]).get(key) != value),
        key=lambda change: (change["card"], change["field"]))
    return {
        "digest": digest,
        "order": ordered,
        "groups": [{"name": name, "cards": sorted(cards)} for name, cards in sorted(groups.items())],
        "held": [{"card": card, "by": by} for card, by in sorted(held.items())],
        "changes": {
            "fields": changes_fields,
            "notes": [{"card": target, "text": f"absorbe {card}"} for card, target in sorted(merges, key=lambda m: (m[1], m[0]))],
            "merges": [{"card": card, "into": target} for card, target in sorted(merges)],
            "closes": [{"card": card, "evidence": evidence} for card, evidence in sorted(closes)],
        },
        "debt": [{"card": card, "cap": cap, "reason": reason} for card, cap, reason in sorted(debt)],
        "unknown": sorted(unknown),
        "human_sessions": [{"cards": list(ids), "reason": reason} for ids, reason in sorted(sessions)],
    }


def run(state_dir: Path, path: Path, phases: object) -> dict:
    """Read and validate the proposal at `path`; a dry run that never writes."""
    state_dir = Path(state_dir)
    try:
        if not boardview.is_active(state_dir):
            return _envelope("needs_human", "intake --apply needs the card store: run `masflow.py board migrate "
                             "--apply` first", {"missing": "board migrate --apply"}, "intake apply: store not migrated")
        raw, _ = read_proposal(path)
        data = plan(raw, state_dir, phases)
    except ProposalError as exc:
        LOG.info("intake apply refused the proposal: %s", exc)
        return _envelope("rejected", str(exc), {"error": str(exc)}, "intake apply: proposal refused")
    except (CardError, OSError) as exc:
        LOG.warning("intake apply: card store unreadable: %s", exc)
        return _envelope("needs_human", f"intake --apply cannot read the card store: {exc}", {"error": str(exc)},
                         "intake apply: card store unreadable")
    if "problems" in data:
        LOG.info("intake apply: %d problems in proposal %s", len(data["problems"]), data["digest"])
        return _envelope("rejected", f"proposal has {len(data['problems'])} problems", data,
                         f"intake apply: {len(data['problems'])} problems")
    data["path"] = str(Path(path).absolute())
    LOG.info("intake apply: dry run of proposal %s, %d cards ordered", data["digest"], len(data["order"]))
    return _envelope("success", f"dry run: {len(data['order'])} cards ordered (digest {data['digest']})", data,
                     f"intake apply: dry run {data['digest']}")
