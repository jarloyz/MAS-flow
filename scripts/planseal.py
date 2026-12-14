"""
MAS-Flow plan seal: the checks of `plan-seal <ID>` and the `fingerprint.json` it writes.

The seal binds a prepared plan to the planning base (`base.json`), to the git objects its slices read and
write, and to the digests of the reviewed plan files. Nothing here takes the state lock or writes the plan:
the caller (`masflow.cmd_plan_seal`) holds `state.locked`, writes `fingerprint.json` and records the event.

Lock rule: no network git. Every git call goes through `planbase.git` and is a local object read.
Plan files are read ONCE into a `Snapshot`; the checks and the fingerprint both use it, so the digests that
were checked are the digests that get sealed.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import locale
import os
import re
import stat
import tempfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import planbase
import planlane
import specs
import state

VERDICTS = (("guard", "plan_review"), ("security", "threat_model"))
GOOD_VERDICTS = ("success", "warnings")
SEAL_SECTIONS = ("1", "2", "3", "5")
BLOB_MODES = ("100644", "100755")
SHA1 = re.compile(r"[0-9a-f]{40}")
OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
CONTROLS_HEADING = "### Threat-model required controls"
SLICE_FILE = re.compile(r"slice-(.+)\.md")


# --------------------------------------------------------------------------- git objects (RC9)

def _tree_entry(repo: Path, commit: str, path: str) -> tuple[str, str, str] | None:
    """`(mode, type, object id)` of `path` in `commit`, or None when it is absent. Only `<commit>:<parent>` reaches git."""
    parent, _, name = path.rpartition("/")
    listing = planbase.git(repo, "ls-tree", "-z", f"{commit}:{parent}")
    if listing.returncode != 0:
        if planbase.git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}").returncode != 0:
            raise ValueError(f"commit {commit} is not readable in {repo}")
        return None
    for record in listing.stdout.split("\0"):
        meta, tab, entry_name = record.partition("\t")
        fields = meta.split(" ")
        if tab and entry_name == name and len(fields) == 3:
            return fields[0], fields[1], fields[2]
    return None


def _object_id(data: bytes, object_id: str) -> str:
    digest = hashlib.sha1 if len(object_id) == 40 else hashlib.sha256
    return digest(b"blob %d\0" % len(data) + data).hexdigest()


def blob_sha256(repo: Path, commit: str, path: str) -> str:
    """`"absent"`, or the sha256 of the bytes of a regular blob (mode 100644/100755) of `commit`.

    The bytes come from `git cat-file` through `planbase.git` (text mode); a blob whose text round trip is not
    byte exact (binary, CR) is refused, because its hash would not be the hash of the committed bytes."""
    if not isinstance(commit, str) or OBJECT_ID.fullmatch(commit) is None:
        raise ValueError(f"invalid commit {commit!r}")
    reason = specs.path_problem(path)
    if reason:
        raise ValueError(f"invalid path {path!r}: {reason}")
    entry = _tree_entry(repo, commit, path)
    if entry is None:
        return "absent"
    mode, kind, object_id = entry
    if kind != "blob" or mode not in BLOB_MODES:
        raise ValueError(f"{path!r} is not a regular file at {commit[:12]} (mode {mode}, type {kind})")
    if OBJECT_ID.fullmatch(object_id) is None:
        raise ValueError(f"{path!r}: unexpected object id {object_id!r}")
    try:
        proc = planbase.git(repo, "cat-file", "blob", object_id)
    except ValueError as exc:  # undecodable output
        raise ValueError(f"{path!r} cannot be read exactly at {commit[:12]}: {exc}") from exc
    if proc.returncode != 0:
        raise ValueError(f"{path!r} cannot be read at {commit[:12]}: {proc.stderr.strip()}")
    try:
        data = proc.stdout.encode(locale.getencoding())
    except (UnicodeEncodeError, LookupError) as exc:
        raise ValueError(f"{path!r} cannot be read exactly at {commit[:12]}: {exc}") from exc
    if _object_id(data, object_id) != object_id:
        raise ValueError(f"{path!r} cannot be read exactly at {commit[:12]} (binary or CR bytes)")
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- the plan snapshot

@dataclasses.dataclass
class Snapshot:
    """The plan files read once, mirrored into a private temporary state directory (`root`)."""
    plan_id: str
    root: Path
    unsafe: list[str] = dataclasses.field(default_factory=list)
    missing: bool = False
    unreadable: list[str] = dataclasses.field(default_factory=list)
    handoff: str = ""
    specs: dict[str, str] = dataclasses.field(default_factory=dict)
    base_bytes: bytes | None = None
    digests: dict[str, str] = dataclasses.field(default_factory=dict)      # sections 1, 3: what reviews are bound to
    plan_files: dict[str, str] = dataclasses.field(default_factory=dict)   # sections 1, 2, 3, 5: what the seal binds


def _read_regular(path: Path) -> bytes:
    """Bytes of a regular file, never through a symlink."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(f"{path} is not a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            return handle.read()
    finally:
        os.close(descriptor)


def _fill(state_dir: Path, snap: Snapshot) -> None:
    handoff = planlane.prepared_handoff(state_dir, snap.plan_id)
    if not handoff.is_file():
        snap.missing = True
        return
    target = planlane.prepared_dir(snap.root, snap.plan_id)
    (target / "slices").mkdir(parents=True)
    try:
        raw = _read_regular(handoff)
        snap.handoff = raw.decode("utf-8")
        (target / "handoff.md").write_bytes(raw)
        slices = planlane.prepared_slices(state_dir, snap.plan_id)
        for spec in sorted(slices.glob("*")) if slices.is_dir() else []:
            if spec.is_file():
                data = _read_regular(spec)
                (target / "slices" / spec.name).write_bytes(data)
                snap.specs[spec.name] = data.decode("utf-8")
        base = planlane.base_path(state_dir, snap.plan_id)
        if base.is_file():
            snap.base_bytes = _read_regular(base)
            (target / "base.json").write_bytes(snap.base_bytes)
    except (OSError, UnicodeDecodeError) as exc:
        snap.unreadable.append(str(exc))
        return
    snap.digests = planlane.plan_digests(snap.root, snap.plan_id)
    snap.plan_files = planlane.plan_digests(snap.root, snap.plan_id, SEAL_SECTIONS)


@contextlib.contextmanager
def take_snapshot(state_dir: Path, plan_id: str) -> Iterator[Snapshot]:
    """Read each plan file once. A plan with unsafe paths (RC7) is not read at all."""
    with tempfile.TemporaryDirectory(prefix="masflow-seal-") as tmp:
        snap = Snapshot(plan_id, Path(tmp))
        snap.unsafe = planlane.unsafe_paths(state_dir, plan_id)
        if not snap.unsafe:
            _fill(state_dir, snap)
        yield snap


def _use(snap: Snapshot | None, state_dir: Path, plan_id: str) -> contextlib.AbstractContextManager[Snapshot]:
    return contextlib.nullcontext(snap) if snap is not None else take_snapshot(state_dir, plan_id)


# --------------------------------------------------------------------------- spec facts

def _load_specs(snap: Snapshot, projects: dict[str, Path]) -> dict[str, dict]:
    """`{slice id: {"project", "writes": [keys], "reads": [keys]}}` from the snapshot (invalid specs are skipped)."""
    loaded: dict[str, dict] = {}
    for name in sorted(snap.specs):
        match = SLICE_FILE.fullmatch(name)
        if match is None or not state.SLICE_ID.fullmatch(match.group(1)):
            continue
        spec = specs.parse(snap.specs[name])
        project = spec["project"]
        if project is None or spec["writes"] is None or spec["reads"] is None:
            continue
        loaded[match.group(1)] = {"project": project,
                                  "writes": [specs.key_of(project, entry, projects) for entry in spec["writes"]],
                                  "reads": [specs.key_of(project, entry, projects) for entry in spec["reads"]]}
    return loaded


def _used_projects(loaded: dict[str, dict]) -> list[str]:
    names = {item["project"] for item in loaded.values()}
    for item in loaded.values():
        names |= {key.partition(":")[0] for key in item["writes"] + item["reads"]}
    return sorted(names)


def _all_keys(loaded: dict[str, dict]) -> list[str]:
    return sorted({key for item in loaded.values() for key in item["writes"] + item["reads"]})


def _split_key(key: str) -> tuple[str, str]:
    project, _, path = key.partition(":")
    return project, path


# --------------------------------------------------------------------------- checks

def _section_problems(parts: dict[str, str]) -> list[str]:
    found: list[str] = []
    if not any(line.startswith("- ") for line in parts.get("2", "").splitlines()[1:]):
        found.append("section 2 has no pointer bullet ('- ...')")
    lines = parts.get("5", "").splitlines()
    heading = next((index for index, line in enumerate(lines) if line.strip() == CONTROLS_HEADING), None)
    if heading is None:
        found.append(f"section 5 has no '{CONTROLS_HEADING}' heading")
    else:
        bullets = []
        for line in lines[heading + 1:]:
            if line.startswith("#"):
                break
            if line.startswith("- "):
                bullets.append(line)
        if not bullets:
            found.append(f"'{CONTROLS_HEADING}' has no bullet")
    return found


def _verdict_problems(snap: Snapshot, log: str, events: list[dict], plan_id: str) -> list[str]:
    found: list[str] = []
    for agent, mode in VERDICTS:
        label = f"{agent}:{mode}"
        line_form = re.compile(rf"^- \d{{4}}-\d{{2}}-\d{{2}} {re.escape(label)} ([a-z_]+) — ", re.M)
        logged = line_form.findall(log)
        if not logged:
            found.append(f"{label}: no verdict line in section 4")
            continue
        if logged[-1] not in GOOD_VERDICTS:
            found.append(f"{label}: last verdict line is '{logged[-1]}', expected success or warnings")
            continue
        recorded = [event for event in events if isinstance(event, dict) and event.get("plan") == plan_id
                    and event.get("agent") == agent and event.get("mode") == mode]
        if not recorded:
            found.append(f"{label}: no event for the logged verdict")
            continue
        last = recorded[-1]
        if last.get("status") != logged[-1]:
            found.append(f"{label}: last event status is {last.get('status')!r}, the log says '{logged[-1]}'")
            continue
        bound = last.get("digests")
        if not isinstance(bound, dict):
            found.append(f"{label}: the verdict event has no digests")
            continue
        differing = sorted(key for key in set(bound) | set(snap.digests) if bound.get(key) != snap.digests.get(key))
        if differing:
            found.append(f"{label}: plan changed since the verdict ({', '.join(differing)} differ)")
    return found


def _aware_datetime(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return False
    return moment.tzinfo is not None and moment.utcoffset() is not None


def _base_record(snap: Snapshot, plan_id: str, projects: dict[str, Path], used: list[str],
                 events: list[dict]) -> tuple[dict | None, list[str]]:
    """base.json validated as untrusted input (RC16). Nothing here touches git."""
    if snap.base_bytes is None:
        return None, ["base.json is missing"]
    try:
        record = json.loads(snap.base_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, ["base.json is not valid JSON"]
    if not isinstance(record, dict):
        return None, ["base.json is not an object"]
    found: list[str] = []
    version = record.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != 1:
        found.append(f"base.json version must be 1, got {version!r}")
    if record.get("plan") != plan_id:
        found.append(f"base.json plan is {record.get('plan')!r}, expected {plan_id!r}")
    if not _aware_datetime(record.get("recorded_at")):
        found.append(f"base.json recorded_at {record.get('recorded_at')!r} is not an aware ISO datetime")
    bases = record.get("bases")
    if not isinstance(bases, dict):
        return None, found + ["base.json bases is not an object"]
    for name, sha in bases.items():
        if not isinstance(name, str) or name not in projects:
            found.append(f"base.json names an unconfigured project {name!r}")
        if not isinstance(sha, str) or SHA1.fullmatch(sha) is None:
            found.append(f"base.json base of {name!r} is not a 40 hex sha")
    found += [f"base.json has no base for project '{name}'" for name in used if name not in bases]
    named = [event for event in events if isinstance(event, dict) and event.get("mode") == "plan_base"
             and isinstance(event.get("plans"), list) and plan_id in event["plans"]]
    if not named:
        found.append("no plan_base event names this plan")
    elif named[-1].get("bases") != bases:
        found.append("base.json shas differ from the last plan_base event of this plan")
    return (record if not found else None), found


def _worktree_problems(state_dir: Path, projects: dict[str, Path], main: str,
                       used: list[str]) -> tuple[dict[str, str], list[str]]:
    """The seal base of every used project: `.main/<project>` must be at the local record of origin/<main>."""
    found: list[str] = []
    seal: dict[str, str] = {}
    if not planbase.valid_main(main):
        return seal, [f"invalid main branch {main!r}"]
    for name in used:
        if not planlane.valid_id(name):
            found.append(f"invalid project name {name!r}")
            continue
        worktree = planlane.main_dir(state_dir, name)
        if worktree.parent.is_symlink() or worktree.is_symlink() or not (worktree / ".git").exists():
            found.append(f"{worktree} is not a planning worktree: run plan-base")
            continue
        head = planbase.worktree_sha(worktree)
        origin = planbase.origin_sha(projects[name], main)
        if origin is None:
            found.append(f"{name}: origin/{main} is not recorded locally")
        elif head != origin:
            found.append(f"{name}: planning worktree is at {head}, origin/{main} is {origin}: run plan-base")
        else:
            seal[name] = origin
    return seal, found


def _hash(projects: dict[str, Path], commits: dict[str, str], key: str) -> str:
    project, path = _split_key(key)
    return blob_sha256(projects[project], commits[project], path)


def _file_problems(projects: dict[str, Path], planning: dict[str, str], seal: dict[str, str],
                   loaded: dict[str, dict]) -> list[str]:
    found: list[str] = []
    at_seal: dict[str, str] = {}
    for key in _all_keys(loaded):
        try:
            at_seal[key] = _hash(projects, seal, key)
            at_plan = _hash(projects, planning, key)
        except ValueError as exc:
            found.append(f"{key}: {exc}")
            continue
        if at_plan != at_seal[key]:
            found.append(f"{key}: changed since the planning base")
    written: set[str] = set()
    for slice_id in loaded:  # §3 order is the spec order of the sorted ids; checked against the table by the caller
        written |= set(loaded[slice_id]["writes"])
        for key in loaded[slice_id]["reads"]:
            if at_seal.get(key) == "absent" and key not in written:
                found.append(f"slice {slice_id} reads {key} which is absent at the base and written by no earlier slice")
    return found


def _ordered(loaded: dict[str, dict], order: list[str]) -> dict[str, dict]:
    ranked = [slice_id for slice_id in order if slice_id in loaded]
    return {slice_id: loaded[slice_id] for slice_id in ranked + sorted(set(loaded) - set(ranked))}


def seal_problems(state_dir: Path, plan_id: str, projects: dict[str, Path], main: str, handoff_keys: list[str],
                  config: dict, events: list[dict], snap: Snapshot | None = None,
                  content_only: bool = False) -> list[str]:
    """Every reason `plan-seal` refuses (empty = sealable). `projects` = configured name -> resolved root.

    `content_only` stops right after the plan and base record checks: no worktree check, no file comparison, no git."""
    if not planlane.valid_id(plan_id):
        return [f"invalid plan id {plan_id!r}"]
    with _use(snap, state_dir, plan_id) as shot:
        if shot.unsafe:
            return [f"unsafe path {path}" for path in shot.unsafe]
        if shot.missing:
            return [f"no prepared handoff for {plan_id}"]
        if shot.unreadable:
            return [f"plan file unreadable: {reason}" for reason in shot.unreadable]
        seal_config = {**config, "projects": [{"name": name, "path": str(path)} for name, path in projects.items()]}
        found = planlane.problems(shot.root, seal_config, handoff_keys, Path("/"))
        meta, body = state.split_front_matter(shot.handoff)
        parts = state.sections(body)
        if meta.get("track") is None:
            found.append("track is null: set it before sealing")
        loaded = _load_specs(shot, projects)
        found += [f"{name}: slice id is invalid" for name in sorted(shot.specs)
                  if SLICE_FILE.fullmatch(name) and not state.SLICE_ID.fullmatch(SLICE_FILE.fullmatch(name).group(1))]
        rows = [str(row.get("#", "")).strip() for row in state.slice_rows(parts.get("3", ""))]
        found += [f"slice {number} is in the section 3 table but has no spec" for number in rows if number not in loaded]
        found += [f"slice {number} has a spec but no row in the section 3 table" for number in sorted(loaded)
                  if number not in rows]
        found += _section_problems(parts)
        found += _verdict_problems(shot, parts.get("4", ""), events, plan_id)
        used = _used_projects(loaded)
        record, base_found = _base_record(shot, plan_id, projects, used, events)
        found += base_found
        if found or record is None or content_only:
            return found
        seal, worktree_found = _worktree_problems(state_dir, projects, main, used)
        if worktree_found:
            return worktree_found
        planning = {name: record["bases"][name] for name in used}
        return _file_problems(projects, planning, seal, _ordered(loaded, rows))


# --------------------------------------------------------------------------- fingerprint

def card_digest(state_dir: Path, card_id: str) -> str:
    """The sha256 of the card `card_id`, or `"missing"` / `"unreadable"`. No lock, nothing is created.

    Migrated board: the bytes of the card file. Unmigrated: the card's own block of `board.md` (its column and
    lines), found by the one board parser, `hygiene.parse_board`. A migration changes the digest."""
    import boardview
    import hygiene
    from cardstore import CardError, CardStore
    try:
        if boardview.is_active(state_dir):
            path = CardStore(Path(state_dir) / boardview.CARDS_DIR).find(card_id)
            if path is None:
                return "missing"
            return hashlib.sha256(_read_regular(path)).hexdigest()
        text = _read_regular(Path(state_dir) / boardview.BOARD_NAME).decode("utf-8")
        found = [card for card in hygiene.parse_board(text) if card_id in card.ids]
    except (CardError, hygiene.HygieneError, UnicodeDecodeError, OSError):
        return "unreadable"
    if not found:
        return "missing"
    if len(found) > 1:
        return "unreadable"
    block = json.dumps([found[0].column, found[0].text.split("\n")], ensure_ascii=True)
    return hashlib.sha256(block.encode("ascii")).hexdigest()


def build_fingerprint(state_dir: Path, plan_id: str, projects: dict[str, Path], main: str, now: str,
                      snap: Snapshot | None = None) -> dict:
    """The fingerprint of a plan that passed `seal_problems`. Raises ValueError when the objects cannot be read."""
    with _use(snap, state_dir, plan_id) as shot:
        if shot.base_bytes is None or shot.unreadable or shot.missing or shot.unsafe:
            raise ValueError(f"plan {plan_id} cannot be fingerprinted: its files are not readable")
        record = json.loads(shot.base_bytes.decode("utf-8"))
        loaded = _load_specs(shot, projects)
        used = _used_projects(loaded)
        seal: dict[str, str] = {}
        for name in used:
            origin = planbase.origin_sha(projects[name], main) if planlane.valid_id(name) and planbase.valid_main(main) else None
            if origin is None:
                raise ValueError(f"origin/{main} of {name} is not recorded locally")
            seal[name] = origin
        files = {key: _hash(projects, seal, key) for key in _all_keys(loaded)}
        card = card_digest(state_dir, plan_id)
        if card in ("missing", "unreadable"):
            raise ValueError(f"the card {plan_id} is {card}: the plan cannot be sealed without its card")
        return {"version": 2, "plan": plan_id, "sealed_at": now, "card": card,
                "planning_bases": {name: record["bases"][name] for name in used},
                "bases": seal, "files": files, "slices": loaded, "plan_files": dict(shot.plan_files)}


def fingerprint_text(data: dict) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=True) + "\n"


# --------------------------------------------------------------------------- public names for the sealed-plan reader

read_regular = _read_regular
load_specs = _load_specs
used_projects = _used_projects
all_keys = _all_keys
base_record = _base_record
aware_datetime = _aware_datetime
