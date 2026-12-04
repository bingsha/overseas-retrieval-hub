"""Incremental line-coverage gate.

Compares the lines changed since the merge-base against a Cobertura coverage
report produced by coverage.py, and enforces a per-change line threshold.

Exit codes: 0 = pass (or nothing measurable), 1 = below threshold, 2 = cannot
measure (missing report, missing base, parse failure).

Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

DEFAULT_THRESHOLD = 80.0


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def resolve_base(repo: Path, base: str | None) -> str:
    candidates = [base] if base else ["origin/main", "main", "master", "origin/master", "HEAD~1"]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            return git(repo, "merge-base", "HEAD", candidate).strip()
        except RuntimeError:
            continue
    raise RuntimeError("cannot resolve a merge-base; pass --base explicitly")


def changed_lines(repo: Path, base: str, include: str) -> dict[str, set[int]]:
    """Map repo-relative path -> set of added line numbers."""
    diff = git(repo, "diff", "--unified=0", "--no-color", base, "--", include)
    changed: dict[str, set[int]] = {}
    current: str | None = None
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:].strip()
            changed.setdefault(current, set())
        elif line.startswith("@@") and current:
            # @@ -a,b +c,d @@
            plus = line.split("+", 1)[1].split(" ", 1)[0]
            start, _, count = plus.partition(",")
            first = int(start)
            total = int(count) if count else 1
            changed[current].update(range(first, first + total))

    # Untracked files under the include prefix are entirely new.
    untracked = git(repo, "ls-files", "--others", "--exclude-standard", "--", include)
    for name in untracked.splitlines():
        name = name.strip()
        if not name:
            continue
        path = repo / name
        try:
            count = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            continue
        changed.setdefault(name, set()).update(range(1, count + 1))

    return {path: lines for path, lines in changed.items() if lines}


def source_prefixes(source: str, repo: Path | None) -> list[str]:
    """Return candidate prefixes for a Cobertura <source> entry."""
    normalised = source.strip().replace("\\", "/").rstrip("/")
    prefixes = [normalised]
    if repo is not None:
        try:
            relative = Path(normalised).resolve().relative_to(repo.resolve())
        except (OSError, ValueError):
            pass
        else:
            prefixes.append(relative.as_posix())
    return prefixes


def load_report(path: Path, repo: Path | None = None) -> dict[str, dict[int, int]]:
    tree = ET.parse(path)
    root = tree.getroot()
    sources = [node.text.strip() for node in root.iter("source") if node.text and node.text.strip()]
    coverage: dict[str, dict[int, int]] = {}
    for cls in root.iter("class"):
        filename = cls.get("filename")
        if not filename:
            continue
        filename = filename.replace("\\", "/")
        if filename.startswith("./"):
            filename = filename[2:]
        keys = {normalise(filename)}
        # Cobertura filenames are relative to <source>; expose repo-relative
        # keys as well so the gate matches changed paths in either layout.
        for source in sources:
            for prefix in source_prefixes(source, repo):
                keys.add(normalise(f"{prefix}/{filename}"))
        lines = coverage.setdefault(filename, {})
        for line in cls.iter("line"):
            number = line.get("number")
            hits = line.get("hits")
            if number is None or hits is None:
                continue
            lines[int(number)] = int(hits)
        for key in keys:
            coverage.setdefault(key, {}).update(lines)
    return coverage


def normalise(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)

    parser = argparse.ArgumentParser(description="增量行覆盖率门禁")
    parser.add_argument("--repo", default=".", help="仓库路径（默认当前目录）")
    parser.add_argument("--base", default=None, help="对比基线，默认自动探测 origin/main")
    parser.add_argument("--coverage", default="coverage.xml", help="Cobertura 报告路径")
    parser.add_argument("--include", default="app/", help="只统计该前缀下的文件")
    parser.add_argument("--exclude", action="append", default=[], help="额外排除的路径前缀")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    parser.add_argument("--json", dest="json_out", default=None, help="把结果写入 JSON 文件")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    report_path = Path(args.coverage)
    if not report_path.is_absolute():
        report_path = repo / report_path

    if not report_path.exists():
        print(f"[coverage-gate] 无法测量：报告不存在 {report_path}", file=sys.stderr)
        print(
            "[coverage-gate] 先运行 pytest --cov=app --cov-report=xml:coverage.xml",
            file=sys.stderr,
        )
        return 2

    try:
        base = resolve_base(repo, args.base)
        changed = changed_lines(repo, base, args.include)
        report = load_report(report_path, repo)
    except (RuntimeError, ET.ParseError) as exc:
        print(f"[coverage-gate] 无法测量：{exc}", file=sys.stderr)
        return 2

    report = {normalise(k): v for k, v in report.items()}
    exclude = tuple(args.exclude)
    measurable = 0
    covered = 0
    detail: list[dict[str, object]] = []

    for path, lines in sorted(changed.items()):
        if exclude and path.startswith(exclude):
            continue
        hits = report.get(normalise(path))
        if hits is None and not path.endswith(".py"):
            continue
        if hits is None:
            # 文件整体未被采集：改动行全部计入分母，且全部算未覆盖。
            file_measurable = len(lines)
            file_covered = 0
            collected = False
        else:
            # 只统计出现在报告里的行：注释与空行不进报告，天然被排除。
            measured = {line for line in lines if line in hits}
            file_measurable = len(measured)
            file_covered = sum(1 for line in measured if hits.get(line, 0) > 0)
            collected = True
        measurable += file_measurable
        covered += file_covered
        detail.append(
            {
                "file": path,
                "measurable": file_measurable,
                "covered": file_covered,
                "collected": collected,
            }
        )

    if measurable == 0:
        changed_python = [
            path for path in changed if path.startswith(args.include) and path.endswith(".py")
        ]
        if changed_python:
            print(
                "[coverage-gate] 检测到 Python 改动但报告无可测行，"
                "检查 --include 与覆盖率报告是否匹配",
                file=sys.stderr,
            )
            return 2
        print("[coverage-gate] 本轮没有可测的改动行（N/A）")
        return 0

    ratio = covered / measurable * 100
    status = "PASS" if ratio >= args.threshold else "FAIL"
    print(
        f"[coverage-gate] {status} 增量行覆盖率 {ratio:.1f}% "
        f"= {covered}/{measurable} 行（阈值 {args.threshold:.0f}%，基线 {base[:8]}）"
    )
    for item in detail:
        note = "" if item["collected"] else "  ⚠ 未进报告，按未覆盖计"
        print(f"  {item['file']}: {item['covered']}/{item['measurable']}{note}")

    if args.json_out:
        import json

        payload = {
            "status": status,
            "ratio": round(ratio, 2),
            "covered": covered,
            "measurable": measurable,
            "threshold": args.threshold,
            "base": base,
            "files": detail,
        }
        Path(args.json_out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
