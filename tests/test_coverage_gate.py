"""coverage_gate 的单元测试：报告解析、路径归一、改动行计算。"""

from __future__ import annotations

import importlib.util
import subprocess
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".agents" / "scripts" / "coverage_gate.py"

_spec = importlib.util.spec_from_file_location("coverage_gate", SCRIPT)
assert _spec and _spec.loader
coverage_gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(coverage_gate)

COBERTURA = """<?xml version="1.0"?>
<coverage>
  <packages>
    <package name="app">
      <classes>
        <class filename="app/retrieval.py">
          <lines>
            <line number="1" hits="1"/>
            <line number="2" hits="0"/>
            <line number="7" hits="3"/>
          </lines>
        </class>
      </classes>
    </package>
  </packages>
</coverage>
"""


def test_load_report_reads_hits(tmp_path: Path) -> None:
    report = tmp_path / "coverage.xml"
    report.write_text(COBERTURA, encoding="utf-8")

    data = coverage_gate.load_report(report)

    assert data["app/retrieval.py"] == {1: 1, 2: 0, 7: 3}


def test_load_report_rejects_broken_xml(tmp_path: Path) -> None:
    report = tmp_path / "coverage.xml"
    report.write_text("<coverage><packages>", encoding="utf-8")

    with pytest.raises(ElementTree.ParseError):
        coverage_gate.load_report(report)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("app/x.py", "app/x.py"),
        ("./app/x.py", "app/x.py"),
        ("app\\x.py", "app/x.py"),
    ],
)
def test_normalise(raw: str, expected: str) -> None:
    assert coverage_gate.normalise(raw) == expected


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture()
def sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    return repo


def test_changed_lines_counts_untracked(sample_repo: Path) -> None:
    app = sample_repo / "app"
    app.mkdir()
    (app / "new.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")

    base = coverage_gate.resolve_base(sample_repo, "HEAD")
    changed = coverage_gate.changed_lines(sample_repo, base, "app/")

    assert changed["app/new.py"] == {1, 2, 3}


def test_changed_lines_ignores_outside_include(sample_repo: Path) -> None:
    (sample_repo / "notes.txt").write_text("hello\n", encoding="utf-8")

    base = coverage_gate.resolve_base(sample_repo, "HEAD")
    changed = coverage_gate.changed_lines(sample_repo, base, "app/")

    assert changed == {}
