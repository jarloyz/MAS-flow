"""
MAS-Flow planning base: a read-only detached worktree of `origin/<main>` per repository under
`<state>/.main/<project>`, and the planning base record `prepared/<ID>/base.json`.

Planning reads the worktree, never the project checkout. Every git call of this lane goes through `git()`
below: no repository hook, no fsmonitor, no prompt, no inherited repository environment. The project
repository only sees `rev-parse`, `remote`, `fetch`, `worktree list` and `worktree add --detach`; nothing
here pulls, switches branches, resets, cleans, stashes, removes worktrees or forces anything.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import gitops
import planlane
import state

GIT_TIMEOUT = 60
_DROPPED_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_NAMESPACE",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def git(repo: Path, *args: str, timeout: int = GIT_TIMEOUT) -> subprocess.CompletedProcess:
    """The only git runner of the planning lane. A timeout is a failure (returncode 124)."""
    env = {key: value for key, value in os.environ.items()
           if key not in _DROPPED_ENV and not key.startswith("GIT_CONFIG")}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"})
    command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args]
    try:
        return subprocess.run(command, cwd=str(repo), env=env, capture_output=True, text=True,
                              check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, "", f"git {args[0] if args else ''} timed out after {timeout}s")
    except OSError as exc:
        return subprocess.CompletedProcess(command, 127, "", str(exc))


MAIN_PATTERN = re.compile(r"[A-Za-z0-9._/-]+")


def valid_main(main: str) -> bool:
    """A plain branch name: no refspec characters, no leading '-', no '..', no empty or edge '/' segments."""
    return (isinstance(main, str) and MAIN_PATTERN.fullmatch(main) is not None and not main.startswith("-")
            and ".." not in main and "//" not in main and not main.startswith("/") and not main.endswith("/"))


def origin_sha(repo: Path, main: str) -> str | None:
    """The local record of origin/<main> (no network)."""
    proc = git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{main}^{{commit}}")
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def fetch(repo: Path, main: str) -> tuple[bool, str]:
    proc = git(repo, "fetch", "--no-tags", "--no-recurse-submodules", "origin", main)
    return proc.returncode == 0, gitops.out(proc)


def held(git_dir: Path, work_tree: Path) -> tuple[str, str]:
    """Explicit repository selection: git never reads the `.git` file inside the work tree."""
    return f"--git-dir={git_dir}", f"--work-tree={work_tree}"


def worktree_sha(path: Path, git_dir: Path | None = None) -> str | None:
    proc = git(path, *(held(git_dir, path) if git_dir else ()), "rev-parse", "HEAD")
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def _result(status: str, target: Path, sha: str | None, reason: str) -> dict:
    return {"status": status, "path": str(target), "sha": sha, "reason": reason}


def _is_worktree_of(repo: Path, target: Path) -> bool:
    proc = git(repo, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        return False
    wanted = target.resolve()
    for line in proc.stdout.splitlines():
        if line.startswith("worktree ") and Path(line[len("worktree "):]).resolve() == wanted:
            return True
    return False


def _resolved_git_path(base: Path, text: str) -> Path:
    path = Path(text.strip())
    return (path if path.is_absolute() else base / path).resolve()


def _identity_problem(repo: Path, target: Path) -> tuple[str | None, Path | None]:
    """(reason, None) when `target` is not the linked worktree git registered for it, else (None, its git dir).

    The `.git` file inside `target` is writable by planning agents and decides which repository git acts on, so
    the target must prove its own identity (only `rev-parse`) before any other git call runs inside it.
    """
    dot_git = target / ".git"
    try:
        mode = dot_git.lstat().st_mode
    except OSError:
        return f"{dot_git} is missing", None
    if not stat.S_ISREG(mode):
        return f"{dot_git} is not a regular file (symlink or directory)", None
    common = git(repo, "rev-parse", "--git-common-dir")
    if common.returncode != 0 or not common.stdout.strip():
        return f"cannot read the git common dir of {repo}", None
    project_common = _resolved_git_path(repo, common.stdout)
    absolute = git(target, "rev-parse", "--absolute-git-dir")
    if absolute.returncode != 0 or not absolute.stdout.strip():
        return f"cannot read the git dir of {target}", None
    git_dir = _resolved_git_path(target, absolute.stdout)
    if not git_dir.is_relative_to(project_common / "worktrees") or git_dir == project_common / "worktrees":
        return f"{target} uses git dir {git_dir}, not a linked worktree dir under {project_common / 'worktrees'}", None
    target_common = git(target, "rev-parse", "--git-common-dir")
    if target_common.returncode != 0 or _resolved_git_path(target, target_common.stdout) != project_common:
        return f"{target} belongs to another repository than {repo}", None
    top = git(target, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or _resolved_git_path(target, top.stdout) != target.resolve():
        return f"{target} is not the top level of its own git work tree", None
    backlink = git_dir / "gitdir"
    try:
        registered = _resolved_git_path(git_dir, backlink.read_text(encoding="utf-8"))
    except OSError:
        return f"{git_dir} does not name the worktree it belongs to", None
    if registered != target.resolve() / ".git":
        return f"{git_dir} belongs to the worktree at {registered.parent}, not {target}", None
    return None, git_dir


def _file_key(path: Path) -> tuple[int, int] | None:
    """(st_dev, st_ino) of the path itself (never of a symlink target), None when it cannot be read."""
    try:
        info = path.lstat()
    except OSError:
        return None
    return info.st_dev, info.st_ino


def refresh(repo: Path, main: str, target: Path) -> dict:
    """Bring the worktree at `target` to the fetched origin/<main>. Nothing is changed when a refusal applies."""
    if not valid_main(main):
        return _result("error", target, None, f"invalid main branch {main!r}")
    if git(repo, "rev-parse", "--git-dir").returncode != 0:
        return _result("error", target, None, f"{repo} is not a git repository")
    if "origin" not in git(repo, "remote").stdout.split():
        return _result("error", target, None, f"{repo} has no origin remote")
    container = target.parent
    if container.is_symlink() or target.is_symlink():
        return _result("needs_human", target, None, f"{container} or {target} is a symlink")
    exists = target.exists()
    work = target.resolve() if exists else target
    git_dir: Path | None = None
    seen: tuple[int, int] | None = None
    if exists:
        if not work.is_relative_to(container.resolve()):
            return _result("needs_human", target, None, f"{target} resolves outside {container}")
        if not _is_worktree_of(repo, work):
            return _result("needs_human", target, None, f"{target} is not a worktree of {repo}")
        seen = _file_key(work)
        mismatch, git_dir = _identity_problem(repo, work)
        if mismatch or git_dir is None or seen is None:
            return _result("needs_human", target, None, mismatch or f"{target} has no verified git dir")
        status = git(work, *held(git_dir, work), "status", "--porcelain")
        if status.returncode != 0 or status.stdout.strip():
            return _result("needs_human", target, worktree_sha(work, git_dir), f"{target} has local changes: not cleaned")
    ok, output = fetch(repo, main)
    if not ok:
        return _result("error", target, worktree_sha(work, git_dir) if exists else None, f"fetch of origin/{main} failed: {output}")
    sha = origin_sha(repo, main)
    if sha is None:
        return _result("error", target, worktree_sha(work, git_dir) if exists else None, f"origin/{main} not found after fetch")
    if exists:
        if work.is_symlink() or _file_key(work) != seen:
            return _result("needs_human", target, None, f"{target} was replaced while origin was being fetched")
        if worktree_sha(work, git_dir) != sha:
            proc = git(work, *held(git_dir, work), "checkout", "--detach", sha)
            if proc.returncode != 0:
                return _result("error", target, worktree_sha(work, git_dir), f"checkout failed: {gitops.out(proc)}")
    else:
        container.mkdir(parents=True, exist_ok=True)
        if container.is_symlink():
            return _result("needs_human", target, None, f"{container} is a symlink")
        proc = git(repo, "worktree", "add", "--detach", str(target), sha)
        if proc.returncode != 0:
            return _result("error", target, None, f"worktree add failed: {gitops.out(proc)}")
    actual = worktree_sha(work, git_dir)
    if actual != sha:
        return _result("error", target, actual, f"worktree is at {actual}, expected {sha}")
    return _result("success", target, sha, f"worktree at origin/{main}")


def _plan_problem(state_dir: Path, plan_id: str) -> str | None:
    if not planlane.valid_id(plan_id):
        return f"invalid plan id {plan_id!r}"
    if not planlane.prepared_handoff(state_dir, plan_id).is_file():
        return f"no prepared handoff for {plan_id}"
    unsafe = planlane.unsafe_paths(state_dir, plan_id)
    if unsafe:
        return f"prepared/{plan_id} has unsafe paths: {', '.join(unsafe)}"
    return None


def refresh_all(state_dir: Path, projects: list[tuple[str, Path]], main: str, plans: list[str],
                new_base: bool) -> dict:
    """Refresh one worktree per project, then (on success) record the planning base of each plan."""
    data: dict = {"bases": {}, "plans": []}
    if not valid_main(main):
        return gitops.envelope("error", f"invalid main branch {main!r}", data)
    for name, _ in projects:
        if not planlane.valid_id(name):
            return gitops.envelope("error", f"invalid project name {name!r}", data)
    for plan_id in plans:
        problem = _plan_problem(state_dir, plan_id)
        if problem:
            return gitops.envelope("error", problem, data)
    # git first, outside the state lock; one short lock afterwards for the records
    results = {name: refresh(repo, main, planlane.main_dir(state_dir, name)) for name, repo in projects}
    data["bases"] = results
    failed = {name: item for name, item in results.items() if item["status"] != "success"}
    if failed:
        status = "error" if any(item["status"] == "error" for item in failed.values()) else "needs_human"
        reasons = "; ".join(f"{name}: {item['reason']}" for name, item in failed.items())
        return gitops.envelope(status, f"planning base not refreshed ({reasons})", data)
    shas = {name: item["sha"] for name, item in results.items()}
    written: list[str] = []
    with state.locked(state_dir):
        for plan_id in plans:
            if _plan_problem(state_dir, plan_id):
                continue
            path = planlane.base_path(state_dir, plan_id)
            if path.exists() and not new_base:
                continue
            record = {"version": 1, "plan": plan_id, "recorded_at": state.now(), "bases": shas}
            state.write_atomic(path, json.dumps(record, indent=2, sort_keys=True) + "\n")
            written.append(plan_id)
        planlane.append_event(state_dir, {"ts": state.now(), "story": None, "agent": "masflow", "mode": "plan_base",
                                          "status": "success", "bases": shas, "plans": written})
    data["plans"] = written
    summary = f"planning base at origin/{main} for {', '.join(sorted(shas)) or 'no project'}"
    return gitops.envelope("success", summary, data, summary)
