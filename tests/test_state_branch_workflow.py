"""Exercise the actual Actions bootstrap with and without persisted state."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from travel_deal_watcher.state import StateStore, empty_state


def git(path: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


@pytest.mark.parametrize("existing", [False, True])
def test_state_branch_bootstrap(tmp_path: Path, existing: bool) -> None:
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", str(origin), str(repo)], check=True, capture_output=True)
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "switch", "-c", "main")
    (repo / "application.py").write_text("# application must stay on main\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Application")
    git(repo, "push", "origin", "main")
    expected = empty_state()
    if existing:
        git(repo, "switch", "--orphan", "watcher-state")
        expected["runs"]["promotions"] = "2026-12-10T08:00:00+00:00"
        StateStore(repo / "data/state.json").save(expected)
        git(repo, "add", "data/state.json")
        git(repo, "commit", "-m", "State")
        git(repo, "push", "origin", "watcher-state")
        git(repo, "switch", "main")
        git(repo, "branch", "-D", "watcher-state")

    workflow = yaml.safe_load(Path(".github/workflows/monitor.yml").read_text())
    step = next(s for s in workflow["jobs"]["monitor"]["steps"] if s.get("id") == "state")
    worktree = tmp_path / "state"
    script = step["run"].replace("/tmp/watcher-state", str(worktree))
    subprocess.run(["bash", "-e", "-c", script], cwd=repo, check=True, capture_output=True)
    assert not (worktree / "application.py").exists()
    store = StateStore(worktree / "data/state.json")
    assert store.load() == expected
    store.save(store.load())
    git(worktree, "add", "data/state.json")
    if not existing:
        git(worktree, "commit", "-m", "Initial state")
    git(worktree, "push", "origin", "watcher-state")
    assert git(worktree, "ls-tree", "-r", "--name-only", "HEAD") == "data/state.json"
    assert json.loads(git(repo, "show", "watcher-state:data/state.json")) == expected
    assert (repo / "application.py").exists()
