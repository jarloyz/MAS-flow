"""FIX-76: the `direct` flow of the git commands (content committed straight on the main branch)."""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gitops  # noqa: E402
import masflow  # noqa: E402


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True).stdout.strip()


def write(repo: Path, name: str, text: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    sh(root, "init", "-q", "-b", "main")
    sh(root, "config", "user.email", "t@example.com")
    sh(root, "config", "user.name", "t")
    for name in ("code.py", ".masflow/events.jsonl", ".masflow/handoff.md", ".masflow/board.md"):
        write(root, name, "base\n")
    sh(root, "add", "-A")
    sh(root, "commit", "-q", "-m", "base")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    sh(root, "remote", "add", "origin", str(bare))
    sh(root, "push", "-q", "-u", "origin", "main")
    return root


def branches(repo: Path) -> list[str]:
    return sh(repo, "branch", "--format=%(refname:short)").split()


# ------------------------------------------------------------------ direct

def test_direct_create_branch_creates_nothing_and_says_direct(repo: Path):
    result = gitops.create_branch(repo, "main", "main", "direct")
    assert result["status"] == "success"
    assert "direct" in result["summary"]
    assert branches(repo) == ["main"] and gitops.current_branch(repo) == "main"


def test_direct_commit_slice_commits_only_listed_files_on_main(repo: Path):
    write(repo, "a.txt", "a\n")
    write(repo, "b.txt", "b\n")
    result = gitops.commit_slice(repo, "main", "FIX-1", "1", "msg", ["a.txt"])
    assert result["status"] in ("success", "warnings")
    assert sh(repo, "show", "--name-only", "--format=", "HEAD").split() == ["a.txt"]
    assert branches(repo) == ["main"]


def test_direct_commit_slice_rejected_off_main_names_expected_branch(repo: Path):
    sh(repo, "checkout", "-q", "-b", "other")
    write(repo, "a.txt", "a\n")
    head = sh(repo, "rev-parse", "HEAD")
    result = gitops.commit_slice(repo, "main", "FIX-1", "1", "msg", ["a.txt"])
    assert result["status"] == "needs_human"
    assert "expected branch main" in result["summary"]
    assert sh(repo, "rev-parse", "HEAD") == head


def test_direct_push_branch_skips_and_does_not_touch_remote(repo: Path):
    write(repo, "a.txt", "a\n")
    gitops.commit_slice(repo, "main", "FIX-1", "1", "msg", ["a.txt"])
    remote_before = sh(repo, "rev-parse", "origin/main")
    result = gitops.push_branch(repo, "main", "direct", "main")
    assert result["status"] == "success" and result["data"]["skipped"] is True
    assert sh(repo, "ls-remote", "origin", "refs/heads/main").split()[0] == remote_before
    assert branches(repo) == ["main"]


def test_direct_merge_story_is_a_noop(repo: Path):
    head = sh(repo, "rev-parse", "HEAD")
    result = gitops.merge_story(repo, "main", "main", "FIX-1", "t", flow="direct")
    assert result["status"] == "success"
    assert "nothing to merge" in result["summary"]
    assert sh(repo, "rev-parse", "HEAD") == head
    assert sh(repo, "rev-list", "--merges", "--count", "HEAD") == "0"


def test_direct_push_and_merge_ignore_state_files_but_block_other_files(repo: Path):
    write(repo, ".masflow/events.jsonl", "base\nevent\n")
    write(repo, ".masflow/handoff.md", "base\nchanged\n")
    assert gitops.push_branch(repo, "main", "direct", "main")["status"] == "success"
    assert gitops.merge_story(repo, "main", "main", "FIX-1", "t", flow="direct")["status"] == "success"
    write(repo, ".masflow/board.md", "base\nchanged\n")
    for result in (gitops.push_branch(repo, "main", "direct", "main"),
                   gitops.merge_story(repo, "main", "main", "FIX-1", "t", flow="direct")):
        assert result["status"] == "needs_human"
        assert result["data"]["pending_changes"] == [".masflow/board.md"]


# ------------------------------------------------------------------ branch (unchanged)

def test_branch_create_branch_creates_story_branch(repo: Path):
    result = gitops.create_branch(repo, "masflow/FIX-1", "main", "branch")
    assert result["status"] == "success"
    assert gitops.current_branch(repo) == "masflow/FIX-1"


def test_branch_commit_slice_rejected_outside_story_branch(repo: Path):
    write(repo, "a.txt", "a\n")
    result = gitops.commit_slice(repo, "masflow/FIX-1", "FIX-1", "1", "msg", ["a.txt"])
    assert result["status"] == "needs_human"
    assert "expected branch masflow/FIX-1" in result["summary"]


def test_branch_push_branch_pushes_story_branch(repo: Path):
    gitops.create_branch(repo, "masflow/FIX-1", "main", "branch")
    write(repo, "a.txt", "a\n")
    gitops.commit_slice(repo, "masflow/FIX-1", "FIX-1", "1", "msg", ["a.txt"])
    result = gitops.push_branch(repo, "masflow/FIX-1", "branch", "main")
    assert result["status"] == "success"
    assert "masflow/FIX-1" in sh(repo, "ls-remote", "--heads", "origin")


def test_branch_merge_story_requires_validated(repo: Path):
    result = gitops.merge_story(repo, "masflow/FIX-1", "main", "FIX-1", "t", flow="branch")
    assert result["status"] == "needs_human"
    assert "--validated" in result["summary"]


# ------------------------------------------------------------------ CLI reads the project flow

def run_cli(root: Path, *args: str) -> tuple[int, dict]:
    out = io.StringIO()
    argv = sys.argv
    sys.argv = ["masflow.py", "--workspace", str(root), *args]
    code = 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            masflow.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = argv
    return code, json.loads(out.getvalue())


def configured_workspace(repo: Path, flow: str) -> Path:
    config = {"masflow": 1, "state_dir": ".masflow", "git": {"branch_prefix": "masflow/", "main_branch": "main"},
              "projects": [{"name": "app", "path": ".", "flow": flow}]}
    (repo / "masflow.config.json").write_text(json.dumps(config))
    return repo


def test_cli_direct_project_commits_on_main_and_skips_branch_commands(repo: Path):
    root = configured_workspace(repo, "direct")
    assert run_cli(root, "git", "create-branch", "--project", "app", "--story", "FIX-1")[0] == 0
    write(root, "feature.txt", "x\n")
    code, result = run_cli(root, "git", "commit-slice", "--project", "app", "--story", "FIX-1", "--slice", "1",
                           "--message", "m", "--files", "feature.txt")
    assert code == 0 and result["data"]["branch"] == "main" and result["data"]["commit"]
    assert run_cli(root, "git", "push-branch", "--project", "app", "--story", "FIX-1")[0] == 0
    assert run_cli(root, "git", "merge-story", "--project", "app", "--story", "FIX-1")[0] == 0
    assert branches(root) == ["main"]


def test_cli_branch_project_keeps_story_branch_rules(repo: Path):
    root = configured_workspace(repo, "branch")
    write(root, "feature.txt", "x\n")
    code, result = run_cli(root, "git", "commit-slice", "--project", "app", "--story", "FIX-1", "--slice", "1",
                           "--message", "m", "--files", "feature.txt")
    assert code == 3 and "masflow/FIX-1" in result["summary"]
