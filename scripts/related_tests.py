"""
MAS-Flow related-tests: map changed files to the tests that cover them.

Pure logic, importable, no side effects at import. Git access is injected (`runner`) so unit tests
never touch a real repository.

    changed = changed_files(repo, "origin/main", runner)
    tests = map_tests(changed, list_test_files(repo), reader)
"""
from __future__ import annotations

import glob
import os
import re
import shlex
import stat
import subprocess
from pathlib import Path
from typing import Callable

import related_imports

Runner = Callable[[list[str]], str]
Reader = Callable[[str], str]

SKIP_DIRS = {"vendor", "node_modules", ".git", "storage", "bootstrap"}
PHP_SOURCE_ROOTS = ("app/", "routes/", "database/", "src/")
TEST_PATH = re.compile(r"^(?:tests/|apps/[^/]+/tests/)")
JS_ASSET = re.compile(r"^(apps/[^/]+)/extensions/.+/assets/([^/]+)\.js$")
JS_APP = re.compile(r"^(apps/[^/]+)/")
UNSAFE_CHARS = re.compile(r"[\u0000-\u001f\u007f\u200e\u200f\u202a-\u202e\u2066-\u2069\u0085\u2028\u2029\u061c]")
DESCRIBE_LIMIT = 120


class GitError(RuntimeError):
    pass


def git_runner(repo: Path) -> Runner:
    def run(args: list[str]) -> str:
        try:
            proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
        except OSError as exc:
            raise GitError(f"git could not run: {type(exc).__name__}") from None
        if proc.returncode != 0:
            raise GitError(proc.stderr.strip() or f"git {' '.join(args)} failed")
        return proc.stdout
    return run


def changed_files(repo: Path, base: str, runner: Runner | None = None) -> tuple[list[str], bool]:
    """Union of committed (base...HEAD), unstaged, staged and untracked files (NUL-split), relative to `repo`.

    `git diff` prints paths relative to the repository root: the repo's own prefix (a project living in a
    subfolder) is stripped, matched by whole component, and changes outside it are dropped. Returns
    (files, base_resolved); base_resolved is False when the base diff failed and was skipped.
    """
    if base.startswith("-"):
        raise ValueError(f"invalid base '{base}': must not start with '-'")
    run = runner or git_runner(repo)
    found: set[str] = set()
    resolved = True
    try:
        prefix = run(["rev-parse", "--show-prefix"]).strip()
    except GitError:
        prefix = ""
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    queries = (
        (["diff", "--name-only", "-z", f"{base}...HEAD"], True, True),
        (["diff", "--name-only", "-z"], False, True),
        (["diff", "--name-only", "--cached", "-z"], False, True),
        (["ls-files", "--others", "--exclude-standard", "-z"], False, False),
    )
    for args, tolerate, root_relative in queries:
        try:
            output = run(args)
        except GitError:
            if not tolerate:
                raise
            resolved = False  # unknown base ref: fall back to the working tree only
            continue
        for name in output.split("\0"):
            if not name:
                continue
            if root_relative and prefix:
                if not name.startswith(prefix):
                    continue
                name = name[len(prefix):]
            found.add(name)
    return sorted(found), resolved


def _inside(root: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(root)
    except (ValueError, OSError):
        return False
    return True


def normalize_only(repo: Path, only: list[str], workspace: Path | None = None) -> tuple[list[str], list[str]]:
    """Make --only values repo-relative (absolute inside the repo, './'-prefixed, relative to the repo or the workspace).

    A relative value that starts (by whole component) with the repo's path under `workspace` and does not
    exist under the repo as written is read as workspace-relative and trimmed. Returns (normalized, ignored);
    ignored holds the raw values that point outside the repo (also through a symlink).
    Raises ValueError naming --only for an empty value or one with a NUL.
    """
    root = repo.resolve()
    project_rel = ""
    if workspace is not None:
        try:
            project_rel = root.relative_to(workspace.resolve()).as_posix()
        except ValueError:
            project_rel = ""
        if project_rel == ".":
            project_rel = ""
    normalized: list[str] = []
    ignored: list[str] = []
    for raw in only:
        if raw == "" or "\0" in raw:
            raise ValueError("invalid --only value: must be a non-empty path without NUL")
        if not is_safe_path(raw):
            normalized.append(raw)  # related() drops it with a warning
            continue
        path = Path(raw)
        if path.is_absolute():
            try:
                rel = path.resolve().relative_to(root).as_posix()
            except ValueError:
                ignored.append(raw)
                continue
        else:
            rel = os.path.normpath(raw).replace(os.sep, "/")
            if rel == ".." or rel.startswith("../"):
                ignored.append(raw)
                continue
            if project_rel and (rel == project_rel or rel.startswith(project_rel + "/")) and not os.path.lexists(root / rel):
                rel = rel[len(project_rel):].lstrip("/") or "."
            if not _inside(root, root / rel):
                ignored.append(raw)
                continue
        normalized.append(rel)
    return normalized, ignored


def regular_file_inside(repo: Path, rel: str) -> bool:
    """True when `rel` resolves inside `repo` to a regular file (stat only: a FIFO or directory never opens)."""
    try:
        target = (repo / rel).resolve()
        target.relative_to(repo.resolve())
        return stat.S_ISREG(os.stat(target).st_mode)
    except (OSError, ValueError):
        return False


def read_source(repo: Path, rel: str, warnings: set[str]) -> str | None:
    """Bounded text of a regular file inside `repo`, or None with a warning (never blocks on a FIFO, never reads past the cap)."""
    if not regular_file_inside(repo, rel):
        warnings.add(f"not a regular file inside the project, skipped: {describe_path(rel)}")
        return None
    cap = related_imports.MAX_SOURCE_BYTES
    try:
        fd = os.open((repo / rel).resolve(), os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                warnings.add(f"not a regular file inside the project, skipped: {describe_path(rel)}")
                return None
            data = handle.read(cap + 1)
        if len(data) > cap:
            warnings.add(f"source larger than {cap} bytes, skipped: {describe_path(rel)}")
            return None
        return data.decode("utf-8")
    except UnicodeDecodeError:
        warnings.add(f"source is not UTF-8, skipped: {describe_path(rel)}")
    except OSError as exc:
        warnings.add(f"source unreadable ({type(exc).__name__}), skipped: {describe_path(rel)}")
    return None


def filter_only(changed: list[str], only: list[str] | None) -> list[str]:
    """Keep changed files equal to or under one of the `only` paths (all files when `only` is None)."""
    if only is None:
        return changed
    if "." in only:
        return changed
    prefixes = [o.rstrip("/") for o in only]
    return [c for c in changed if any(c == p or c.startswith(p + "/") for p in prefixes)]


TEST_SUFFIXES = ("Test.php", ".test.js", ".test.ts", ".test.tsx")


def is_safe_path(path: str) -> bool:
    """False for paths with control characters or bidi overrides: they never reach a command or a report."""
    return UNSAFE_CHARS.search(path) is None


def describe_path(path: str) -> str:
    """ASCII-escaped (control, bidi and non-ASCII characters as escapes), bounded form of a path (tail kept) for every message that names a path."""
    text = path.encode("unicode_escape").decode("ascii")
    return text if len(text) <= DESCRIBE_LIMIT else "..." + text[-(DESCRIBE_LIMIT - 3):]


def is_test_file(path: str) -> bool:
    if not TEST_PATH.match(path):
        return False
    name = path.rsplit("/", 1)[-1]
    if path.endswith(TEST_SUFFIXES):
        return True
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def list_test_files(repo: Path) -> list[str]:
    """All test files of the repo (tests/ and apps/*/tests/), relative paths, vendor/node_modules skipped."""
    found: list[str] = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            rel = os.path.relpath(os.path.join(root, name), repo).replace(os.sep, "/")
            if is_test_file(rel):
                found.append(rel)
    return sorted(found)


def is_php_source(path: str) -> bool:
    return path.endswith(".php") and not is_test_file(path) and not TEST_PATH.match(path)


def map_tests(changed: list[str], test_files: list[str], reader: Reader) -> list[str]:
    """Tests related to the changed files: changed tests, name conventions (PHP, Python, TS), class references, JS assets."""
    selected: set[str] = {p for p in changed if is_test_file(p)}
    php_tests = [t for t in test_files if t.endswith("Test.php")]
    known = set(test_files)
    by_name: dict[str, list[str]] = {}
    for test in test_files:
        by_name.setdefault(Path(test).name, []).append(test)

    for path in changed:
        if is_test_file(path):
            continue
        name = Path(path).name
        stem = Path(path).stem
        if name.endswith(".py") and name != "__init__.py":
            candidates = (f"test_{stem}.py", f"{stem}_test.py")
        elif name.endswith((".ts", ".tsx")):
            candidates = (f"{stem}.test.ts", f"{stem}.test.tsx")
        else:
            candidates = ()
        for candidate in candidates:
            selected.update(by_name.get(candidate, []))
        if is_php_source(path):
            short = Path(path).stem
            word = re.compile(rf"\b{re.escape(short)}\b")
            for test in php_tests:
                if Path(test).name == f"{short}Test.php":
                    selected.add(test)
                elif word.search(reader(test)):
                    selected.add(test)
            continue
        match = JS_ASSET.match(path)
        if match:
            candidate = f"{match.group(1)}/tests/{match.group(2)}.test.js"
            if candidate in known:
                selected.add(candidate)
    return sorted(selected)


def expand_group(repo: Path, patterns: list[str]) -> list[str]:
    """Expand group paths/globs (relative to the repo) into existing files."""
    found: set[str] = set()
    for pattern in patterns:
        for match in glob.glob(pattern, root_dir=repo, recursive=True):
            if (repo / match).is_file():
                found.add(match.replace(os.sep, "/"))
    return sorted(found)


def validate_groups(project: dict, repo: Path) -> list[str]:
    """Problems with projects[].test_groups: every entry a list of strings, each path/glob matching a file."""
    groups = project.get("test_groups")
    name = project.get("name")
    if groups is None:
        return []
    if not isinstance(groups, dict):
        return [f"project {name}: test_groups must be an object of CAP-ID -> list of paths"]
    problems: list[str] = []
    for cap, patterns in groups.items():
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            problems.append(f"project {name}: test_groups[{cap}] must be a list of strings")
            continue
        for pattern in patterns:
            if not expand_group(repo, [pattern]):
                problems.append(f"project {name}: test_groups[{cap}] path '{pattern}' matches no file")
    return problems


def _arg(path: str) -> str:
    """A file argument that can never be read as an option."""
    return "./" + path if path.startswith("-") else path


def _file_command(template: str, expand: Callable[[str], str], files: list[str]) -> str:
    """Fill the project's tests.file template with several files: the word holding {file} is repeated per file."""
    out: list[str] = []
    for word in template.split(" "):
        if "{file}" in word:
            strip = "tests/{file}" in word
            for file in files:
                rel = file[len("tests/"):] if strip and file.startswith("tests/") else file
                out.append(shlex.quote(expand(word).replace("{file}", _arg(rel))))
        else:
            out.append(expand(word))
    return " ".join(out)


def _container_root(template: str) -> str | None:
    match = re.search(r"(/var/www/[^/\s]+)", template)
    return match.group(1) if match else None


def _sail_prefix(template: str) -> str | None:
    """Host part of a containerized test template, up to the sail binary (`cd X && ./vendor/bin/sail`)."""
    match = re.match(r"^(.*?\bsail)\s+(?:test|artisan\s+test)\b", template.strip())
    return match.group(1) if match else None


def _jest_commands(project: dict, expand: Callable[[str], str], js_tests: list[str]) -> list[str]:
    tests_cfg = project.get("tests", {})
    by_app: dict[str, list[str]] = {}
    for test in js_tests:
        match = JS_APP.match(test)
        by_app.setdefault(match.group(1) if match else "", []).append(test)
    commands = []
    file_template = tests_cfg.get("file", "")
    container = _container_root(file_template)
    sail = _sail_prefix(file_template)
    for app, tests in sorted(by_app.items()):
        rel = " ".join(shlex.quote(_arg(t[len(app) + 1:] if app else t)) for t in tests)
        if tests_cfg.get("jest"):
            commands.append(expand(tests_cfg["jest"]).replace("{app}", shlex.quote(app)).replace("{files}", rel))
        elif container and sail:
            inner = f"cd {shlex.quote(container + '/' + app if app else container)} && npx jest {rel}"
            commands.append(expand(sail) + " bash -c " + shlex.quote(inner))
        else:
            commands.append(expand("cd {project}") + (f"/{shlex.quote(app)}" if app else "") + f" && npx jest {rel}")
    return commands


def _phpstan_command(project: dict, expand: Callable[[str], str], php_sources: list[str]) -> str | None:
    files = [p for p in php_sources if p.startswith(PHP_SOURCE_ROOTS)]
    if not files:
        return None
    for check in project.get("checks", []):
        if "phpstan" in check:
            base = check.split(" <", 1)[0].strip()
            return f"{expand(base)} {' '.join(shlex.quote(f) for f in files)}"
    return None


def build_commands(project: dict, expand: Callable[[str], str], tests: list[str], changed: list[str]) -> list[str]:
    """One combined test command (tests.file), jest commands per app and the phpstan command for changed PHP sources."""
    tests = [t for t in tests if is_safe_path(t)]
    js_tests = [t for t in tests if t.endswith(".js")]
    file_tests = [t for t in tests if not t.endswith(".js")]
    commands: list[str] = []
    template = project.get("tests", {}).get("file")
    if file_tests and template:
        commands.append(_file_command(template, expand, file_tests))
    commands += _jest_commands(project, expand, js_tests) if js_tests else []
    phpstan = _phpstan_command(project, expand, [p for p in changed if is_php_source(p) and is_safe_path(p)])
    if phpstan:
        commands.append(phpstan)
    return commands


def _safe(paths: list[str], warnings: set[str]) -> list[str]:
    """Drop unsafe paths, recording one warning per dropped path."""
    kept = []
    for path in paths:
        if is_safe_path(path):
            kept.append(path)
        else:
            warnings.add(f"unsafe path ignored: {describe_path(path)}")
    return kept


def _is_python(path: str) -> bool:
    return path.endswith(".py")


def _is_ts(path: str) -> bool:
    return path.endswith(related_imports.TS_EXTENSIONS)


def import_tests(repo: Path, changed: list[str], test_files: list[str], warnings: set[str]) -> set[str]:
    """Tests of the same language that statically import a changed .py/.ts/.tsx source (analysis only: no code is run)."""
    sources = [c for c in changed if not is_test_file(c)]
    py_sources = [c for c in sources if _is_python(c)]
    ts_sources = [c for c in sources if _is_ts(c)]
    found: set[str] = set()
    for test in test_files:
        if _is_python(test) and py_sources:
            kind = "py"
        elif _is_ts(test) and ts_sources:
            kind = "ts"
        else:
            continue
        text = read_source(repo, test, warnings)
        if text is None:
            continue
        if kind == "py":
            try:
                names = related_imports.python_modules(text, test)
            except related_imports.Unreadable as exc:
                warnings.add(f"{exc}, skipped: {describe_path(test)}")
                continue
            if any(src != test and related_imports.python_matches(names, src) for src in py_sources):
                found.add(test)
        else:
            targets: set[str] = set()
            for spec in related_imports.ts_specifiers(text):
                targets |= related_imports.ts_targets(test, spec)
            if any(src != test and src in targets for src in ts_sources):
                found.add(test)
    return found


def related(
    project: dict,
    repo: Path,
    expand: Callable[[str], str],
    base: str,
    group: str | None = None,
    runner: Runner | None = None,
    reader: Reader | None = None,
    only: list[str] | None = None,
    detail: bool = False,
) -> tuple[dict, int]:
    """Returns ({files_changed, tests, commands, base_resolved[, reasons, warnings]} or {error, known_groups}, exit_code).

    `only` must already be repo-relative (see normalize_only); None means no filter. Explicitly named
    existing test files are included even when unchanged, as are existing .py/.ts/.tsx modules (regular files
    inside the repo only). With `group` the result is the union of the group's tests and the diff-related tests;
    a git failure then leaves the group alone with base_resolved False. Paths with control or bidi characters are dropped
    before anything is related; with `detail` the result lists a warning for each.
    """
    warnings: set[str] = set()
    read = reader or (lambda path: read_source(repo, path, warnings) or "")
    group_tests: list[str] = []
    if group is not None:
        groups = project.get("test_groups") or {}
        if group not in groups:
            return {"error": f"unknown group '{group}'", "known_groups": sorted(groups)}, 2
        group_tests = _safe(expand_group(repo, groups[group]), warnings)
    if only is not None:
        only = _safe(only, warnings)
    try:
        changed, resolved = changed_files(repo, base, runner)
    except GitError as exc:
        if group is None:
            raise
        changed, resolved = [], False  # group mode never aborts on git: the group alone still runs
        warnings.add(f"git changes unavailable, using the group only: {describe_path(str(exc))}")
    changed = filter_only(_safe(changed, warnings), only)
    explicit = [
        o for o in only or []
        if (o.endswith((".py", ".ts", ".tsx")) or is_test_file(o)) and regular_file_inside(repo, o)
    ]
    changed = sorted(set(changed) | set(explicit))
    test_files = _safe(list_test_files(repo), warnings)
    mapped = set(map_tests(changed, test_files, read))
    by_name = set(map_tests(changed, test_files, lambda path: ""))
    by_import = import_tests(repo, changed, test_files, warnings)
    tests = sorted(mapped | by_import | set(group_tests))
    file_tests = [t for t in tests if not t.endswith(".js") and is_safe_path(t)]
    if file_tests and not project.get("tests", {}).get("file"):
        warnings.add(f"project has no tests.file template: {len(file_tests)} selected test(s) have no command")
    result = {
        "files_changed": changed, "tests": tests, "commands": build_commands(project, expand, tests, changed),
        "base_resolved": resolved,
    }
    if detail:
        changed_tests = {p for p in changed if is_test_file(p)}
        reasons: dict[str, list[str]] = {}
        for test in tests:
            tags = {
                "changed": test in changed_tests,
                "name": test in by_name and test not in changed_tests,
                "reference": test in mapped and test not in by_name and test not in changed_tests,
                "import": test in by_import,
                "group": test in group_tests,
            }
            reasons[test] = sorted(tag for tag, on in tags.items() if on)
        result["reasons"] = reasons
        result["warnings"] = sorted(warnings)
    return result, 0
