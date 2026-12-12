"""
MAS-Flow planning lane: the prepared store (`<state>/prepared/<ID>/`) where the next stories are planned
while the live handoff keeps serving the story in flight.

Pure helpers plus a few filesystem checks. The caller holds `state.locked`; nothing here takes the lock.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
from datetime import date
from pathlib import Path

import state

ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")
DEFAULT_PLANNING = {"ahead": 3, "max_age_days": 5}
TRACKS = (None, "fast", "standard", "full")
EXTRA_KEYS = ("closes",)
DIGEST_MODES = ("plan_review", "threat_model")


def valid_id(text: str) -> bool:
    """A story id or project name that is safe to use as a path segment."""
    return isinstance(text, str) and ID_PATTERN.fullmatch(text) is not None


def _checked(text: str, what: str) -> str:
    if not valid_id(text):
        raise ValueError(f"invalid {what} {text!r}")
    return text


# --------------------------------------------------------------------------- paths

def prepared_root(state_dir: Path) -> Path:
    return state_dir / "prepared"


def prepared_dir(state_dir: Path, plan_id: str) -> Path:
    return prepared_root(state_dir) / _checked(plan_id, "plan id")


def prepared_handoff(state_dir: Path, plan_id: str) -> Path:
    return prepared_dir(state_dir, plan_id) / "handoff.md"


def prepared_slices(state_dir: Path, plan_id: str) -> Path:
    return prepared_dir(state_dir, plan_id) / "slices"


def base_path(state_dir: Path, plan_id: str) -> Path:
    return prepared_dir(state_dir, plan_id) / "base.json"


def fingerprint_path(state_dir: Path, plan_id: str) -> Path:
    return prepared_dir(state_dir, plan_id) / "fingerprint.json"


def main_dir(state_dir: Path, project: str) -> Path:
    return state_dir / ".main" / _checked(project, "project name")


def prepared_ids(state_dir: Path) -> list[str]:
    """Ids of the real (non-symlink) directories under prepared/ with a valid name."""
    root = prepared_root(state_dir)
    if root.is_symlink() or not root.is_dir():
        return []
    return sorted(entry.name for entry in root.iterdir()
                  if valid_id(entry.name) and entry.is_dir() and not entry.is_symlink())


# --------------------------------------------------------------------------- safety (RC7)

def unsafe_paths(state_dir: Path, plan_id: str) -> list[str]:
    """Entries of prepared/<ID> that are not a real directory or regular file inside it (symlinks, devices...)."""
    root = prepared_root(state_dir)
    target = prepared_dir(state_dir, plan_id)
    bad: list[str] = []
    for guarded in (root, target):
        try:
            mode = guarded.lstat().st_mode
        except FileNotFoundError:
            return bad
        if not stat.S_ISDIR(mode):
            bad.append(str(guarded))
            return bad
    resolved = target.resolve()
    pending = [target]
    while pending:
        for entry in sorted(pending.pop().iterdir()):
            mode = entry.lstat().st_mode
            if stat.S_ISDIR(mode):
                if entry.resolve().is_relative_to(resolved):
                    pending.append(entry)
                    continue
            elif stat.S_ISREG(mode) and entry.resolve().is_relative_to(resolved):
                continue
            bad.append(str(entry))
    return bad


# --------------------------------------------------------------------------- handoff validation (RC4)

def duplicated_keys(text: str) -> list[str]:
    """Front matter keys written more than once, in first-seen order (no closed front matter = [])."""
    if not text.startswith("---\n") or text.find("\n---\n", 4) == -1:
        return []
    end = text.find("\n---\n", 4)
    seen: dict[str, int] = {}
    for line in text[4:end].splitlines():
        if line.strip() and not line.lstrip().startswith("#") and ":" in line:
            key = line.split(":", 1)[0].strip()
            seen[key] = seen.get(key, 0) + 1
    return [key for key, count in seen.items() if count > 1]


def handoff_problems(text: str, handoff_keys: list[str], status: str = "planned") -> list[str]:
    if not text.startswith("---\n") or text.find("\n---\n", 4) == -1:
        return ["handoff has no closed front matter"]
    problems = [f"front matter key '{key}' is duplicated" for key in duplicated_keys(text)]
    meta, body = state.split_front_matter(text)
    problems += [f"front matter missing key '{key}'" for key in handoff_keys if key not in meta]
    allowed = set(handoff_keys) | set(EXTRA_KEYS)
    problems += [f"front matter key '{key}' is not allowed" for key in meta if key not in allowed]
    if "status" in meta and meta["status"] != status:
        problems.append(f"status must be '{status}', got {meta['status']!r}")
    if "track" in meta and meta["track"] not in TRACKS:
        problems.append(f"track must be null, fast, standard or full, got {meta['track']!r}")
    numbers = [match.group(1) for match in state.HEADING.finditer(body)]
    problems += [f"heading '## {number}.' is duplicated" for number in sorted(set(numbers)) if numbers.count(number) > 1]
    return problems


# --------------------------------------------------------------------------- digests (RC1, RC15)

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def identity_digest(meta: dict) -> str:
    """The `handoff#meta` string: the identity keys of a front matter, volatile keys left out."""
    identity = {key: meta.get(key) for key in ("story", "title", "capability", "track", "closes")}
    return json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def plan_digests(state_dir: Path, plan_id: str, sections: tuple[str, ...] = ("1", "3")) -> dict[str, str]:
    """What a plan_review / threat_model verdict is bound to. Volatile keys (phase, next_agent, updated_at...) stay out."""
    text = prepared_handoff(state_dir, plan_id).read_text(encoding="utf-8")
    meta, body = state.split_front_matter(text)
    parts = state.sections(body)
    digests = {f"handoff#{number}": _sha(parts.get(number, "").encode("utf-8")) for number in sections}
    specs = prepared_slices(state_dir, plan_id)
    for spec in sorted(specs.glob("*")) if specs.is_dir() else []:
        if spec.is_file():
            digests[f"slices/{spec.name}"] = _sha(spec.read_bytes())
    base = base_path(state_dir, plan_id)
    digests["base.json"] = _sha(base.read_bytes()) if base.is_file() else "absent"
    digests["handoff#meta"] = identity_digest(meta)
    return digests


# --------------------------------------------------------------------------- config

def settings(config: dict) -> dict:
    value = config.get("planning")
    return {**DEFAULT_PLANNING, **(value if isinstance(value, dict) else {})}


def config_problems(config: dict) -> list[str]:
    if "planning" not in config:
        return []
    value = config["planning"]
    if not isinstance(value, dict):
        return ["config.planning: expected an object"]
    problems = []
    unknown = sorted(set(value) - set(DEFAULT_PLANNING))
    if unknown:
        problems.append(f"config.planning: unknown keys {', '.join(unknown)} (known: {', '.join(DEFAULT_PLANNING)})")
    for key in DEFAULT_PLANNING:
        if key in value and (isinstance(value[key], bool) or not isinstance(value[key], int) or value[key] < 1):
            problems.append(f"config.planning.{key}: expected an integer >= 1, got {value[key]!r}")
    return problems


# --------------------------------------------------------------------------- templates and checks

def new_handoff(template: str, plan_id: str, today: date | str) -> str:
    return state.update_front_matter(template, {"story": plan_id, "status": "planned", "phase": 1.5,
                                                "updated_at": str(today)})


def problems(state_dir: Path, config: dict, handoff_keys: list[str], root: Path) -> list[str]:
    """Problems of every prepared story, plus those of the slice spec front matter (prepared and live)."""
    import specs  # local: keeps the import graph free of cycles

    found = specs.check_problems(state_dir, config, root)
    top = prepared_root(state_dir)
    if top.is_symlink():
        return found + [f"prepared: {top} is a symlink"]
    if not top.is_dir():
        return found
    for entry in sorted(top.iterdir()):
        label = f"prepared/{entry.name}: "
        if not valid_id(entry.name):
            found.append(label + "invalid story id")
            continue
        unsafe = unsafe_paths(state_dir, entry.name)
        if unsafe:
            found += [label + f"unsafe path {path}" for path in unsafe]
            continue
        handoff = prepared_handoff(state_dir, entry.name)
        if not handoff.is_file():
            found.append(label + "handoff.md is missing")
            continue
        text = handoff.read_text(encoding="utf-8")
        meta, _ = state.split_front_matter(text)
        if meta.get("story") != entry.name:
            found.append(label + f"story is {meta.get('story')!r}, expected {entry.name!r}")
        found += [label + problem for problem in handoff_problems(text, handoff_keys)]
        found += [label + problem for problem in state.budget_problems(prepared_dir(state_dir, entry.name), config)]
    return found


def append_event(state_dir: Path, event: dict) -> None:
    """One ASCII JSON line in events.jsonl. The caller holds the state lock."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / "events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=True) + "\n")
