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


def worktree_sha(path: Path) -> str | None:
    proc = git(path, "rev-parse", "HEAD")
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
    if exists:
        if not target.resolve().is_relative_to(container.resolve()):
            return _result("needs_human", target, None, f"{target} resolves outside {container}")
        if not _is_worktree_of(repo, target):
            return _result("needs_human", target, None, f"{target} is not a worktree of {repo}")
        status = git(target, "status", "--porcelain")
        if status.returncode != 0 or status.stdout.strip():
            return _result("needs_human", target, worktree_sha(target), f"{target} has local changes: not cleaned")
    ok, output = fetch(repo, main)
    if not ok:
        return _result("error", target, worktree_sha(target) if exists else None, f"fetch of origin/{main} failed: {output}")
    sha = origin_sha(repo, main)
    if sha is None:
        return _result("error", target, worktree_sha(target) if exists else None, f"origin/{main} not found after fetch")
    if exists:
        if worktree_sha(target) != sha:
            proc = git(target, "checkout", "--detach", sha)
            if proc.returncode != 0:
                return _result("error", target, worktree_sha(target), f"checkout failed: {gitops.out(proc)}")
    else:
        container.mkdir(parents=True, exist_ok=True)
        if container.is_symlink():
            return _result("needs_human", target, None, f"{container} is a symlink")
        proc = git(repo, "worktree", "add", "--detach", str(target), sha)
        if proc.returncode != 0:
            return _result("error", target, None, f"worktree add failed: {gitops.out(proc)}")
    actual = worktree_sha(target)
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
