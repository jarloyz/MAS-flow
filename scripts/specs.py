"""
MAS-Flow slice spec front matter: `project`, `writes`, `reads` — parsing and validation.

The spec text is untrusted: paths are compared as strings; nothing here opens a path or builds a command.
Block `- item` lists are not understood by `state.split_front_matter`, so they count as a missing key.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

import hygiene
import state

KEYS = ("project", "writes", "reads")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")
_FORBIDDEN_TEXT = ("…", "...", "*", "?", "[", "]", "{", "}", "<", ">", "\\", ",")


def parse(text: str) -> dict:
    """`{"project", "writes", "reads"}` of one spec; a missing or wrongly typed key is None."""
    meta, _ = state.split_front_matter(text)
    project = meta.get("project")
    result: dict = {"project": project if isinstance(project, str) else None}
    for key in ("writes", "reads"):
        value = meta.get(key)
        result[key] = value if isinstance(value, list) and all(isinstance(item, str) for item in value) else None
    return result


def path_problem(entry: str) -> str | None:
    """Why one entry (a repo-relative POSIX file path) is refused, or None."""
    if not isinstance(entry, str) or entry == "":
        return "is empty"
    if entry[0] in "/~-" or entry.startswith("./"):
        return "must be a repo-relative path (no leading '/', '~', '-' or './')"
    for char in entry:
        if ord(char) < 0x20 or ord(char) == 0x7F or char.isspace():
            return "contains whitespace or a control character"
    for token in _FORBIDDEN_TEXT:
        if token in entry:
            return f"contains {token!r} (abbreviation, glob or unsafe character)"
    segments = entry.split("/")
    if any(segment in (".", "..") for segment in segments):
        return "contains a '.' or '..' segment"
    if "" in segments:
        return "contains an empty segment or a trailing '/'"
    return None


def _split(entry: str, projects: Iterable[str] | None) -> tuple[str | None, str]:
    head, sep, tail = entry.partition(":")
    if sep and (head in projects if projects is not None else _NAME.fullmatch(head) is not None):
        return head, tail
    return None, entry


def key_of(project: str, entry: str, projects: Iterable[str] | None = None) -> str:
    """Canonical `<project>:<path>`; an entry `other:path` keeps its project (`projects` = configured names)."""
    owner, path = _split(entry, projects)
    return f"{owner or project}:{path}"


def _duplicated_keys(text: str) -> list[str]:
    if not text.startswith("---\n") or text.find("\n---\n", 4) == -1:
        return []
    seen: dict[str, int] = {}
    for line in text[4:text.find("\n---\n", 4)].splitlines():
        if line.strip() and not line.lstrip().startswith("#") and ":" in line:
            key = line.split(":", 1)[0].strip()
            seen[key] = seen.get(key, 0) + 1
    return [key for key in KEYS if seen.get(key, 0) > 1]


def _entry_problems(project: str | None, key: str, entries: list[str], projects: dict[str, Path]) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        owner, path = _split(entry, projects)
        canonical = key_of(project or "", entry, projects)
        reason = path_problem(path)
        if owner is None and ":" in entry and _NAME.fullmatch(entry.partition(":")[0]) and reason is None:
            reason = f"names an unknown project {entry.partition(':')[0]!r}"
        if reason:
            found.append(f"{key} entry {entry!r} {reason}")
        if canonical in seen:
            found.append(f"{key} entry {entry!r} is duplicated")
        seen.add(canonical)
    return found


def _unsafe_block_paths(text: str) -> list[str]:
    """Backticked absolute paths of the Create/modify block that `hygiene.spec_paths` drops (`..` segment, control char)."""
    scope = text
    start = text.find(hygiene._SPEC_MARKER)
    if start >= 0:
        scope = text[start + len(hygiene._SPEC_MARKER):]
        following = hygiene._NEXT_TOP_BULLET.search(scope)
        if following:
            scope = scope[:following.start()]
    return [raw for raw in hygiene._BACKTICKED_PATH.findall(scope)
            if ".." in raw.split("/") or any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw)]


def _block_keys(text: str, projects: dict[str, Path]) -> tuple[set[str], list[str]]:
    """Keys `<project>:<relative path>` of the Create/modify block, and the paths outside every root (RC9)."""
    roots = sorted(((str(root), name) for name, root in projects.items()), key=lambda item: -len(item[0]))
    keys: set[str] = set()
    outside: list[str] = _unsafe_block_paths(text)
    for path in hygiene.spec_paths(text):
        for root, name in roots:
            prefix = root.rstrip("/") + "/"
            if path.startswith(prefix) and len(path) > len(prefix):
                keys.add(f"{name}:{path[len(prefix):]}")
                break
        else:
            outside.append(path)
    return keys, outside


def problems(text: str, projects: dict[str, Path]) -> list[str]:
    """Every reason one spec is refused (`projects` = configured project name -> resolved root)."""
    found = [f"front matter key '{key}' is duplicated" for key in _duplicated_keys(text)]
    spec = parse(text)
    project, writes, reads = spec["project"], spec["writes"], spec["reads"]
    if project is None or project not in projects:
        found.append(f"project {project!r} is not a configured project")
    if not writes:
        found.append("writes must be a non-empty inline list")
    if reads is None:
        found.append("reads must be an inline list (may be empty)")
    found += _entry_problems(project, "writes", writes or [], projects)
    found += _entry_problems(project, "reads", reads or [], projects)
    if hygiene._SPEC_MARKER not in text:
        found.append("spec has no '**Create/modify:**' block")
    block, outside = _block_keys(text, projects)
    found += [f"Create/modify path {path!r} is outside every configured project root" for path in sorted(set(outside))]
    if project in projects and writes:
        declared = {key_of(project, entry, projects) for entry in writes}
        found += [f"Create/modify path {key!r} is not in writes" for key in sorted(block - declared)]
        found += [f"writes entry {key!r} is not in the Create/modify block" for key in sorted(declared - block)]
    if writes and reads:
        project_name = project or ""
        read_keys = {key_of(project_name, entry, projects) for entry in reads}
        found += [f"entry {entry!r} is in both writes and reads" for entry in writes
                  if key_of(project_name, entry, projects) in read_keys]
    return found


def load(slices_dir: Path) -> dict[str, dict]:
    """`{slice id: {"project", "writes": [keys], "reads": [keys]}}` for every `slice-<id>.md`."""
    loaded: dict[str, dict] = {}
    for path in sorted(slices_dir.glob("slice-*.md")):
        slice_id = path.name[len("slice-"):-len(".md")]
        if not state.SLICE_ID.fullmatch(slice_id):
            raise ValueError(f"{path}: invalid slice id {slice_id!r}")
        spec = parse(path.read_text(encoding="utf-8"))
        if spec["project"] is None or spec["writes"] is None or spec["reads"] is None:
            raise ValueError(f"{path}: front matter needs project, writes and reads")
        loaded[slice_id] = {"project": spec["project"],
                            "writes": [key_of(spec["project"], entry) for entry in spec["writes"]],
                            "reads": [key_of(spec["project"], entry) for entry in spec["reads"]]}
    return loaded


def _has_keys(text: str) -> bool:
    meta, _ = state.split_front_matter(text)
    return any(key in meta for key in KEYS)


def check_problems(state_dir: Path, config: dict, root: Path) -> list[str]:
    """Problems of the prepared specs (always) and of the live specs that declare any of the three keys."""
    projects = {project["name"]: (root / project.get("path", ".")).resolve()
                for project in config.get("projects", [])
                if isinstance(project, dict) and isinstance(project.get("name"), str)}
    found: list[str] = []
    candidates = []
    if not (state_dir / "prepared").is_symlink():  # planlane.problems reports it; nothing is read through it
        candidates = [(path, True) for path in sorted(state_dir.glob("prepared/*/slices/slice-*.md"))]
    candidates += [(path, False) for path in sorted(state_dir.glob("slices/slice-*.md"))]
    for path, prepared in candidates:
        label = path.relative_to(state_dir).as_posix()
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            found.append(f"{label}: cannot read ({exc})")
            continue
        if prepared or _has_keys(text):
            found += [f"{label}: {problem}" for problem in problems(text, projects)]
    return found
