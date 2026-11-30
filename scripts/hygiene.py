"""Board hygiene: parse `board.md` into cards, lint the open ones and detect leftovers.

Board functions are pure over text. The filesystem and git detectors are read-only: git runs as an
argv list (no shell) through `git_lines`, never writes, and never receives text taken from a spec.
Standard library only; never imports `masflow`.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path

RULES = (
    "no_track", "closure_marker", "blocked_incomplete", "duplicate_id",
    "parked_orphan", "unmerged_branch", "uncommitted_slice",
)
KNOWN_COLUMNS = ("In Progress", "Blocked", "Ready", "Inbox", "Done")

_CARD_START = re.compile(r"^\s*- (~~)?\[")
_CLOSURE = re.compile(
    r"\b(resolved|absorbed|duplicate|resuelt[oa]|absorbid[oa]|duplicad[oa])\b", re.IGNORECASE
)
_BOLD_LABEL = re.compile(r"^\*\*[^*\n]*:\*\*\s*")
_FIELD = re.compile(r"^([a-z_]+):[ \t]*(.*)$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_SEPARATOR = " · "
SPEC_GLOBS = ("archive/*/slices/slice-*.md", "parked/*/slice-*.md", "parked/*/slices/slice-*.md")
_PARKED_PREFIX = "handoff.parked-"
_SPEC_MARKER = "**Create/modify:**"
_BACKTICKED_PATH = re.compile(r"`(/[^`\n]*)`")
_NEXT_TOP_BULLET = re.compile(r"^- \*\*", re.MULTILINE)
_GIT_TIMEOUT = 60


class HygieneError(RuntimeError):
    """The board cannot be evaluated; the message is the cause."""


@dataclass(frozen=True)
class Card:
    raw_id: str
    ids: tuple[str, ...]
    column: str
    line: int
    text: str
    struck: bool

    @property
    def is_open(self) -> bool:
        return self.column != "Done"


@dataclass(frozen=True)
class Finding:
    rule: str
    id: str
    detail: str = ""


def _ends_card(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped == "---" or line.startswith("#"):
        return True
    return len(stripped) > 1 and stripped.startswith("_") and stripped.endswith("_")


def _make_card(raw_id: str, struck: bool, column: str, line: int, lines: list[str]) -> Card:
    ids = tuple(part.strip() for part in raw_id.split("+") if part.strip())
    return Card(raw_id, ids, column, line, "\n".join(lines), struck)


def parse_board(text: str) -> list[Card]:
    cards: list[Card] = []
    column: str | None = None
    saw_known = False
    current: tuple[str, bool, str, int, list[str]] | None = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            cards.append(_make_card(*current))
            current = None

    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("## "):
            flush()
            column = line[3:].strip()
            saw_known = saw_known or column in KNOWN_COLUMNS
            continue
        start = _CARD_START.match(line)
        if start:
            struck = start.group(1) is not None
            rest = line[start.end():]
            closing = rest.find("]")
            if closing >= 0:
                raw_id = rest[:closing].strip()
                if raw_id and (struck or raw_id not in ("x", "X")):
                    flush()
                    if column is None:
                        raise HygieneError(f"line {number}: card before any '## ' column heading")
                    current = (raw_id, struck, column, number, [line])
                    continue
        if _ends_card(line):
            flush()
        elif current is not None:
            current[4].append(line)
    flush()
    if not saw_known:
        raise HygieneError("board has no known column heading (" + ", ".join(KNOWN_COLUMNS) + ")")
    return cards


def _fields(card: Card) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for index, line in enumerate(card.text.split("\n")):
        segments = line.split(_SEPARATOR)
        for position, segment in enumerate(segments):
            if index == 0 and position == 0:
                continue
            if position == 0:
                segment = segment.lstrip()
                if segment.startswith("- "):
                    segment = segment[2:].lstrip()
            segment = _BOLD_LABEL.sub("", segment.lstrip())
            match = _FIELD.match(segment)
            if match:
                found.append((match.group(1), match.group(2).strip()))
    return found


def _field(card: Card, name: str) -> str | None:
    for key, value in _fields(card):
        if key == name:
            return value
    return None


def track_of(card: Card) -> str | None:
    return _field(card, "track")


def has_capability(card: Card) -> bool:
    value = _field(card, "cap")
    return bool(value) and value != "?"


def open_ids(cards: list[Card]) -> set[str]:
    return {card_id for card in cards if card.is_open for card_id in card.ids}


def _ids_of(card: Card) -> tuple[str, ...]:
    return card.ids or (card.raw_id,)


def _missing_blocked_fields(card: Card) -> list[str]:
    missing = []
    if not _field(card, "owner"):
        missing.append("owner")
    if not _field(card, "next"):
        missing.append("next")
    review = (_field(card, "review") or "")[:10]
    try:
        if not _ISO_DATE.match(review):
            raise ValueError(review)
        date.fromisoformat(review)
    except ValueError:
        missing.append("review")
    return missing


def lint_board(cards: list[Card]) -> list[Finding]:
    findings: list[Finding] = []
    for card in cards:
        if not card.is_open:
            continue
        ids = _ids_of(card)
        track = track_of(card)
        if track is None or track == "" or track == "?":
            findings.extend(Finding("no_track", card_id) for card_id in ids)
        closure = "struck-through id" if card.struck else None
        if closure is None:
            match = _CLOSURE.search(card.text)
            closure = match.group(1).lower() if match else None
        if closure is not None:
            findings.extend(Finding("closure_marker", card_id, closure) for card_id in ids)
        if card.column == "Blocked":
            missing = _missing_blocked_fields(card)
            if missing:
                detail = "missing: " + ", ".join(missing)
                findings.extend(Finding("blocked_incomplete", card_id, detail) for card_id in ids)
    lines_by_id: dict[str, list[int]] = {}
    for card in cards:
        for card_id in dict.fromkeys(_ids_of(card)):
            lines_by_id.setdefault(card_id, []).append(card.line)
    for card_id, lines in lines_by_id.items():
        if len(lines) > 1:
            findings.append(Finding("duplicate_id", card_id, "lines " + ", ".join(str(n) for n in lines)))
    findings.sort(key=lambda f: (RULES.index(f.rule), f.id))
    return findings


# --------------------------------------------------------------------------- filesystem and git

def parked_orphans(state_dir: Path, open_card_ids: set[str]) -> list[Finding]:
    """`handoff.parked-<ID>.md` files whose <ID> is not an open card."""
    findings: list[Finding] = []
    for path in sorted(state_dir.glob(_PARKED_PREFIX + "*.md")):
        if not path.is_file():
            continue
        card_id = path.name[len(_PARKED_PREFIX):-len(".md")]
        if card_id not in open_card_ids:
            findings.append(Finding("parked_orphan", card_id or path.name, path.name))
    return findings


def require_safe(kind: str, value: str) -> str:
    """Reject a value that could be read as a git option or that holds NUL / control characters."""
    if not value:
        raise HygieneError(f"invalid {kind}: empty")
    if value.startswith("-"):
        raise HygieneError(f"invalid {kind} {value!r}: must not start with '-'")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise HygieneError(f"invalid {kind} {value!r}: holds a NUL or control character")
    return value


def git_lines(repo: Path, *args: str, nul: bool = False) -> list[str]:
    """Run a read-only git command (argv, no shell) and return its non-empty output entries."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    command = ["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args]
    try:
        proc = subprocess.run(
            command, capture_output=True, check=False, env=env, timeout=_GIT_TIMEOUT
        )
        output = proc.stdout.decode("utf-8", errors="strict")
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
    except subprocess.TimeoutExpired as exc:
        raise HygieneError(f"git {' '.join(args)} timed out in {repo}") from exc
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise HygieneError(f"git {' '.join(args)} could not run in {repo}: {exc}") from exc
    if proc.returncode != 0:
        raise HygieneError(f"git {' '.join(args)} failed in {repo}: {stderr or proc.returncode}")
    return [entry for entry in output.split("\0" if nul else "\n") if entry]


def repo_root(path: Path) -> Path:
    lines = git_lines(path, "rev-parse", "--show-toplevel")
    if len(lines) != 1:
        raise HygieneError(f"cannot resolve the repository root of {path}")
    return Path(lines[0])


def _checked_projects(projects: list[tuple[str, Path]]) -> None:
    for name, path in projects:
        require_safe("project name", name)
        require_safe("project path", str(path))


def _distinct_roots(projects: list[tuple[str, Path]]) -> list[tuple[str, Path]]:
    """(first project name, repository root) once per repository."""
    seen: set[Path] = set()
    roots: list[tuple[str, Path]] = []
    for name, path in projects:
        root = repo_root(path)
        if root not in seen:
            seen.add(root)
            roots.append((name, root))
    return roots


def _unmerged(projects: list[tuple[str, Path]], prefix: str, main: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name, root in _distinct_roots(projects):
        try:
            git_lines(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{main}")
        except HygieneError as exc:
            raise HygieneError(f"branch '{main}' not found in {name}: {exc}") from exc
        branches = git_lines(
            root, "for-each-ref", "--format=%(refname:strip=2)",
            f"--no-merged=refs/heads/{main}", "refs/heads/",
        )
        found.extend((name, branch) for branch in branches if branch.startswith(prefix))
    return found


def unmerged_branches(
    projects: list[tuple[str, Path]], prefix: str, main: str, skip_story: str | None = None
) -> list[Finding]:
    require_safe("branch prefix", prefix)
    require_safe("main branch", main)
    if skip_story is not None:
        require_safe("story", skip_story)
    _checked_projects(projects)
    skipped = None if skip_story is None else prefix + skip_story
    return [
        Finding("unmerged_branch", f"{name}:{branch}", f"not merged into {main}")
        for name, branch in _unmerged(projects, prefix, main)
        if branch != skipped
    ]


def spec_paths(spec_text: str) -> list[str]:
    """Normalised absolute paths in backticks; spec text is untrusted, so paths are only compared as strings."""
    start = spec_text.find(_SPEC_MARKER)
    scope = spec_text
    if start >= 0:
        scope = spec_text[start + len(_SPEC_MARKER):]
        following = _NEXT_TOP_BULLET.search(scope)
        if following:
            scope = scope[:following.start()]
    paths: list[str] = []
    for raw in _BACKTICKED_PATH.findall(scope):
        if ".." in raw.split("/") or any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw):
            continue
        paths.append(os.path.normpath(raw))
    return paths


def _read_spec(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise HygieneError(f"cannot read slice spec {path}: {exc}") from exc


def story_spec_paths(state_dir: Path, skip_story: str | None) -> dict[str, set[str]]:
    """Paths named by archived and parked slice specs, by story (the directory name)."""
    by_story: dict[str, set[str]] = {}
    for pattern in SPEC_GLOBS:
        for path in sorted(state_dir.glob(pattern)):
            if not path.is_file():
                continue
            story = path.relative_to(state_dir).parts[1]
            if story == skip_story:
                continue
            by_story.setdefault(story, set()).update(spec_paths(_read_spec(path)))
    return by_story


def dirty_files(root: Path) -> set[str]:
    """Absolute normalised paths of unstaged, staged and untracked files of the repository at `root`."""
    names: set[str] = set()
    for args in (
        ("diff", "--name-only", "-z"),
        ("diff", "--name-only", "--cached", "-z"),
        ("ls-files", "--others", "--exclude-standard", "-z"),
    ):
        names.update(git_lines(root, *args, nul=True))
    return {os.path.normpath(os.path.join(str(root), name)) for name in names}


def uncommitted_slice_files(
    projects: list[tuple[str, Path]], paths_by_story: dict[str, set[str]]
) -> list[Finding]:
    _checked_projects(projects)
    stories_by_path: dict[str, list[str]] = {}
    for story, paths in sorted(paths_by_story.items()):
        for path in paths:
            stories_by_path.setdefault(path, []).append(story)
    findings: list[Finding] = []
    for name, root in _distinct_roots(projects):
        for path in sorted(dirty_files(root)):
            stories = stories_by_path.get(path)
            if stories:
                findings.append(
                    Finding("uncommitted_slice", f"{name}:{os.path.relpath(path, root)}", ", ".join(stories))
                )
    return findings


def story_leftovers(
    state_dir: Path,
    projects: list[tuple[str, Path]],
    prefix: str,
    main: str,
    story: str,
    cards: list[Card],
) -> list[Finding]:
    """What the story being closed leaves behind: its branch, its dirty slice files, follow-up cards, parked handoff."""
    require_safe("branch prefix", prefix)
    require_safe("main branch", main)
    require_safe("story", story)
    if story in (".", "..") or "/" in story or "\\" in story:
        raise HygieneError(f"invalid story {story!r}: must be a plain name")
    _checked_projects(projects)
    findings: list[Finding] = []
    branch = prefix + story
    findings.extend(
        Finding("leftover_branch", f"{name}:{found}", f"not merged into {main}")
        for name, found in _unmerged(projects, prefix, main)
        if found == branch
    )
    named: set[str] = set()
    for spec in sorted((state_dir / "slices").glob("slice-*.md")):
        if spec.is_file():
            named.update(spec_paths(_read_spec(spec)))
    for name, root in _distinct_roots(projects):
        for path in sorted(dirty_files(root) & named):
            findings.append(
                Finding("leftover_slice_file", f"{name}:{os.path.relpath(path, root)}", story)
            )
    tag = re.compile(r"\b(?i:from|after)\s+" + re.escape(story) + r"(?![\w-])")
    for card in cards:
        if not card.is_open or not tag.search(card.text):
            continue
        track = track_of(card)
        missing = [] if has_capability(card) else ["cap"]
        if track is None or track in ("", "?"):
            missing.append("track")
        if missing:
            detail = "missing: " + ", ".join(missing)
            findings.extend(Finding("leftover_card", card_id, detail) for card_id in _ids_of(card))
    parked = state_dir / f"{_PARKED_PREFIX}{story}.md"
    if parked.is_file():
        findings.append(Finding("leftover_parked", story, parked.name))
    return findings
