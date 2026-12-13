"""
MAS-Flow intake: a read-only report of the open cards, their graph and their file footprints.

Takes no lock, writes nothing, appends no event. It fails closed (`needs_human`) on an unmigrated store or a
symlinked store entry. Card text never reaches git as an option: `footprint` and `files` pass `cardfields.check`
and `hygiene.require_safe`, and the commit git resolves is re-checked as plain hex before it is used.
"""
from __future__ import annotations

import logging
import os
import re
import stat
from pathlib import Path

import boardview
import cardfields
import cardgraph
import hygiene
from cardstore import CardError, CardStore

LOG = logging.getLogger("masflow.intake")

_FULL_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def _envelope(status: str, summary: str, data: dict, log: str) -> dict:
    return {"agent": "masflow", "status": status, "summary": summary, "data": data, "handoff_log": log}


def _archive(state_dir: Path, card_id: str) -> str | None:
    name = hygiene.card_archive_name(hygiene.card_key(card_id))
    try:
        info = os.lstat(Path(state_dir) / hygiene.CARD_ARCHIVE_DIR / name)
    except OSError:
        return None
    return f"{hygiene.CARD_ARCHIVE_DIR}/{name}" if stat.S_ISREG(info.st_mode) else None


def _footprint(card_id: str, fields: dict, projects: list[tuple[str, Path]],
               stale: list[dict], problems: list[dict]) -> None:
    footprint, files = fields["footprint"], fields["files"]

    def problem(cause: str) -> None:
        problems.append({"id": card_id, "footprint": footprint, "cause": cause})

    try:
        sha = cardfields.check("footprint", footprint, owner=card_id)
        entries = cardfields.split_list(cardfields.check("files", files, owner=card_id))
        for entry in entries:
            hygiene.require_safe("file", entry)
    except (cardfields.FieldError, hygiene.HygieneError) as exc:
        problem(str(exc))
        return
    reached = False
    for name, path in projects:
        try:
            hygiene.require_safe("project path", str(path))
            resolved = hygiene.git_lines(path, "rev-parse", "--verify", "--quiet", sha + "^{commit}")
        except hygiene.HygieneError:
            continue
        reached = True
        if len(resolved) != 1 or not _FULL_SHA.fullmatch(resolved[0]):
            problem(f"project {name}: git rev-parse returned an unexpected value")
            continue
        try:
            changed = hygiene.git_lines(path, "diff", "--name-only", "-z", resolved[0], "HEAD", "--", *entries,
                                        nul=True)
        except hygiene.HygieneError as exc:
            problem(f"project {name}: {exc}")
            continue
        if changed:
            stale.append({"id": card_id, "footprint": footprint, "project": name, "changed": changed})
    if not reached:
        problem("unknown commit")


def run(state_dir: Path, projects: list[tuple[str, Path]]) -> dict:
    state_dir = Path(state_dir)
    try:
        if not boardview.is_active(state_dir):
            return _envelope("needs_human", "intake needs the card store: run `masflow.py board migrate --apply` first",
                             {"missing": "board migrate --apply"}, "intake: store not migrated")
        loaded = CardStore(state_dir / boardview.CARDS_DIR).cards(include_archive=False)
    except (CardError, OSError) as exc:
        LOG.warning("intake: card store unreadable: %s", exc)
        return _envelope("needs_human", f"intake cannot read the card store: {exc}", {"error": str(exc)},
                         "intake: card store unreadable")

    cards: list[dict] = []
    nodes: list[dict] = []
    unclassified: list[str] = []
    no_files: list[str] = []
    bad_sev: list[dict] = []
    done_markers: list[dict] = []
    stale: list[dict] = []
    problems: list[dict] = []
    for _, card in loaded:
        fields = {**card.extra, **card.fields}
        cards.append({"id": card.id, "title": card.title, "status": card.status, "fields": fields,
                      "archive": _archive(state_dir, card.id)})
        nodes.append({"id": card.id, "fields": fields})
        if not fields.get("classified"):
            unclassified.append(card.id)
        if not fields.get("files"):
            no_files.append(card.id)
        sev = fields.get("sev")
        if sev is not None and sev not in cardfields.SEVERITIES:
            bad_sev.append({"id": card.id, "value": sev})
        marker = cardfields.done_marker(card.title + "\n" + card.body)
        if marker:
            done_markers.append({"id": card.id, "text": marker})
        if fields.get("footprint") and fields.get("files"):
            _footprint(card.id, fields, projects, stale, problems)

    internal, external = cardgraph.edges(nodes)
    data = {
        "cards": cards,
        "edges": internal,
        "external": external,
        "cycles": cardgraph.cycles([node["id"] for node in nodes], internal),
        "overlaps": cardgraph.overlaps(nodes),
        "unclassified": unclassified,
        "no_files": no_files,
        "bad_sev": bad_sev,
        "done_markers": done_markers,
        "stale": stale,
        "footprint_problems": problems,
    }
    LOG.info("intake: %d open cards, %d stale, %d footprint problems", len(cards), len(stale), len(problems))
    return _envelope("success", f"{len(cards)} open cards read", data, f"intake: {len(cards)} cards")
