"""FIX-71: the clean-tree check of push_branch / merge_story ignores only the masflow state files."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gitops  # noqa: E402

TRACKED = (
    "code.py",
    ".masflow/events.jsonl",
    ".masflow/handoff.md",
    ".masflow/board.md",
    ".masflow/handoff.md.bak",
)


def sh(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True)


def write(repo: Path, name: str, text: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    sh(root, "init", "-b", "main")
    sh(root, "config", "user.email", "t@example.com")
    sh(root, "config", "user.name", "t")
    for name in TRACKED:
        write(root, name, "base\n")
    sh(root, "add", "-A")
    sh(root, "commit", "-m", "base")
    sh(root, "checkout", "-b", "story")
    write(root, "feature.txt", "feature\n")
    sh(root, "add", "-A")
    sh(root, "commit", "-m", "feature")
    return root


@pytest.fixture
def with_origin(repo: Path, tmp_path: Path) -> Path:
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    sh(repo, "remote", "add", "origin", str(bare))
    return repo


def dirty_state(repo: Path) -> None:
    write(repo, ".masflow/events.jsonl", "base\nevent\n")
    write(repo, ".masflow/handoff.md", "changed\n")


def test_push_ignores_state_files(with_origin: Path) -> None:
    dirty_state(with_origin)
    result = gitops.push_branch(with_origin, "story")
    assert result["status"] == "success", result
    assert (with_origin / ".masflow/events.jsonl").read_text() == "base\nevent\n"
    assert (with_origin / ".masflow/handoff.md").read_text() == "changed\n"


def test_merge_ignores_state_files(repo: Path) -> None:
    dirty_state(repo)
    result = gitops.merge_story(repo, "story", "main", "FIX-71", "t", validated=True, use_gh=False)
    assert result["status"] == "success", result
    assert gitops.current_branch(repo) == "main"
    assert (repo / "feature.txt").exists()
    assert (repo / ".masflow/handoff.md").read_text() == "changed\n"


@pytest.mark.parametrize("name", ["code.py", ".masflow/board.md"])
def test_other_tracked_file_still_blocks(with_origin: Path, name: str) -> None:
    dirty_state(with_origin)
    write(with_origin, name, "dirty\n")
    pushed = gitops.push_branch(with_origin, "story")
    merged = gitops.merge_story(with_origin, "story", "main", "FIX-71", "t", validated=True, use_gh=False)
    assert pushed["status"] == "needs_human"
    assert merged["status"] == "needs_human"
    assert pushed["data"]["pending_changes"] == [name]


def test_similar_path_still_blocks(with_origin: Path) -> None:
    write(with_origin, ".masflow/handoff.md.bak", "dirty\n")
    pushed = gitops.push_branch(with_origin, "story")
    merged = gitops.merge_story(with_origin, "story", "main", "FIX-71", "t", validated=True, use_gh=False)
    assert pushed["status"] == "needs_human"
    assert merged["status"] == "needs_human"
    assert ".masflow/handoff.md.bak" in merged["data"]["pending_changes"]


def test_nested_state_path_is_not_exempt(repo: Path) -> None:
    write(repo, "x/.masflow/handoff.md", "base\n")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-m", "nested")
    write(repo, "x/.masflow/handoff.md", "dirty\n")
    assert gitops.dirty_tracked(repo) == ["x/.masflow/handoff.md"]
