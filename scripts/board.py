"""
MAS-Flow board commands over a `cardstore.CardStore`: add, note, set, move, close, followup, query.

Each command returns a result envelope. Input is validated first, the card is resolved with the lock-free
`store.find`, and only a command that will write calls `create`, `update` or `archive` (one locked
read-modify-write), so a refusal never creates the store root or its lock. Bad input is `rejected`;
a store in an unsafe state (`CardError`) is `needs_human`.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from datetime import date

import cardfields
import cardstore
from cardstore import CardError, CardStore

LOG = logging.getLogger("masflow.board")

FIELD_SEPARATOR = " · "
FOLLOWUP_FIELDS = ("cap", "track")
_SEV_TOKEN = re.compile(r"sev:", re.IGNORECASE)
_UNSAFE_CHARS = ("'", "`", "$", "\\")
QUERY_STATUSES = cardstore.STATUSES + ("open", "all")


class Refusal(ValueError):
    """The command input is not acceptable; nothing was written."""


def envelope(status: str, summary: str, data: dict | None = None) -> dict:
    return {"agent": "masflow", "status": status, "summary": summary, "data": data or {},
            "handoff_log": f"board: {summary}"[:240]}


# --------------------------------------------------------------------------- validation

def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Refusal(f"{what} must not be empty")
    cause = cardstore.bad_text(value)
    if cause:
        raise Refusal(f"{what} has a {cause}")
    return value


def _value(value: object, what: str) -> str:
    text = _text(value, what)
    if FIELD_SEPARATOR in text:
        raise Refusal(f"{what} must not contain {FIELD_SEPARATOR!r}")
    return text


def _plain(value: object, what: str) -> str:
    """Free text written into notes: like `_text`, and no invisible format character (bidi, zero width)."""
    text = _text(value, what)
    for char in text:
        if unicodedata.category(char) == "Cf":
            raise Refusal(f"{what} has a format character U+{ord(char):04X}")
    return text


def _closes_ids(store: CardStore, value: str, owner: str, name: str = "closes") -> list[str]:
    """Validate a `closes`/`blocks` value: every ID is a distinct card (live or archived) other than `owner`."""
    ids: list[str] = []
    for token in (value or "").split(","):
        card_id = token.strip()
        if not card_id:
            raise Refusal(f"{name} has an empty id")
        if card_id.startswith("-") or not cardstore.valid_new_id(card_id):
            raise Refusal(f"{name} id {card_id!r} is not a card id")
        if card_id == owner:
            raise Refusal(f"{name} id {card_id!r} is the card itself")
        if card_id in ids:
            raise Refusal(f"{name} id {card_id!r} is repeated")
        if store.find(card_id) is None:
            raise Refusal(f"{name} id {card_id!r} is not a card")
        ids.append(card_id)
    return ids


def _classifier(store: CardStore, key: str, value: str, owner: str, phases: object) -> str:
    """Validate one classifier field value (`_value` rules, then the schema); `blocks` ids must be cards."""
    text = _value(value, f"value of {key}")
    try:
        checked = cardfields.check(key, text, owner=owner, phases=phases)
    except cardfields.FieldError as exc:
        raise Refusal(str(exc)) from exc
    if key == "blocks":
        checked = ", ".join(_closes_ids(store, checked, owner, "blocks"))
    return checked


def _existing_id(card_id: object) -> str:
    text = _text(card_id, "card id")
    if text.startswith("-"):
        raise Refusal("card id must not start with '-'")
    return text


def _day(day: str | None) -> str:
    return _text(day if day is not None else date.today().isoformat(), "day")


def _open_card(store: CardStore, card_id: str, what: str) -> tuple[cardstore.Card, str]:
    path = store.find(card_id)
    if path is None:
        raise Refusal(f"card {card_id!r} not found")
    if path.parent == store.archive_dir:
        raise Refusal(f"card {card_id!r} is archived: cannot {what}")
    _, card, text = store.read(card_id)
    return card, text


def _run(action: str, work) -> dict:
    try:
        return work()
    except Refusal as exc:
        LOG.info("board %s refused: %s", action, exc)
        return envelope("rejected", str(exc))
    except CardError as exc:
        LOG.warning("board %s: store in an unsafe state: %s", action, exc)
        return envelope("needs_human", f"card store is in an unsafe state: {exc}")


# --------------------------------------------------------------------------- commands

def add(store: CardStore, card_id: str, title: str, fields: dict[str, str], status: str = "inbox",
        day: str | None = None, phases: object = None) -> dict:
    def work() -> dict:
        new_id = _text(card_id, "card id")
        if not cardstore.valid_new_id(new_id):
            raise Refusal(f"card id {new_id!r} is not valid: use letters, digits and _ . + - (no leading '-')")
        clean_title = _text(title, "title")
        if status not in cardstore.OPEN_STATUSES:
            raise Refusal(f"status {status!r} is not one of {list(cardstore.OPEN_STATUSES)}")
        clean_fields: dict[str, str] = {}
        for key, value in (fields or {}).items():
            if key not in cardstore.FIELDS:
                raise Refusal(f"unknown field {key!r}: use one of {list(cardstore.FIELDS)}")
            if key in cardfields.CLASSIFIER_FIELDS:
                clean_fields[key] = _classifier(store, key, value, new_id, phases)
            else:
                clean_fields[key] = _value(value, f"field {key}")
        if "closes" in clean_fields:
            clean_fields["closes"] = ", ".join(_closes_ids(store, clean_fields["closes"], new_id))
        when = _day(day)
        if store.find(new_id) is not None:
            raise Refusal(f"card {new_id!r} already exists")
        text = cardstore.append_note(
            cardstore.format_card(new_id, clean_title, status, clean_fields), "created", when)
        store.create(new_id, text)
        LOG.info("board add: created card %s with status %s", new_id, status)
        return envelope("success", f"added card {new_id} ({status})",
                        {"id": new_id, "path": str(store.live_path(new_id)),
                         "written": [str(store.live_path(new_id))]})
    return _run("add", work)


def note(store: CardStore, card_id: str, text: str, day: str | None = None) -> dict:
    def work() -> dict:
        target = _existing_id(card_id)
        line = _text(text, "note")
        when = _day(day)
        _open_card(store, target, "add a note")
        store.update(target, lambda current: cardstore.append_note(current, line, when))
        LOG.info("board note: card %s", target)
        return envelope("success", f"noted card {target}",
                        {"id": target, "written": [str(store.live_path(target))]})
    return _run("note", work)


def set_field(store: CardStore, card_id: str, assignment: str, day: str | None = None,
              phases: object = None) -> dict:
    def work() -> dict:
        target = _existing_id(card_id)
        key, equals, raw = (assignment or "").partition("=")
        if not equals:
            raise Refusal("assignment must be field=value")
        if key not in cardstore.SETTABLE:
            raise Refusal(f"field {key!r} cannot be set: use one of {list(cardstore.SETTABLE)}"
                          " (status changes go through move or close)")
        clearing = key == "closes" and raw == ""
        value = ""
        if key in cardfields.CLASSIFIER_FIELDS:
            value = _classifier(store, key, raw, target, phases)
        elif not clearing:
            value = _text(raw, f"value of {key}") if key == "title" else _value(raw, f"value of {key}")
        if key == "closes" and not clearing:
            value = ", ".join(_closes_ids(store, value, target))
        when = _day(day) if key == "closes" else None
        _open_card(store, target, "set a field")

        def change(current: str) -> str:
            if key != "closes":
                return cardstore.set_field(current, key, value)
            old = cardstore.parse_card(current).fields.get("closes")
            if clearing:
                if old is None:
                    raise Refusal(f"card {target!r} has no closes to clear")
                line = f"closes cleared: {old}"
            elif old is None:
                line = f"closes: {value}"
            else:
                line = f"closes: {old} -> {value}"
            return cardstore.append_note(
                cardstore.set_field(current, "closes", None if clearing else value), line, when)
        store.update(target, change)
        LOG.info("board set: card %s field %s", target, key)
        return envelope("success", f"set {key} of card {target}",
                        {"id": target, "field": key, "value": value,
                         "written": [str(store.live_path(target))]})
    return _run("set", work)


def move(store: CardStore, card_id: str, status: str, day: str | None = None) -> dict:
    def work() -> dict:
        target = _existing_id(card_id)
        if status not in cardstore.OPEN_STATUSES:
            raise Refusal(f"status {status!r} is not one of {list(cardstore.OPEN_STATUSES)}"
                          " (use close to finish a card)")
        when = _day(day)
        _open_card(store, target, "move")
        seen: list[str] = []

        def change(current: str) -> str:
            old_status = cardstore.parse_card(current).status
            if old_status == "done":
                raise Refusal(f"card {target!r} is archived: cannot move")
            if old_status == status:
                raise Refusal(f"card {target!r} is already {status}")
            seen.append(old_status)
            return cardstore.append_note(cardstore.set_field(current, "status", status),
                                         f"moved {old_status} -> {status}", when)
        store.update(target, change)
        old = seen[0]
        LOG.info("board move: card %s %s -> %s", target, old, status)
        return envelope("success", f"moved card {target} from {old} to {status}",
                        {"id": target, "from": old, "to": status,
                         "written": [str(store.live_path(target))]})
    return _run("move", work)


def close(store: CardStore, card_id: str, day: str | None = None, evidence: str | None = None) -> dict:
    def work() -> dict:
        target = _existing_id(card_id)
        when = _day(day)
        proof = _plain(evidence, "evidence") if evidence is not None else None
        card, _ = _open_card(store, target, "close")
        stored = card.fields.get("closes")
        ids = _closes_ids(store, stored, target) if stored is not None else []
        to_close: list[str] = []
        already_closed: list[str] = []
        for other in ids:
            path = store.find(other)
            if path is None:
                raise Refusal(f"closes id {other!r} is not a card")
            (already_closed if path.parent == store.archive_dir else to_close).append(other)
        if ids and proof is None:
            raise Refusal(f"card {target!r} closes {ids}: close needs --evidence")

        def change_self(current: str) -> str:
            if cardstore.parse_card(current).fields.get("closes") != stored:
                raise Refusal(f"closes of card {target!r} changed meanwhile: nothing was closed")
            line = "closed" if proof is None else f"closed: {proof}"
            return cardstore.append_note(cardstore.set_field(current, "status", "done"), line, when)

        def change_other(current: str) -> str:
            return cardstore.append_note(cardstore.set_field(current, "status", "done"),
                                         f"closed by {target}: {proof}", when)
        changes = [(target, change_self)] + [(other, change_other) for other in to_close]
        store.archive_many(changes)
        closed = [target] + to_close
        LOG.info("board close: archived %s (already closed: %s)", closed, already_closed)
        return envelope("success", f"closed card {target}" + (f" and {len(to_close)} more" if to_close else ""),
                        {"id": target, "path": str(store.archive_path(target)), "closed": closed,
                         "already_closed": already_closed,
                         "written": [str(store.archive_path(item)) for item in closed]})
    return _run("close", work)


def followup(store: CardStore, story: str, text: str, fields: dict[str, str] | None = None,
             day: str | None = None, sev: str | None = None) -> dict:
    def work() -> dict:
        if sev not in cardfields.FOLLOWUP_SEVERITIES:
            raise Refusal(f"follow-up sev {sev!r} is not one of {list(cardfields.FOLLOWUP_SEVERITIES)}"
                          " (low goes to deuda, info to history)")
        name = _text(story, "story")
        card_id = f"{name}-FOLLOWUPS"
        if name.startswith(("-", ".")) or not cardstore.valid_new_id(card_id):
            raise Refusal(f"story {name!r} is not valid: use letters, digits and _ . + - (no leading '-' or '.')")
        body = _plain(text, "follow-up")
        word = cardfields.closing_word(body)
        if word:
            raise Refusal(f"follow-up must not hold the closing word {word!r}")
        if FIELD_SEPARATOR in body or _SEV_TOKEN.search(body):
            raise Refusal(f"follow-up must not hold {FIELD_SEPARATOR!r} or a sev: token")
        if any(char in body for char in _UNSAFE_CHARS):
            raise Refusal("follow-up must not hold a single quote, backtick, $ or backslash")
        line = f"sev: {sev} · {body}"
        given: dict[str, str] = {}
        for key, value in (fields or {}).items():
            if key not in FOLLOWUP_FIELDS:
                raise Refusal(f"follow-up field {key!r} is not one of {list(FOLLOWUP_FIELDS)}")
            given[key] = _value(value, f"field {key}")
        when = _day(day)
        path = store.find(card_id)
        if path is not None and path.parent == store.archive_dir:
            raise Refusal(f"card {card_id!r} is archived: cannot add a follow-up")

        def append(current: str) -> str:
            stored = cardstore.parse_card(current).fields
            for key, value in given.items():
                if stored.get(key) != value:
                    raise Refusal(f"field {key} is {stored.get(key)!r} on card {card_id!r}, not {value!r}")
            return cardstore.append_note(current, line, when)

        created = False
        if path is None:
            new_text = cardstore.append_note(cardstore.append_note(
                cardstore.format_card(card_id, f"Follow-ups of {name}", "inbox", given), "created", when),
                line, when)
            try:
                store.create(card_id, new_text)
                created = True
            except CardError:
                now = store.find(card_id)
                if now is None or now.parent == store.archive_dir:
                    raise
                LOG.info("board followup: %s was created meanwhile, appending", card_id)
        if not created:
            store.update(card_id, append)
        LOG.info("board followup: card %s %s", card_id, "created" if created else "updated")
        return envelope("success", f"{'created' if created else 'noted'} card {card_id}",
                        {"id": card_id, "created": created, "written": [str(store.live_path(card_id))]})
    return _run("followup", work)


def _project(card: cardstore.Card, names: list[str] | None, notes: bool) -> dict:
    values: dict = {"id": card.id, "title": card.title, "status": card.status}
    values.update(card.fields)
    values.update(card.extra)
    names = names if names else list(values)
    row = {name: values.get(name) for name in names}
    if notes:
        row["notes"] = [line for line in card.body.split("\n") if line.strip()]
    return row


def query(store: CardStore, status: str = "open", cap: str | None = None,
          fields: list[str] | None = None, notes: bool = False) -> dict:
    def work() -> dict:
        if status not in QUERY_STATUSES:
            raise Refusal(f"status {status!r} is not one of {list(QUERY_STATUSES)}")
        for name in fields or []:
            _text(name, "field name")
        found = [card for _, card in store.cards(include_archive=status in ("all", "done"))]
        if status == "open":
            found = [card for card in found if card.status != "done"]
        elif status != "all":
            found = [card for card in found if card.status == status]
        if cap is not None:
            found = [card for card in found if card.fields.get("cap") == cap]
        found.sort(key=lambda card: card.id)
        rows = [_project(card, fields, notes) for card in found]
        return envelope("success", f"{len(rows)} card(s)", {"cards": rows})
    return _run("query", work)
