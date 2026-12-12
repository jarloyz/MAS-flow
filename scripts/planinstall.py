"""
MAS-Flow planning lane: the all-or-nothing installer of a promoted plan.

The only writer of the live handoff and the live `slices/` for a promote. The plan is staged in
`<state>/.promote/` (`handoff.md`, `slices/`, `journal.json` last), committed with two renames and one event,
and restored from memory on any failure. A crash leaves the staging behind: `recover` treats it as UNTRUSTED
input and acts only when the journal, the live handoff and the live slices all agree with each other (RC19).

The caller holds `state.locked`; nothing here takes the lock and nothing here runs git.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path

import planlane
import planseal
import state

STAGING = ".promote"
STAGED_NAMES = frozenset({"handoff.md", "slices", "journal.json"})
JOURNAL_KEYS = frozenset({"version", "plan", "before_sha256", "handoff_sha256", "specs", "event"})
EVENT_KEYS = frozenset({"ts", "story", "plan", "agent", "mode", "status", "phase", "track", "fingerprint_sha256",
                        "bases", "checked_bases", "review", "message"})
MESSAGE_LIMIT = 300
_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")


# --------------------------------------------------------------------------- validation

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _aware(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return False
    return moment.tzinfo is not None and moment.utcoffset() is not None


def _commit_map(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(key, str) and isinstance(item, str)
                                           and _COMMIT.fullmatch(item) is not None for key, item in value.items())


def valid_spec_name(name: object) -> bool:
    """`slice-<id>.md` with an id that is a safe path segment (no separator, no newline, ASCII)."""
    if not isinstance(name, str) or not name.isascii() or not (name.startswith("slice-") and name.endswith(".md")):
        return False
    return state.SLICE_ID.fullmatch(name[len("slice-"):-len(".md")]) is not None


def event_problem(event: object, plan_id: str) -> str | None:
    """None only for exactly the `plan_promote` event of `plan_id`; otherwise the first problem found."""
    if not isinstance(event, dict):
        return "event is not an object"
    if set(event) != EVENT_KEYS:
        return f"event keys differ from the plan_promote shape: {sorted(set(event) ^ EVENT_KEYS)}"
    if not planlane.valid_id(plan_id):
        return f"invalid plan id {plan_id!r}"
    checks = (
        (event["agent"] == "masflow", "agent must be masflow"),
        (event["mode"] == "plan_promote", "mode must be plan_promote"),
        (event["status"] == "success", "status must be success"),
        (event["plan"] == plan_id, "plan differs from the promoted plan"),
        (event["story"] == plan_id, "story differs from the promoted plan"),
        (event["phase"] == "4", "phase must be '4'"),
        (event["track"] in planlane.TRACKS, "track must be null, fast, standard or full"),
        (_is_sha(event["fingerprint_sha256"]), "fingerprint_sha256 must be 64 lowercase hex"),
        (isinstance(event["message"], str) and len(event["message"]) <= MESSAGE_LIMIT,
         f"message must be a string of at most {MESSAGE_LIMIT} characters"),
        (_aware(event["ts"]), "ts must be an aware ISO datetime"),
        (_commit_map(event["bases"]), "bases must map names to 40-hex commits"),
        (_commit_map(event["checked_bases"]), "checked_bases must map names to 40-hex commits"),
        (event["review"] is None or isinstance(event["review"], dict), "review must be null or an object"),
    )
    for passed, problem in checks:
        if not passed:
            return problem
    return None


def _journal_problem(journal: object) -> str | None:
    if not isinstance(journal, dict) or set(journal) != JOURNAL_KEYS:
        return "journal keys differ from the expected schema"
    if type(journal["version"]) is not int or journal["version"] != 1:
        return "journal version must be 1"
    if not isinstance(journal["plan"], str) or not planlane.valid_id(journal["plan"]):
        return "journal plan is not a valid id"
    if not _is_sha(journal["before_sha256"]) or not _is_sha(journal["handoff_sha256"]):
        return "journal handoff digests must be 64 lowercase hex"
    specs = journal["specs"]
    if not isinstance(specs, dict) or not specs:
        return "journal specs must be a non-empty object"
    if not all(valid_spec_name(name) and _is_sha(digest) for name, digest in specs.items()):
        return "journal specs must map valid slice names to 64 lowercase hex"
    return event_problem(journal["event"], journal["plan"])


# --------------------------------------------------------------------------- file helpers

def _mode(path: Path) -> int | None:
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return None


def _write_bytes(path: Path, data: bytes) -> None:
    """Create `path` exclusively, write, flush and fsync."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _read(path: Path) -> bytes:
    """Bytes of a regular file, never through a symlink; any failure is a ValueError."""
    try:
        return planseal.read_regular(path)
    except OSError as error:
        raise ValueError(f"{path} is not a readable regular file: {error}") from error


def _live_slices_names(path: Path) -> list[str] | None:
    """Names in the live slices directory; None when absent; ValueError when it is not a real directory."""
    mode = _mode(path)
    if mode is None:
        return None
    if not stat.S_ISDIR(mode):
        raise ValueError(f"{path} is not a real directory")
    return sorted(os.listdir(path))


def _events_size(state_dir: Path) -> int | None:
    try:
        return (state_dir / "events.jsonl").stat().st_size
    except FileNotFoundError:
        return None


def _truncate_events(state_dir: Path, size: int | None) -> None:
    target = state_dir / "events.jsonl"
    if size is None:
        if target.exists():
            target.unlink()
    elif target.exists() and target.stat().st_size != size:
        with target.open("r+b") as handle:
            handle.truncate(size)


def _append_event(state_dir: Path, event: dict) -> None:
    """Append the event; on a failure the file is cut back to its previous size and the error re-raised."""
    size = _events_size(state_dir)
    try:
        planlane.append_event(state_dir, event)
    except BaseException:
        _truncate_events(state_dir, size)
        raise


def _remove_staging(staging: Path, spec_names: list[str]) -> None:
    """Unlink the validated names and remove the directories; never a recursive delete."""
    slices = staging / "slices"
    if _mode(slices) is not None:
        for name in spec_names:
            if _mode(slices / name) is not None:
                os.unlink(slices / name)
        os.rmdir(slices)
    for name in ("handoff.md", "journal.json"):
        if _mode(staging / name) is not None:
            os.unlink(staging / name)
    os.rmdir(staging)


def _remove_live_slices(live: Path, spec_names: list[str], keep_directory: bool) -> None:
    for name in spec_names:
        if _mode(live / name) is not None:
            os.unlink(live / name)
    if not keep_directory:
        os.rmdir(live)


# --------------------------------------------------------------------------- install

def install(state_dir: Path, plan_id: str, handoff_text: str, specs: dict[str, str], event: dict) -> None:
    """Stage, commit and clean up; on any failure the live handoff, slices and events are as they were."""
    problem = event_problem(event, plan_id)
    if problem:
        raise ValueError(problem)
    if not isinstance(specs, dict) or not specs or not all(valid_spec_name(name) for name in specs):
        raise ValueError("specs must be a non-empty mapping of valid slice-<id>.md names")
    if not isinstance(handoff_text, str) or not all(isinstance(text, str) for text in specs.values()):
        raise ValueError("handoff and specs must be text")
    if state.split_front_matter(handoff_text)[0].get("story") != plan_id:
        raise ValueError(f"the handoff to install is not the story {plan_id!r}")

    live_handoff = state_dir / "handoff.md"
    live_slices = state_dir / "slices"
    mode = _mode(live_handoff)
    if mode is None or not stat.S_ISREG(mode):
        raise ValueError(f"{live_handoff} is not a regular file")
    before = _read(live_handoff)
    existing = _live_slices_names(live_slices)
    if existing:
        raise ValueError(f"{live_slices} is not empty")

    staging = state_dir / STAGING
    try:
        os.mkdir(staging)
    except FileExistsError as error:
        raise ValueError(f"{staging} already exists: recover or remove it first") from error

    handoff_bytes = handoff_text.encode("utf-8")
    spec_bytes = {name: text.encode("utf-8") for name, text in specs.items()}
    journal = {"version": 1, "plan": plan_id, "before_sha256": _sha(before), "handoff_sha256": _sha(handoff_bytes),
               "specs": {name: _sha(data) for name, data in spec_bytes.items()}, "event": event}
    events_size = _events_size(state_dir)
    renamed = replaced = False
    try:
        _write_bytes(staging / "handoff.md", handoff_bytes)
        os.mkdir(staging / "slices")
        for name, data in spec_bytes.items():
            _write_bytes(staging / "slices" / name, data)
        _write_bytes(staging / "journal.json", json.dumps(journal, ensure_ascii=True, sort_keys=True).encode("ascii"))
        if _sha(planseal.read_regular(staging / "handoff.md")) != journal["handoff_sha256"]:
            raise OSError("staged handoff differs from its digest")
        for name, digest in journal["specs"].items():
            if _sha(planseal.read_regular(staging / "slices" / name)) != digest:
                raise OSError(f"staged {name} differs from its digest")
        os.rename(staging / "slices", live_slices)
        renamed = True
        os.replace(staging / "handoff.md", live_handoff)
        replaced = True
        planlane.append_event(state_dir, event)
        _remove_staging(staging, list(spec_bytes))
    except BaseException:
        _restore(state_dir, staging, before, list(spec_bytes), existing is not None, renamed, replaced, events_size)
        raise


def _restore(state_dir: Path, staging: Path, before: bytes, spec_names: list[str], slices_existed: bool,
             renamed: bool, replaced: bool, events_size: int | None) -> None:
    """Undo what this install did, from memory. Every step runs even when an earlier one fails."""
    failures: list[BaseException] = []

    def attempt(step, *args) -> None:
        try:
            step(*args)
        except Exception as error:  # noqa: BLE001 - restoring must go on
            failures.append(error)

    if replaced:
        temporary = state_dir / "handoff.md.restore"
        attempt(_restore_handoff, temporary, state_dir / "handoff.md", before)
    if renamed:
        attempt(_remove_live_slices, state_dir / "slices", spec_names, slices_existed)
    attempt(_truncate_events, state_dir, events_size)
    attempt(_remove_staging, staging, spec_names)
    if failures:
        raise RuntimeError("; ".join(f"{type(error).__name__}: {error}" for error in failures)) from failures[0]


def _restore_handoff(temporary: Path, live: Path, before: bytes) -> None:
    if _mode(temporary) is not None:
        os.unlink(temporary)
    _write_bytes(temporary, before)
    os.replace(temporary, live)


# --------------------------------------------------------------------------- recover

def _promoted(events: list[dict], plan: str) -> bool:
    return any(isinstance(item, dict) and item.get("mode") == "plan_promote" and item.get("status") == "success"
               and item.get("plan") == plan for item in events)


def _load_journal(staging: Path) -> dict:
    mode = _mode(staging)
    if not stat.S_ISDIR(mode):
        raise ValueError(f"{staging} is not a real directory")
    names = set(os.listdir(staging))
    if "journal.json" not in names or not names <= STAGED_NAMES:
        raise ValueError(f"{staging} holds unexpected entries: {sorted(names ^ STAGED_NAMES)}")
    try:
        journal = json.loads(_read(staging / "journal.json").decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{staging}/journal.json is not valid JSON") from error
    problem = _journal_problem(journal)
    if problem:
        raise ValueError(f"{staging}/journal.json: {problem}")
    return journal


def _check_staged(staging: Path, journal: dict) -> bool:
    """Validate what is staged against the journal; True when the staged slices directory is still there."""
    if _mode(staging / "handoff.md") is not None and _sha(_read(staging / "handoff.md")) != journal["handoff_sha256"]:
        raise ValueError(f"{staging}/handoff.md differs from the journal")
    if _mode(staging / "slices") is None:
        return False
    names = _live_slices_names(staging / "slices")
    if names != sorted(journal["specs"]):
        raise ValueError(f"{staging}/slices differs from the journal")
    for name, digest in journal["specs"].items():
        if _sha(_read(staging / "slices" / name)) != digest:
            raise ValueError(f"{staging}/slices/{name} differs from the journal")
    return True


def _live_equals_journal(live: Path, journal: dict, staging: Path) -> None:
    names = _live_slices_names(live)
    if names is None or names != sorted(journal["specs"]):
        raise ValueError(f"{live} does not hold exactly the journaled slices ({staging} not trusted)")
    for name, digest in journal["specs"].items():
        if _sha(_read(live / name)) != digest:
            raise ValueError(f"{live}/{name} differs from the journal ({staging} not trusted)")


def recover(state_dir: Path, events: list[dict]) -> str | None:
    """Finish or undo an interrupted install: "rolled back", "rolled forward" or None (nothing left behind)."""
    staging = state_dir / STAGING
    if _mode(staging) is None:
        return None
    journal = _load_journal(staging)
    plan, specs = journal["plan"], journal["specs"]
    staged_slices = _check_staged(staging, journal)
    live_handoff = state_dir / "handoff.md"
    live_slices = state_dir / "slices"
    live_bytes = _read(live_handoff)
    live_sha = _sha(live_bytes)
    try:
        text = live_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{live_handoff} is not UTF-8; {staging} left alone") from error
    meta, _ = state.split_front_matter(text)
    duplicated = planlane.duplicated_keys(text)

    if live_sha == journal["before_sha256"] and not duplicated and meta.get("story") is None \
            and meta.get("status") == "idle":
        if not staged_slices:
            _live_equals_journal(live_slices, journal, staging)
            _remove_live_slices(live_slices, list(specs), keep_directory=False)
        _remove_staging(staging, list(specs))
        return "rolled back"
    if live_sha == journal["handoff_sha256"] and not duplicated and meta.get("story") == plan and not staged_slices:
        _live_equals_journal(live_slices, journal, staging)
        if not _promoted(events, plan):
            _append_event(state_dir, journal["event"])
        _remove_staging(staging, list(specs))
        return "rolled forward"
    raise ValueError(f"{staging} does not match the live state (handoff, slices); a Human must look")
