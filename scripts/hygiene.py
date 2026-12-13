"""Board hygiene: parse `board.md` into cards, lint the open ones and detect leftovers.

Board functions are pure over text. The filesystem and git detectors are read-only: git runs as an
argv list (no shell) through `git_lines`, never writes, and never receives text taken from a spec.
Standard library only; never imports `masflow`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import state

RULES = (
    "no_track", "closure_marker", "blocked_incomplete", "duplicate_id",
    "parked_orphan", "unmerged_branch", "uncommitted_slice", "board_text_loss",
)
KNOWN_COLUMNS = ("In Progress", "Blocked", "Ready", "Inbox", "Done")

_CARD_START = re.compile(r"^\s*- (~~)?\[")
_CLOSURE = re.compile(
    r"\b(resolved|absorbed|duplicate|resuelt[oa]|absorbid[oa]|duplicad[oa])\b", re.IGNORECASE
)
_BOLD_LABEL = re.compile(r"^\*\*[^*\n]*:\*\*\s*")
_FIELD = re.compile(r"^([a-z_]+):[ \t]*(.*)$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_PRIORITY = re.compile(r"\*\*\((P\d)\)\*\*")
_SEPARATOR = " · "
SPEC_GLOBS = ("archive/*/slices/slice-*.md", "parked/*/slice-*.md", "parked/*/slices/slice-*.md")
_PARKED_PREFIX = "handoff.parked-"
_SPEC_MARKER = "**Create/modify:**"
_CODE_SPAN = re.compile(r"`([^`\n]*)`")
_NEXT_TOP_BULLET = re.compile(r"^- \*\*", re.MULTILINE)
_GIT_TIMEOUT = 60
BASELINE_NAME = "hygiene_baseline.json"
BOARD_RULES = ("no_track", "closure_marker", "blocked_incomplete", "duplicate_id")
_BASELINE_KEYS = {"version", "accepted_at", "reason", "rules", "projects", "findings"}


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

    @property
    def owner(self) -> str | None:
        return _field(self, "owner")

    @property
    def next_action(self) -> str | None:
        return _field(self, "next")

    @property
    def review(self) -> str | None:
        return _field(self, "review")

    @property
    def review_date(self) -> date | None:
        prefix = (self.review or "")[:10]
        if not _ISO_DATE.match(prefix):
            return None
        try:
            return date.fromisoformat(prefix)
        except ValueError:
            return None

    @property
    def priority(self) -> str | None:
        match = _PRIORITY.search(self.text.split("\n", 1)[0])
        return match.group(1) if match else None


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

def _parked_files(state_dir: Path) -> list[tuple[str, str]]:
    """(id, file name) of every `handoff.parked-<ID>.md` file in the state dir."""
    return [
        (path.name[len(_PARKED_PREFIX):-len(".md")], path.name)
        for path in sorted(state_dir.glob(_PARKED_PREFIX + "*.md"))
        if path.is_file()
    ]


def properly_parked_ids(state_dir: Path, open_card_ids: set[str]) -> set[str]:
    """Ids with a `handoff.parked-<ID>.md` file AND an open card (absent from the board = not open)."""
    return {card_id for card_id, _ in _parked_files(state_dir) if card_id and card_id in open_card_ids}


def parked_orphans(state_dir: Path, open_card_ids: set[str]) -> list[Finding]:
    """`handoff.parked-<ID>.md` files whose <ID> is not properly parked."""
    parked = properly_parked_ids(state_dir, open_card_ids)
    return [
        Finding("parked_orphan", card_id or name, name)
        for card_id, name in _parked_files(state_dir)
        if card_id not in parked
    ]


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
    projects: list[tuple[str, Path]],
    prefix: str,
    main: str,
    skip_story: str | None = None,
    parked_ids: frozenset[str] | set[str] = frozenset(),
) -> list[Finding]:
    require_safe("branch prefix", prefix)
    require_safe("main branch", main)
    if skip_story is not None:
        require_safe("story", skip_story)
    for parked_id in parked_ids:
        require_safe("parked id", parked_id)
    _checked_projects(projects)
    skipped = {prefix + parked_id for parked_id in parked_ids}
    if skip_story is not None:
        skipped.add(prefix + skip_story)
    return [
        Finding("unmerged_branch", f"{name}:{branch}", f"not merged into {main}")
        for name, branch in _unmerged(projects, prefix, main)
        if branch not in skipped
    ]


def spec_scope(spec_text: str) -> str:
    """The Create/modify block of a slice spec (up to the next top bullet), or the whole text without the marker."""
    start = spec_text.find(_SPEC_MARKER)
    if start < 0:
        return spec_text
    scope = spec_text[start + len(_SPEC_MARKER):]
    following = _NEXT_TOP_BULLET.search(scope)
    return scope[:following.start()] if following else scope


def backticked_paths(text: str) -> list[str]:
    """Raw contents of the paired single-backtick spans of `text` that start with a slash, in order."""
    return [raw for raw in _CODE_SPAN.findall(text) if raw.startswith("/")]


def unsafe_spec_path(raw: str) -> bool:
    """True for a raw spec path with a `..` segment or a control character."""
    return ".." in raw.split("/") or any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw)


def spec_paths(spec_text: str) -> list[str]:
    """Normalised absolute paths in backticks; spec text is untrusted, so paths are only compared as strings."""
    return [os.path.normpath(raw) for raw in backticked_paths(spec_scope(spec_text)) if not unsafe_spec_path(raw)]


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


# --------------------------------------------------------------------------- rule switches

def config_problems(config: dict) -> list[str]:
    """Problems of `gates.hygiene`; an absent key means every rule is on."""
    gates = config.get("gates")
    if not isinstance(gates, dict) or "hygiene" not in gates:
        return []
    switches = gates["hygiene"]
    if not isinstance(switches, dict):
        return ["gates.hygiene must be an object of rule: true|false"]
    problems = []
    for key, value in switches.items():
        if key not in RULES:
            problems.append(f"gates.hygiene.{key}: unknown rule (known: {', '.join(RULES)})")
        elif not isinstance(value, bool):
            problems.append(f"gates.hygiene.{key}: must be true or false, got {value!r}")
    return problems


def enabled_rules(config: dict) -> dict[str, bool]:
    problems = config_problems(config)
    if problems:
        raise HygieneError("; ".join(problems))
    gates = config.get("gates")
    switches = gates.get("hygiene", {}) if isinstance(gates, dict) else {}
    return {rule: switches.get(rule, True) for rule in RULES}


# --------------------------------------------------------------------------- baseline

def _serialise(data: dict) -> str:
    payload = {
        **data,
        "rules": {rule: data["rules"][rule] for rule in sorted(data["rules"])},
        "projects": sorted(set(data["projects"])),
        "findings": {rule: sorted(set(data["findings"][rule])) for rule in sorted(data["findings"])},
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def write_baseline(
    state_dir: Path, data: dict, mode: str, agent: str, extra: dict | None = None
) -> str:
    """The ONLY writer of the baseline: atomic write plus one event carrying its digest. Takes no lock."""
    text = _serialise(data)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    state.write_atomic(state_dir / BASELINE_NAME, text)
    event = {
        "ts": state.now(), "story": None, "agent": agent, "mode": mode, "status": "success",
        "message": f"{mode}: {data.get('reason', '')}", "baseline_sha256": digest,
    }
    state.append_event(state_dir, {**(extra or {}), **event})
    return digest


def _malformed(why: str) -> HygieneError:
    return HygieneError(f"baseline {BASELINE_NAME} is malformed: {why}")


def _parse_baseline(data: object) -> dict:
    if not isinstance(data, dict) or set(data) != _BASELINE_KEYS:
        raise _malformed("expected an object with exactly " + ", ".join(sorted(_BASELINE_KEYS)))
    if type(data["version"]) is not int or data["version"] != 1:
        raise _malformed("unsupported version")
    if not isinstance(data["accepted_at"], str) or not isinstance(data["reason"], str):
        raise _malformed("accepted_at and reason must be strings")
    rules, projects, findings = data["rules"], data["projects"], data["findings"]
    if not isinstance(rules, dict) or any(
        rule not in RULES or not isinstance(value, bool) for rule, value in rules.items()
    ):
        raise _malformed("rules must map known rule names to true|false")
    if not isinstance(projects, list) or any(not isinstance(name, str) for name in projects):
        raise _malformed("projects must be a list of strings")
    if not isinstance(findings, dict):
        raise _malformed("findings must be an object")
    parsed: dict[str, set[str]] = {rule: set() for rule in RULES}
    for rule, ids in findings.items():
        if rule not in RULES:
            raise _malformed(f"findings holds an unknown rule {rule!r}")
        if not isinstance(ids, list) or any(not isinstance(card_id, str) for card_id in ids):
            raise _malformed(f"findings.{rule} must be a list of strings")
        parsed[rule] = set(ids)
    return {
        "version": 1, "accepted_at": data["accepted_at"], "reason": data["reason"],
        "rules": dict(rules), "projects": list(projects), "findings": parsed,
    }


class DigestOutOfWindow(HygieneError):
    """The bounded events read found no digest record and the file holds older lines it did not read."""


def load_baseline(state_dir: Path, events_max_bytes: int | None = None) -> dict:
    """Read the baseline; every defect (missing, unreadable, malformed, altered) is a HygieneError cause.

    `events_max_bytes` None reads the whole events file; a number reads only that many trailing bytes.
    """
    path = state_dir / BASELINE_NAME
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise HygieneError(f"cannot read baseline {path}: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise HygieneError(f"baseline {path} is not valid UTF-8: {exc}") from exc
    except ValueError as exc:
        raise HygieneError(f"baseline {path} is not valid JSON: {exc}") from exc
    parsed = _parse_baseline(data)
    truncated = False
    try:
        if events_max_bytes is None:
            events = state.read_events(state_dir)
        else:
            events, truncated = state.read_events_tail(state_dir, events_max_bytes)
    except (OSError, UnicodeDecodeError) as exc:
        raise HygieneError(f"cannot read events to verify the baseline digest: {exc}") from exc
    recorded = None
    for event in events:
        if isinstance(event, dict) and "baseline_sha256" in event:
            recorded = event["baseline_sha256"]
    if recorded is None and truncated:
        raise DigestOutOfWindow("baseline digest record is not in the bounded events window")
    if recorded is None:
        raise HygieneError("baseline has no digest record in events.jsonl: accept it again")
    if recorded != hashlib.sha256(raw).hexdigest():
        raise HygieneError("baseline sha256 does not match the last recorded digest: edited by hand? accept it again")
    return parsed


# --------------------------------------------------------------------------- board text loss

TEXT_LOSS_RULE = "board_text_loss"
SNAPSHOT_NAME = "board_snapshot.json"
CARD_ARCHIVE_DIR = "board_archive"
META_FIELDS = ("track", "cap", "owner", "next", "review")
NO_ID_KEY = "(no id)"
_SNAPSHOT_KEYS = {"version", "cards", "archive"}
_LIST_MARKER = re.compile(r"^[-*+]\s+")
_STRUCK_HEAD = re.compile(r"^~~(\[[^\]]*\])~~")
_CHECKBOX = re.compile(r"^\[[ xX]\](?:\s+|$)")
_BOLD_NAME = re.compile(r"^\*\*([^*\n]*):\*\*")
_UNSAFE_NAME_CHARS = re.compile(r"[^\w.+-]+", re.ASCII)
_ARCHIVE_NAME_MAX = 100


def card_key(raw_id: str) -> str:
    return " ".join(raw_id.split())


def card_archive_name(key: str) -> str:
    """File name for a card key: the key itself when it is already plain, else a sanitised prefix plus a digest."""
    safe = _UNSAFE_NAME_CHARS.sub("-", key).strip("-.")
    if safe == key and 1 <= len(safe) <= _ARCHIVE_NAME_MAX:
        return safe + ".md"
    digest = hashlib.sha256(key.encode("utf-8", errors="surrogatepass")).hexdigest()[:8]
    return (safe[:_ARCHIVE_NAME_MAX] or "card") + "-" + digest + ".md"


def card_archive_path(state_dir: Path, key: str) -> Path:
    return state_dir / CARD_ARCHIVE_DIR / card_archive_name(key)


def _is_meta_segment(segment: str) -> bool:
    field_match = _FIELD.match(segment)
    if field_match and field_match.group(1) in META_FIELDS:
        return True
    bold = _BOLD_NAME.match(segment)
    return bool(bold) and bold.group(1).strip().lower() in META_FIELDS


def text_units(text: str) -> frozenset[str]:
    """Whitespace-normalised pieces of text a card carries, minus markers and metadata fields."""
    units: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        line = _LIST_MARKER.sub("", line, count=1)
        struck = _STRUCK_HEAD.match(line)
        if struck:
            line = struck.group(1) + line[struck.end():]
        line = _CHECKBOX.sub("", line, count=1)
        for segment in line.split("·"):
            segment = " ".join(segment.split())
            if segment and not _is_meta_segment(segment):
                units.add(segment)
    return frozenset(units)


def board_texts(board_text: str) -> dict[str, list[str]]:
    """Card key -> raw texts in board order; un-indented lines inside a card belong to `NO_ID_KEY`."""
    texts: dict[str, list[str]] = {}
    for card in parse_board(board_text):
        lines = card.text.split("\n")
        groups: list[tuple[str, list[str]]] = [(card_key(card.raw_id), [lines[0]])]
        for line in lines[1:]:
            if line[:1].isspace():
                groups[-1][1].append(line)
            else:
                groups.append((NO_ID_KEY, [line]))
        for key, group in groups:
            texts.setdefault(key, []).append("\n".join(group))
    return texts


def archive_units(state_dir: Path) -> dict[str, list[str]]:
    directory = state_dir / CARD_ARCHIVE_DIR
    if directory.is_symlink():
        raise HygieneError(f"card archive {directory} is a symlink")
    if not directory.exists():
        return {}
    units: dict[str, list[str]] = {}
    try:
        entries = sorted(directory.iterdir())
    except OSError as exc:
        raise HygieneError(f"cannot read card archive {directory}: {exc}") from exc
    for path in entries:
        if path.suffix != ".md":
            continue
        if path.is_symlink():
            raise HygieneError(f"card archive file {path} is a symlink")
        if not path.is_file():
            continue
        try:
            content = path.read_bytes().decode("utf-8")
        except OSError as exc:
            raise HygieneError(f"cannot read card archive file {path}: {exc}") from exc
        except UnicodeDecodeError as exc:
            raise HygieneError(f"card archive file {path} is not valid UTF-8: {exc}") from exc
        units[path.name] = sorted(text_units(content))
    return units


def build_snapshot(state_dir: Path, board_text: str) -> dict:
    return {"version": 1, "cards": board_texts(board_text), "archive": archive_units(state_dir)}


def write_snapshot(state_dir: Path, data: dict) -> tuple[str, bool]:
    """Atomic write of the snapshot when its bytes change; the caller records the digest event and holds any lock."""
    text = json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    raw = text.encode("utf-8")
    path = state_dir / SNAPSHOT_NAME
    try:
        unchanged = path.read_bytes() == raw
    except OSError:
        unchanged = False
    if not unchanged:
        state_dir.mkdir(parents=True, exist_ok=True)
        state.write_atomic(path, text)
    return hashlib.sha256(raw).hexdigest(), not unchanged


def _snapshot_malformed(why: str) -> HygieneError:
    return HygieneError(f"snapshot {SNAPSHOT_NAME} is malformed: {why}")


def _string_lists(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(key, str) and isinstance(items, list) and all(isinstance(item, str) for item in items)
        for key, items in value.items()
    )


def load_snapshot(state_dir: Path) -> dict:
    """Read the snapshot; every defect (missing, unreadable, malformed, altered) is a HygieneError cause."""
    path = state_dir / SNAPSHOT_NAME
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise HygieneError(f"cannot read snapshot {path}: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise HygieneError(f"snapshot {path} is not valid UTF-8: {exc}") from exc
    except ValueError as exc:
        raise HygieneError(f"snapshot {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) != _SNAPSHOT_KEYS:
        raise _snapshot_malformed("expected an object with exactly " + ", ".join(sorted(_SNAPSHOT_KEYS)))
    if type(data["version"]) is not int or data["version"] != 1:
        raise _snapshot_malformed("unsupported version")
    if not _string_lists(data["cards"]) or not _string_lists(data["archive"]):
        raise _snapshot_malformed("cards and archive must map strings to lists of strings")
    try:
        events = state.read_events(state_dir)
    except (OSError, UnicodeDecodeError) as exc:
        raise HygieneError(f"cannot read events to verify the snapshot digest: {exc}") from exc
    recorded = None
    for event in events:
        if isinstance(event, dict) and "board_snapshot_sha256" in event:
            recorded = event["board_snapshot_sha256"]
    if recorded is None:
        raise HygieneError("snapshot has no digest record in events.jsonl: it must be written again")
    if recorded != hashlib.sha256(raw).hexdigest():
        raise HygieneError("snapshot sha256 does not match the last recorded digest: edited by hand?")
    return {"version": 1, "cards": data["cards"], "archive": data["archive"]}


_SAMPLE_MAX = 80


def _units_of(texts: list[str]) -> set[str]:
    units: set[str] = set()
    for text in texts:
        units |= text_units(text)
    return units


def _loss_finding(lost: set[str], key: str, name: str) -> Finding:
    ordered = sorted(lost)
    digest = hashlib.sha256("\n".join(ordered).encode("utf-8", errors="surrogatepass")).hexdigest()[:12]
    sample = ordered[0][:_SAMPLE_MAX]
    detail = (
        f"{len(ordered)} unit(s) lost, e.g. {sample!r}; the earlier text is in {SNAPSHOT_NAME}; "
        f"restore it on the card or append it to {CARD_ARCHIVE_DIR}/{name}"
    )
    return Finding(TEXT_LOSS_RULE, f"{key}#{digest}", detail)


def text_loss(earlier: dict, current: dict) -> list[Finding]:
    """Text units the earlier snapshot had that the current one has neither on a card of the key nor in its archive file."""
    found: list[Finding] = []
    current_cards: dict[str, list[str]] = current["cards"]
    current_archive: dict[str, list[str]] = current["archive"]
    for key in sorted(earlier["cards"]):
        name = card_archive_name(key)
        lost = (
            _units_of(earlier["cards"][key])
            - _units_of(current_cards.get(key, []))
            - set(current_archive.get(name, []))
        )
        if lost:
            found.append(_loss_finding(lost, key, name))
    on_cards: dict[str, set[str]] = {}
    for key, texts in current_cards.items():
        on_cards.setdefault(card_archive_name(key), set()).update(_units_of(texts))
    for name in sorted(earlier["archive"]):
        lost = set(earlier["archive"][name]) - set(current_archive.get(name, [])) - on_cards.get(name, set())
        if lost:
            found.append(_loss_finding(lost, f"{CARD_ARCHIVE_DIR}/{name}", name))
    return sorted(found, key=lambda item: item.id)


def advance_snapshot(state_dir: Path, board_text: str, accepted: frozenset[str] = frozenset()) -> bool:
    """Move the snapshot to the current board and archive; a loss not in `accepted` refuses and writes nothing."""
    with state.locked(state_dir):
        current = build_snapshot(state_dir, board_text)
        earlier = load_snapshot(state_dir)
        refused = [item.id for item in text_loss(earlier, current) if item.id not in accepted]
        if refused:
            raise HygieneError("board or archive changed during the run: " + ", ".join(refused))
        digest, changed = write_snapshot(state_dir, current)
        if changed:
            state.append_event(state_dir, {
                "ts": state.now(), "story": None, "agent": "masflow", "mode": "board_snapshot",
                "status": "success", "message": "board_snapshot: advanced", "board_snapshot_sha256": digest,
            })
        return changed


def snapshot_state(state_dir: Path) -> tuple[str, str | None]:
    """`first` | `verified` | `missing` | `altered`, with the ts of the last digest event."""
    recorded_ts: str | None = None
    has_event = False
    readable = True
    try:
        for event in state.read_events(state_dir):
            if isinstance(event, dict) and "board_snapshot_sha256" in event:
                has_event = True
                ts = event.get("ts")
                recorded_ts = ts if isinstance(ts, str) else None
    except (OSError, UnicodeDecodeError):
        readable = False
    exists = os.path.lexists(state_dir / SNAPSHOT_NAME)
    if readable and not has_event and not exists:
        return "first", None
    try:
        load_snapshot(state_dir)
        return "verified", recorded_ts
    except HygieneError:
        pass
    if readable and has_event and not exists:
        return "missing", recorded_ts
    return "altered", recorded_ts


# --------------------------------------------------------------------------- collect

def collect(
    state_dir: Path,
    config: dict,
    projects: list[tuple[str, str, Path]],
    story: str | None,
    *,
    board_text: str | None = None,
    snapshot_required: bool = True,
) -> tuple[dict[str, list[Finding]], list[str]]:
    """Findings of the enabled rules; whatever cannot be evaluated becomes a cause, never an exception."""
    try:
        enabled = enabled_rules(config)
    except HygieneError as exc:
        return {}, [str(exc)]
    git_config = config.get("git")
    git_config = git_config if isinstance(git_config, dict) else {}
    prefix = git_config.get("branch_prefix", "masflow/")
    main = git_config.get("main_branch", "main")
    causes: list[str] = []
    checks: list[tuple[str, object]] = [("branch prefix", prefix), ("main branch", main)]
    if story is not None:
        checks.append(("story", story))
    for name, raw_path, _ in projects:
        checks.extend([("project name", name), ("project path", raw_path)])
    for kind, value in checks:
        try:
            if not isinstance(value, str):
                raise HygieneError(f"invalid {kind} {value!r}: must be a string")
            require_safe(kind, value)
        except HygieneError as exc:
            causes.append(str(exc))
    if causes:
        return {}, causes
    resolved = [(name, path) for name, _, path in projects]
    found: dict[str, list[Finding]] = {}

    parked_ids: set[str] = set()
    if any(enabled[rule] for rule in (*BOARD_RULES, "parked_orphan", "unmerged_branch", TEXT_LOSS_RULE)):
        board_read = False
        try:
            text = board_text if board_text is not None else (state_dir / "board.md").read_text(encoding="utf-8")
            cards = parse_board(text)
            board_read = True
            lint = lint_board(cards)
            for rule in BOARD_RULES:
                if enabled[rule]:
                    found[rule] = [item for item in lint if item.rule == rule]
            card_ids = open_ids(cards)
            parked_ids = properly_parked_ids(state_dir, card_ids)
            if enabled["parked_orphan"]:
                found["parked_orphan"] = parked_orphans(state_dir, card_ids)
        except (HygieneError, OSError, UnicodeDecodeError, ValueError) as exc:
            causes.append(f"board: {exc}")
        if board_read and enabled[TEXT_LOSS_RULE]:
            try:
                current = build_snapshot(state_dir, text)
                try:
                    earlier = load_snapshot(state_dir)
                except HygieneError:
                    if snapshot_required:
                        raise
                    found[TEXT_LOSS_RULE] = []
                else:
                    found[TEXT_LOSS_RULE] = text_loss(earlier, current)
            except (HygieneError, OSError, UnicodeDecodeError, ValueError) as exc:
                causes.append(f"{TEXT_LOSS_RULE}: {exc}")
            try:
                import boardview  # lazy: boardview imports hygiene
                from cardstore import CardError
            except ImportError as exc:
                causes.append(f"board view: {exc}")
            else:
                try:
                    view_finding = boardview.drift(state_dir, text)
                    if view_finding is not None:
                        found.setdefault(TEXT_LOSS_RULE, []).append(view_finding)
                except (CardError, HygieneError, OSError, UnicodeDecodeError, ValueError) as exc:
                    causes.append(f"board view: {exc}")
    if enabled["unmerged_branch"]:
        try:
            found["unmerged_branch"] = unmerged_branches(resolved, prefix, main, story, parked_ids)
        except (HygieneError, OSError, UnicodeDecodeError, ValueError) as exc:
            causes.append(f"unmerged_branch: {exc}")
    if enabled["uncommitted_slice"]:
        try:
            found["uncommitted_slice"] = uncommitted_slice_files(
                resolved, story_spec_paths(state_dir, story)
            )
        except (HygieneError, OSError, UnicodeDecodeError, ValueError) as exc:
            causes.append(f"uncommitted_slice: {exc}")
    return found, causes


# --------------------------------------------------------------------------- report

def _escape(text: object) -> str:
    out = []
    for char in str(text):
        if unicodedata.category(char) in ("Cc", "Zl", "Zp"):
            code = ord(char)
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}")
        else:
            out.append(char)
    return "".join(out)


@dataclass
class Report:
    rows: dict[str, dict]
    errors: list[str] = field(default_factory=list)
    drift: list[str] = field(default_factory=list)

    @property
    def green(self) -> bool:
        return not self.errors and not self.drift and not any(row["new"] for row in self.rows.values())

    def to_dict(self) -> dict:
        return {"green": self.green, "rows": self.rows, "errors": self.errors, "drift": self.drift}

    def render(self) -> str:
        lines = []
        for rule, row in self.rows.items():
            count = "-" if row["count"] is None else str(row["count"])
            base = "-" if row["baseline"] is None else str(row["baseline"])
            lines.append(f"{rule}: {'on' if row['enabled'] else 'off'} count={count} baseline={base}")
            for card_id in row["new"]:
                detail = row["details"].get(card_id, "")
                lines.append(f"  new {_escape(card_id)}" + (f" ({_escape(detail)})" if detail else ""))
        lines.extend(f"error: {_escape(cause)}" for cause in self.errors)
        lines.extend(f"drift: {_escape(cause)}" for cause in self.drift)
        return "\n".join(lines)


def evaluate(
    found: dict[str, list[Finding]],
    errors: list[str],
    baseline: dict | None,
    enabled: dict[str, bool],
    project_names: list[str],
) -> Report:
    errors = list(errors)
    if baseline is None and not errors:
        errors.append("no baseline loaded")
    rows: dict[str, dict] = {}
    drift: list[str] = []
    for rule in RULES:
        on = enabled.get(rule, True)
        items = found.get(rule) if on else None
        ids = None if items is None else {item.id for item in items}
        known = None if baseline is None else baseline["findings"][rule]
        new: list[str] = []
        fixed: list[str] = []
        if ids is not None and known is not None:
            new = sorted(ids - known)
            fixed = sorted(known - ids)
        details = {item.id: item.detail for item in items or [] if item.id in new}
        rows[rule] = {
            "enabled": on, "count": None if ids is None else len(ids),
            "baseline": None if known is None else len(known),
            "new": new, "fixed": fixed, "details": details,
        }
        if baseline is not None and baseline["rules"].get(rule) and not on:
            drift.append(f"rule {rule} was on when the baseline was accepted and is off now: accept again")
    if baseline is not None:
        stale = [rule for rule in RULES if rule not in baseline["rules"]]
        if stale:
            drift.append(f"rule set changed since the baseline was accepted ({', '.join(stale)}): accept again")
        for name in baseline["projects"]:
            if name not in project_names:
                drift.append(f"project {name} is in the baseline and no longer configured: accept again")
    return Report(rows, errors, drift)


# --------------------------------------------------------------------------- ratchet and accept

def ratchet(state_dir: Path, report: Report) -> dict[str, list[str]]:
    """A green run drops the ids that are gone; it never adds one and never writes on a red run."""
    if not report.green:
        return {}
    wanted = {rule: row["fixed"] for rule, row in report.rows.items() if row["fixed"]}
    if not wanted:
        return {}
    with state.locked(state_dir):
        baseline = load_baseline(state_dir)
        removed: dict[str, list[str]] = {}
        findings: dict[str, list[str]] = {}
        for rule in RULES:
            ids = baseline["findings"][rule]
            gone = ids & set(wanted.get(rule, ()))
            if gone:
                removed[rule] = sorted(gone)
            findings[rule] = sorted(ids - gone)
        if not removed:
            return {}
        data = {
            "version": 1, "accepted_at": baseline["accepted_at"], "reason": baseline["reason"],
            "rules": baseline["rules"], "projects": baseline["projects"], "findings": findings,
        }
        write_baseline(
            state_dir, data, "hygiene_ratchet", "masflow",
            {"removed": {rule: len(ids) for rule, ids in removed.items()}},
        )
    return removed


def accept(
    state_dir: Path,
    found: dict[str, list[Finding]],
    errors: list[str],
    enabled: dict[str, bool],
    project_names: list[str],
    reason: str,
    *,
    mode: str = "hygiene_accept",
    agent: str = "human",
    extra: dict | None = None,
    board_text: str | None = None,
) -> dict[str, int]:
    """Baseline := the current findings. Refused while anything could not be evaluated or without a reason."""
    if errors:
        raise HygieneError("cannot accept while the board cannot be evaluated: " + "; ".join(errors))
    if not reason.strip():
        raise HygieneError("accept needs a non-blank reason")
    rules = {rule: bool(enabled.get(rule, True)) for rule in RULES}
    findings = {
        rule: sorted({item.id for item in found.get(rule, [])}) if rules[rule] else [] for rule in RULES
    }
    data = {
        "version": 1, "accepted_at": state.now(), "reason": reason.strip(), "rules": rules,
        "projects": sorted(set(project_names)), "findings": findings,
    }
    with state.locked(state_dir):
        if rules[TEXT_LOSS_RULE] and board_text is not None:
            digest, _ = write_snapshot(state_dir, build_snapshot(state_dir, board_text))
            extra = {**(extra or {}), "board_snapshot_sha256": digest}
        write_baseline(state_dir, data, mode, agent, extra)
    return {rule: len(ids) for rule, ids in findings.items()}
