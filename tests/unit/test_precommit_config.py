"""Pre-commit config checks (T12).

The YAML is parsed with PyYAML's SafeLoader, as `test_ci_workflow.py` does: ruff TID251 bans
`yaml.safe_load` in this repo, and `SafeLoader(...).get_single_data()` is the equivalent safe parse.

The ruff hook's `rev` is compared with the ruff version locked in `uv.lock`, so the two cannot
drift apart. Other revs are only checked by shape (a pinned version tag), never against a fixed
tag, so a refresh does not need a test change.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / ".pre-commit-config.yaml"
LOCK = ROOT / "uv.lock"

RUFF_REPO = "https://github.com/astral-sh/ruff-pre-commit"
HOOKS_REPO = "https://github.com/pre-commit/pre-commit-hooks"
RUFF_HOOKS = frozenset({"ruff-check", "ruff-format"})
FILE_HOOKS = frozenset(
    {
        "check-yaml",
        "check-toml",
        "end-of-file-fixer",
        "trailing-whitespace",
        "check-added-large-files",
        "check-merge-conflict",
    }
)
PINNED_TAG = re.compile(r"^v\d+(?:\.\d+)*$")


def _yaml(text: str) -> dict[str, object]:
    """Safe YAML parse (equivalent to safe_load, which ruff bans here)."""
    loader = yaml.SafeLoader(text)
    try:
        data = loader.get_single_data()
    finally:
        loader.dispose()
    assert isinstance(data, dict)
    return data


def _repos() -> list[dict[str, object]]:
    data = _yaml(CONFIG.read_text(encoding="utf-8"))
    repos = data["repos"]
    assert isinstance(repos, list)
    for repo in repos:
        assert isinstance(repo, dict)
    return repos


def _repo(url: str) -> dict[str, object]:
    matches = [repo for repo in _repos() if repo["repo"] == url]
    assert len(matches) == 1, url
    return matches[0]


def _hooks(repo: dict[str, object]) -> list[dict[str, object]]:
    hooks = repo["hooks"]
    assert isinstance(hooks, list)
    for hook in hooks:
        assert isinstance(hook, dict)
    return hooks


def _locked_ruff_version() -> str:
    data = tomllib.loads(LOCK.read_text(encoding="utf-8"))
    packages = data["package"]
    assert isinstance(packages, list)
    return next(package["version"] for package in packages if package["name"] == "ruff")


def test_ruff_hook_rev_matches_the_lockfile() -> None:
    ruff = _repo(RUFF_REPO)
    assert ruff["rev"] == f"v{_locked_ruff_version()}"


def test_every_rev_is_a_pinned_version_tag() -> None:
    revs = [repo["rev"] for repo in _repos()]
    assert revs
    # Shape only: a branch name (main/master), a range or a short SHA is rejected.
    bad = [rev for rev in revs if not isinstance(rev, str) or PINNED_TAG.fullmatch(rev) is None]
    assert bad == []


def test_both_ruff_hooks_are_present() -> None:
    ids = {hook["id"] for hook in _hooks(_repo(RUFF_REPO))}
    assert ids >= RUFF_HOOKS


def test_ruff_check_fixes_imports_and_formatting_locally() -> None:
    hook = next(hook for hook in _hooks(_repo(RUFF_REPO)) if hook["id"] == "ruff-check")
    args = hook.get("args", [])
    assert isinstance(args, list)
    assert "--fix" in args


def test_file_hygiene_hooks_are_present() -> None:
    ids = {hook["id"] for hook in _hooks(_repo(HOOKS_REPO))}
    assert ids >= FILE_HOOKS


def test_no_hook_runs_the_test_suite() -> None:
    for repo in _repos():
        for hook in _hooks(repo):
            parts = [hook.get("id", ""), hook.get("entry", ""), hook.get("name", "")]
            args = hook.get("args", [])
            assert isinstance(args, list)
            parts.extend(args)
            text = " ".join(str(part) for part in parts).lower()
            assert "pytest" not in text, hook["id"]
