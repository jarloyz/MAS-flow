"""
MAS-Flow sealed-plan reader: the one place that reads a sealed plan (`fingerprint.json`) and says what it can trust.

`load` takes no lock, runs no git and writes nothing. The fingerprint, base.json and the events are untrusted input
(RC3, RC16): no value of them reaches a path or a command, and every piece of their text that enters a reason goes
through `echo` (RC21).
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from pathlib import Path

import planlane
import planseal
import specs
import state

HEX64 = re.compile(r"[0-9a-f]{64}")
FINGERPRINT_KEYS = {"version", "plan", "sealed_at", "card", "planning_bases", "bases", "files", "slices", "plan_files"}
SLICE_KEYS = {"project", "writes", "reads"}
FIXED_PLAN_FILES = ("base.json", "handoff#1", "handoff#2", "handoff#3", "handoff#5", "handoff#meta")
ECHO_LIMIT = 80


@dataclasses.dataclass
class Sealed:
    """What `load` found. A non-empty `invalid` means nothing else in it may be trusted."""
    plan_id: str
    invalid: list[str] = dataclasses.field(default_factory=list)
    changed: list[str] = dataclasses.field(default_factory=list)
    fingerprint: dict = dataclasses.field(default_factory=dict)
    digest: str = ""
    base: dict | None = None
    seal_event: dict | None = None


def echo(value: object) -> str:
    """The only way untrusted text enters a reason, an event or an envelope: printable ASCII, at most 80 characters."""
    text = value if isinstance(value, str) else repr(value)
    return "".join(char if 0x20 <= ord(char) < 0x7F else "?" for char in text[:ECHO_LIMIT])


# --------------------------------------------------------------------------- the fingerprint file (rules 1-2)

def _is_sha(value: object) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def _last_seal_event(events: list[dict], plan_id: str) -> dict | None:
    found = [event for event in events if isinstance(event, dict) and event.get("plan") == plan_id
             and event.get("mode") == "plan_seal" and event.get("agent") == "masflow"
             and event.get("status") == "success"]
    return found[-1] if found else None


def _read_fingerprint(state_dir: Path, plan_id: str, events: list[dict], sealed: Sealed) -> bool:
    """Fill `fingerprint`, `digest` and `seal_event`; False (with a reason in `invalid`) when the file is not trusted."""
    try:
        raw = planseal.read_regular(planlane.fingerprint_path(state_dir, plan_id))
    except OSError:
        sealed.invalid.append("fingerprint.json is missing or unreadable")
        return False
    sealed.digest = hashlib.sha256(raw).hexdigest()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        sealed.invalid.append("fingerprint.json is not valid UTF-8 JSON")
        return False
    if not isinstance(data, dict):
        sealed.invalid.append("fingerprint.json is not a JSON object")
        return False
    event = _last_seal_event(events, plan_id)
    if event is None:
        sealed.invalid.append("no plan_seal event records this plan")
        return False
    if event.get("fingerprint_sha256") != sealed.digest:
        sealed.invalid.append("fingerprint.json differs from the last plan_seal event")
        return False
    sealed.fingerprint = data
    sealed.seal_event = event
    return True


# --------------------------------------------------------------------------- schema (rules 3-5)

def _key_problem(key: object, bases: dict) -> str | None:
    if not isinstance(key, str):
        return f"key {echo(key)} is not a string"
    project, sep, path = key.partition(":")
    if not sep or project not in bases:
        return f"key {echo(key)} has no project of bases"
    reason = specs.path_problem(path)
    return f"key {echo(key)}: path {reason}" if reason else None


def _project_map_problems(name: str, value: object, projects: dict[str, Path]) -> list[str]:
    if not isinstance(value, dict):
        return [f"{name} is not an object"]
    found = []
    for project, sha in value.items():
        if not isinstance(project, str) or project not in projects:
            found.append(f"{name} names an unconfigured project {echo(project)}")
        if not isinstance(sha, str) or planseal.SHA1.fullmatch(sha) is None:
            found.append(f"{name} base of {echo(project)} is not a 40 hex sha")
    return found


def _slice_problems(slices: object, bases: dict) -> list[str]:
    if not isinstance(slices, dict):
        return ["slices is not an object"]
    found: list[str] = []
    for slice_id, item in slices.items():
        label = f"slice {echo(slice_id)}"
        if not isinstance(slice_id, str) or state.SLICE_ID.fullmatch(slice_id) is None:
            found.append(f"{label}: invalid slice id")
            continue
        if not isinstance(item, dict) or set(item) != SLICE_KEYS:
            found.append(f"{label}: keys must be exactly project, writes, reads")
            continue
        if not isinstance(item["project"], str) or item["project"] not in bases:
            found.append(f"{label}: project {echo(item['project'])} is not in bases")
        for field in ("writes", "reads"):
            entries = item[field]
            if not isinstance(entries, list):
                found.append(f"{label}: {field} is not a list")
                continue
            for key in entries:
                problem = _key_problem(key, bases)
                if problem:
                    found.append(f"{label}: {field} {problem}")
    return found


def _files_problems(files: object, bases: dict) -> list[str]:
    if not isinstance(files, dict):
        return ["files is not an object"]
    found = []
    for key, value in files.items():
        problem = _key_problem(key, bases)
        if problem:
            found.append(f"files {problem}")
        if value != "absent" and not _is_sha(value):
            found.append(f"files {echo(key)}: value is neither 'absent' nor a sha256")
    return found


def _schema_problems(data: dict, plan_id: str, projects: dict[str, Path]) -> list[str]:
    version = data.get("version")
    if version == 1 and not isinstance(version, bool):
        return ["fingerprint version 1 was sealed before card digests: the card was never checked; "
                "re-seal with plan-seal"]
    if set(data) != FINGERPRINT_KEYS:
        return ["fingerprint keys must be exactly " + ", ".join(sorted(FINGERPRINT_KEYS))]
    found: list[str] = []
    if isinstance(version, bool) or not isinstance(version, int) or version != 2:
        found.append(f"fingerprint version must be 2, got {echo(version)}")
    if not _is_sha(data["card"]):
        found.append("fingerprint card is not a sha256")
    if data["plan"] != plan_id:
        found.append(f"fingerprint plan is {echo(data['plan'])}, expected {echo(plan_id)}")
    if not planseal.aware_datetime(data["sealed_at"]):
        found.append(f"fingerprint sealed_at {echo(data['sealed_at'])} is not an aware ISO datetime")
    found += _project_map_problems("bases", data["bases"], projects)
    found += _project_map_problems("planning_bases", data["planning_bases"], projects)
    if found:
        return found
    if set(data["bases"]) != set(data["planning_bases"]):
        return ["bases and planning_bases name different projects"]
    found += _files_problems(data["files"], data["bases"])
    found += _slice_problems(data["slices"], data["bases"])
    if not isinstance(data["plan_files"], dict):
        found.append("plan_files is not an object")
    return found


def _consistency_problems(data: dict) -> list[str]:
    declared = {key for item in data["slices"].values() for key in item["writes"] + item["reads"]}
    found = []
    if set(data["files"]) != declared:
        found.append("files keys differ from the writes and reads of the slices")
    expected = set(FIXED_PLAN_FILES) | {f"slices/slice-{slice_id}.md" for slice_id in data["slices"]}
    plan_files = data["plan_files"]
    if set(plan_files) != expected:
        found.append("plan_files keys differ from the plan files the seal binds")
    for key, value in plan_files.items():
        if key == "handoff#meta":
            valid = isinstance(value, str)
        else:
            valid = _is_sha(value)
        if not valid:
            found.append(f"plan_files {echo(key)}: value has the wrong shape")
    return found


# --------------------------------------------------------------------------- load

def load(state_dir: Path, plan_id: str, projects: dict[str, Path], events: list[dict],
         snap: planseal.Snapshot) -> Sealed:
    """Read the sealed plan `plan_id` against the snapshot `snap` of its files. No lock, no git, no write."""
    sealed = Sealed(plan_id if planlane.valid_id(plan_id) else echo(plan_id))
    if not planlane.valid_id(plan_id):
        sealed.invalid.append(f"invalid plan id {echo(plan_id)}")
        return sealed
    if snap.unsafe:
        sealed.invalid += [f"unsafe path {echo(path)}" for path in snap.unsafe]
        return sealed
    if snap.missing:
        sealed.invalid.append(f"no prepared handoff for {echo(plan_id)}")
        return sealed
    if snap.unreadable:
        sealed.invalid += [f"plan file unreadable: {echo(reason)}" for reason in snap.unreadable]
        return sealed
    if not _read_fingerprint(state_dir, plan_id, events, sealed):
        return sealed
    data = sealed.fingerprint
    sealed.invalid += _schema_problems(data, plan_id, projects)
    if not sealed.invalid:
        sealed.invalid += _consistency_problems(data)
    if sealed.invalid:
        return sealed
    plan_files = data["plan_files"]
    sealed.changed = sorted(key for key in set(plan_files) | set(snap.plan_files)
                            if plan_files.get(key) != snap.plan_files.get(key))
    if planseal.card_digest(state_dir, plan_id) != data["card"]:
        sealed.changed = sorted(sealed.changed + ["card"])
    used = planseal.used_projects(data["slices"])
    if "base.json" not in sealed.changed:
        record, problems = planseal.base_record(snap, plan_id, projects, used, events)
        sealed.invalid += [echo(problem) for problem in problems]
        if record is not None:
            sealed.base = record
            if data["planning_bases"] != {name: record["bases"][name] for name in used}:
                sealed.invalid.append("planning_bases differ from the base record of the used projects")
    if not any(key.startswith("slices/") for key in sealed.changed):
        if data["slices"] != planseal.load_specs(snap, projects):
            sealed.invalid.append("fingerprint slices differ from the slice specs")
    return sealed
