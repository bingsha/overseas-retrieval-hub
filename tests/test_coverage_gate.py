"""coverage_gate 的单元测试：报告解析、路径归一、改动行计算。"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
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


def test_load_report_resolves_source_relative_filenames(tmp_path: Path) -> None:
    """pytest-cov 会把文件名写成相对于 <source> 的形式。"""
    report = tmp_path / "coverage.xml"
    report.write_text(
        """<?xml version="1.0"?>
<coverage>
  <sources>
    <source>app</source>
  </sources>
  <packages>
    <package name="app">
      <classes>
        <class filename="retrieval.py">
          <lines>
            <line number="1" hits="1"/>
            <line number="2" hits="0"/>
          </lines>
        </class>
      </classes>
    </package>
  </packages>
</coverage>
""",
        encoding="utf-8",
    )

    data = coverage_gate.load_report(report)

    assert data["app/retrieval.py"] == {1: 1, 2: 0}


def test_load_report_resolves_absolute_source_root(tmp_path: Path) -> None:
    """pytest-cov 在 Windows 上把 <source> 写成绝对路径。"""
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    report = repo / "coverage.xml"
    report.write_text(
        f"""<?xml version="1.0"?>
<coverage>
  <sources>
    <source>{repo.as_posix()}/app</source>
  </sources>
  <packages>
    <package name="app">
      <classes>
        <class filename="config.py">
          <lines>
            <line number="1" hits="1"/>
          </lines>
        </class>
      </classes>
    </package>
  </packages>
</coverage>
""",
        encoding="utf-8",
    )

    data = coverage_gate.load_report(report, repo)

    assert data["app/config.py"] == {1: 1}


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


def run_gate(repo: Path, report: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--coverage",
            str(report),
            "--base",
            "HEAD",
            *extra,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def write_report(path: Path, entries: dict[str, dict[int, int]]) -> Path:
    classes = []
    for filename, lines in entries.items():
        body = "".join(f'<line number="{n}" hits="{h}"/>' for n, h in sorted(lines.items()))
        classes.append(f'<class filename="{filename}"><lines>{body}</lines></class>')
    path.write_text(
        "<?xml version='1.0'?><coverage><packages><package name='app'><classes>"
        + "".join(classes)
        + "</classes></package></packages></coverage>",
        encoding="utf-8",
    )
    return path


def test_lines_absent_from_report_are_not_measurable(sample_repo: Path) -> None:
    """注释与空行不进覆盖率报告，不应把分母撑大。"""
    app = sample_repo / "app"
    app.mkdir()
    (app / "mod.py").write_text("a = 1\n# 注释行\nb = 2\n", encoding="utf-8")
    report = write_report(sample_repo / "coverage.xml", {"app/mod.py": {1: 1, 3: 1}})

    result = run_gate(sample_repo, report)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "100.0%" in result.stdout


def test_uncollected_file_counts_every_line_as_missed(sample_repo: Path) -> None:
    """整文件未被测试采集时，改动行全部计入分母且算未覆盖。"""
    app = sample_repo / "app"
    app.mkdir()
    (app / "mod.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
    (app / "orphan.py").write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
    report = write_report(sample_repo / "coverage.xml", {"app/mod.py": {1: 1, 2: 1}})

    result = run_gate(sample_repo, report)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "未进报告" in result.stdout
    assert "2/5" in result.stdout


def test_missing_report_exits_two(sample_repo: Path) -> None:
    result = run_gate(sample_repo, sample_repo / "nope.xml")

    assert result.returncode == 2
    assert "无法测量" in result.stderr


def test_doc_only_change_is_not_a_gate_failure(sample_repo: Path) -> None:
    app = sample_repo / "app"
    app.mkdir()
    (app / "README.md").write_text("# docs\n", encoding="utf-8")
    report = write_report(sample_repo / "coverage.xml", {})

    result = run_gate(sample_repo, report)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "N/A" in result.stdout
