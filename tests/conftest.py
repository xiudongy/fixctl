"""Shared pytest fixtures for building real temporary Git repositories across stacks."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def init_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "test@fixctl.dev")
    git(path, "config", "user.name", "Fixctl Test")
    return path


@pytest.fixture
def python_bug_repo(tmp_path: Path) -> Path:
    """Real Python git repo containing a deterministic rounding bug and passing/failing pytest suite."""
    repo = init_git_repo(tmp_path / "py-billing")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "py-billing"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "calc.py").write_text(
        "def add_discount(subtotal: int, discount: int) -> int:\n"
        "    # BUG: forgets to clamp negative results at zero\n"
        "    return subtotal - discount\n\n"
        "def compute_tax(amount: int, rate_pct: int) -> int:\n"
        "    return (amount * rate_pct) // 100\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add_discount, compute_tax\n\n"
        "def test_basic_discount():\n"
        "    assert add_discount(100, 20) == 80\n\n"
        "def test_basic_tax():\n"
        "    assert compute_tax(200, 10) == 20\n",
        encoding="utf-8",
    )
    git(repo, "add", "pyproject.toml", "src/__init__.py", "src/calc.py", "tests/test_calc.py")
    git(repo, "commit", "-m", "initial commit")
    return repo
