#!/usr/bin/env python3
"""发前敏感信息扫描：拦住「非提交类外发渠道」把凭证带进 Issue / PR / 评论正文。

提交类泄露由 pre-commit 的 gitleaks + detect-private-key 兜住，但正文、评论不走 git，
必须单独拦。本脚本是这些写入口的**硬阻断**闸门（2026-11-27 用户确认）：

- 命中即非零退出（1），调用方必须停下来脱敏后重提，不提供放行开关
- 只输出规则名、行号与打码后的片段，**绝不回显原文**，避免把泄露物再打一遍
- 输入是写盘后的 body 文件（`--body-file` 指向的那份），而不是内存字符串

判定规则分四类：私钥块、平台/云厂商令牌形态、认证头与连接串、赋值式密文。
对占位符（`${{ secrets.X }}`、`<TOKEN>`、`***`、`REDACTED`、`your_token`）不判命中，
避免把模板与示例文本误拦。

退出码：0 = 未命中；1 = 命中（阻断）；2 = 用法/读取错误。
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from typing import Iterable, List, Optional, Sequence

# 赋值式密文的左侧键名（命中后还要过占位符过滤）。
_SECRET_KEYS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_key",
    "access_key_id",
    "secret_key",
    "secret_access_key",
    "ak",
    "sk",
    "obs_ak",
    "obs_sk",
    "gc_token",
    "atomgit_token",
    "gitcode_token",
    "private_key",
    "client_secret",
)

# 中文键名单独成规则：汉字不是 \w，`\b` 在中文前不生效，混在英文规则里会漏判。
# 中文正文里「令牌：<值>」这种写法很常见，且常配全角冒号。
_CN_SECRET_KEYS = (
    "令牌",
    "密钥",
    "口令",
    "密码",
    "访问令牌",
    "访问密钥",
    "[云厂商已脱敏]AK",
    "[云厂商已脱敏]SK",
)

# 占位符/示例值：命中这些不当泄露。
# 分两类判断，避免「值里含 example 就放过」这种过宽豁免——AWS 官方示例键
# `AKIAIOSFODNN7EXAMPLE` 必须判命中，否则最典型的示例泄露会被自己放过。
_PLACEHOLDER_SUBSTRINGS = (
    "secrets.",  # ${{ secrets.X }}
    "{{",
    "${",
    "<",
    ">",
    "***",
    "...",
    "redacted",
)
_PLACEHOLDER_PREFIXES = (
    "your_",
    "your-",
    "example",
    "placeholder",
    "changeme",
    "changeme_",
    "xxxx",
    "todo",
    "note_",
)


# 行内豁免标记（gitleaks / detect-secrets 的通用写法）：代码示例里给已知假值打标，
# 与业界工具保持一致，命中这些标记的行整行跳过。
_SUPPRESSION_MARKERS = (
    "pragma: allowlist secret",
    "gitleaks:allow",
    "detect-secrets",
    "nosec",
)


class Rule:
    __slots__ = ("rule_id", "title", "pattern", "validate")

    def __init__(self, rule_id: str, title: str, pattern: str, validate=None) -> None:
        self.rule_id = rule_id
        self.title = title
        self.pattern = re.compile(pattern)
        # 可选二次校验：形状规则的误报面靠它收窄（如 24 位混排 PAT）
        self.validate = validate


def _looks_like_pat_shape(value: str) -> bool:
    """AtomGit / GitCode PAT 形态：24 位、纯字母数字、无前缀。

    实测本机令牌为 24 字符大小写 + 数字混排、无下划线无连字符（与
    atomgit-token-setup skill 记载的「AtomGit 内置令牌 24 字符」一致）。
    这类值没有可辨前缀，只能靠「长度 + 混排」判；要求同时含大写、小写、数字，
    可把短链 ID、全数字、全小写 slug 这类噪声挡掉。
    """
    if not re.fullmatch(r"[A-Za-z0-9]{24}", value):
        return False
    return (
        any(c.isupper() for c in value)
        and any(c.islower() for c in value)
        and any(c.isdigit() for c in value)
    )


# 规则集：id 稳定（测试与文档引用 id），标题写人话
RULES: List[Rule] = [
    Rule(
        "private-key-block", "私钥块（PEM）", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    ),
    Rule(
        "cloud-access-key",
        "云厂商 AccessKey（AWS / 阿里云）",
        r"\b(?:AKIA[0-9A-Z]{16}|LTAI[A-Za-z0-9]{12,})\b",
    ),
    Rule(
        "platform-token-pattern",
        "代码托管平台令牌形态（GitHub / 通用 sk-）",
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,})\b",
    ),
    Rule(
        "auth-header",
        "认证头里的 Bearer/Basic 凭证",
        r"(?i)\bAuthorization\s*:\s*(?:Bearer|Basic|token)\s+\S{12,}",
    ),
    Rule(
        "connection-string",
        "连接串内嵌口令（mysql/postgres/redis/mongo/jdbc）",
        r"(?i)\b(?:mysql|postgres|postgresql|mongodb|redis|amqp|jdbc:[a-z]+)://[^\s:/@]+:(?P<value>[^\s@/]{3,})@",
    ),
    Rule(
        "env-token-assignment",
        "环境变量式令牌赋值（含[云厂商已脱敏] OBS/HWC 等前缀）",
        r"(?i)(?<![A-Za-z0-9_])(?P<key>(?:ATOMGIT|GITCODE|GC|GITHUB|GITLAB|OBS|AWS|ALIYUN|HUAWEI|HWC|CSE)_[A-Z0-9_]*(?:TOKEN|SECRET|KEY|AK|SK))(?![A-Za-z0-9_])\s*[=:：]\s*(?P<value>\S{8,})",
    ),
    Rule(
        "platform-pat-shape",
        "代码托管平台 PAT 形态（24 位混排、无前缀）",
        r"\b(?P<value>[A-Za-z0-9]{24})\b",
        validate=_looks_like_pat_shape,
    ),
    Rule(
        "jwt-token",
        "JWT 令牌（三段式 base64url）",
        r"\b(?P<value>eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})",
    ),
    Rule(
        "im-webhook-url",
        "群机器人 / IM webhook 地址（飞书 / 企业微信 / 钉钉 / Slack）",
        r"(?i)(?:"
        r"open\.feishu\.cn/open-apis/bot/v2/hook/[A-Za-z0-9-]{8,}"
        r"|qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[A-Za-z0-9-]{8,}"
        r"|oapi\.dingtalk\.com/robot/send\?access_token=[A-Za-z0-9]{8,}"
        r"|hooks\.slack\.com/services/[A-Za-z0-9/]{20,}"
        r")",
    ),
    Rule(
        "registry-token",
        "包仓库发布令牌（npm / PyPI）",
        r"\b(?:npm_[A-Za-z0-9]{20,}|pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_\-]{10,})\b",
    ),
    Rule(
        "pii-cn-id",
        "中国大陆身份证号（18 位，含校验位）",
        r"(?<![0-9A-Za-z])(?P<value>[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?![0-9A-Za-z])",
        validate=lambda v: _cn_id_checksum_ok(v),
    ),
    Rule(
        "pii-cn-phone",
        "中国大陆手机号",
        r"(?<![0-9A-Za-z])(?P<value>1[3-9]\d{9})(?![0-9A-Za-z])",
    ),
    Rule(
        "url-credential-param",
        "URL 查询串里的凭证参数",
        r"(?i)[?&](?:token|access_token|refresh_token|api_key|apikey|secret|password|signature|sig)\s*=\s*[^&\s]{6,}",
    ),
    Rule(
        "assignment-secret",
        "赋值式密文（password / token / secret / ak / sk 等）",
        r"""(?ix)
        (?<![A-Za-z0-9_])(?P<key>"""
        + "|".join(_SECRET_KEYS)
        + r""")(?![A-Za-z0-9_])
        \s*[:=：]\s*
        ["']?(?P<value>[A-Za-z0-9+/=_.\-]{8,})
        """,
    ),
    Rule(
        "assignment-secret-cn",
        "中文键名的赋值式密文（令牌 / 密码 / 密钥 / 口令）",
        r"""(?x)
        (?P<key>"""
        + "|".join(_CN_SECRET_KEYS)
        + r""")
        \s*[:=：]\s*
        ["'`]?(?P<value>[A-Za-z0-9+/=_.\-]{8,})
        """,
    ),
]

_MAX_PREVIEW = 6  # 打码后保留的前缀长度


def _looks_like_expression(value: str) -> bool:
    """值是不是「读变量的表达式」而不是字面量。

    文档里常见 `$env:GC_TOKEN=[Environment]::GetEnvironmentVariable('ATOMGIT_TOKEN','Machine')`
    这类写法，本身不含凭证，必须放过——否则本仓自己的 skill 文档会被自己的闸门拦住。
    """
    text = value.strip()
    if text.startswith(("$", "[", "(", "{", "!")):
        return True
    return any(
        hint in text
        for hint in (
            "::",
            "GetEnvironmentVariable",
            "getenv(",
            "os.environ",
            "__import__",
        )
    )


def _cn_id_checksum_ok(value: str) -> bool:
    """18 位身份证校验位（ISO 7064:1983 MOD 11-2）。

    加校验位是为了压误报：18 位数字串在日志、流水号、时间戳拼接里很常见，
    只按长度和日期段过滤仍会大量误伤，校验位能把随机数字串挡掉约 90%。
    """
    text = value.strip().upper()
    if len(text) != 18:
        return False
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    codes = "10X98765432"
    try:
        total = sum(int(text[i]) * weights[i] for i in range(17))
    except ValueError:
        return False
    return codes[total % 11] == text[17]


def _looks_like_placeholder(value: str) -> bool:
    lowered = value.strip().strip("\"'").lower()
    if not lowered:
        return True
    if any(hint in lowered for hint in _PLACEHOLDER_SUBSTRINGS):
        return True
    if any(lowered.startswith(hint) for hint in _PLACEHOLDER_PREFIXES):
        return True
    # 纯星号/纯点/全 x 这类明显占位
    if re.fullmatch(r"[*x.\-_]+", lowered):
        return True
    return False


def _redact(value: str) -> str:
    """打码：只留很短前缀，绝不回显可复原内容"""
    text = value.strip().strip("\"'")
    if len(text) <= _MAX_PREVIEW:
        return "*" * len(text)
    return text[:_MAX_PREVIEW] + "*" * min(len(text) - _MAX_PREVIEW, 12)


def scan_text(text: str, path: str = "<text>") -> List[dict]:
    """扫描文本，返回命中列表（不含原文）。"""
    findings: List[dict] = []
    seen: set[tuple[str, int, str]] = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        lowered_line = line.lower()
        if any(marker in lowered_line for marker in _SUPPRESSION_MARKERS):
            continue
        for rule in RULES:
            for match in rule.pattern.finditer(line):
                groups = match.groupdict()
                raw = groups.get("value") or match.group(0)
                key = groups.get("key") or ""
                if _looks_like_placeholder(raw) or _looks_like_expression(raw):
                    continue
                # 形状规则（如 24 位 PAT）需要二次校验收窄误报
                if rule.validate is not None and not rule.validate(raw):
                    continue
                # 变量透传（`self.password = password`）不是字面量凭证
                if key and raw.strip().strip("\"'").lower() == key.lower():
                    continue
                key = (rule.rule_id, lineno, match.group(0))
                if key in seen:
                    continue
                seen.add(key)
                findings.append(
                    {
                        "rule": rule.rule_id,
                        "title": rule.title,
                        "file": path,
                        "line": lineno,
                        "preview": _redact(raw),
                    }
                )
    return findings


def scan_files(paths: Iterable[str]) -> tuple[List[dict], List[str]]:
    """扫描多个文件，返回 (命中列表, 读取失败列表)。"""
    findings: List[dict] = []
    errors: List[str] = []
    for path in paths:
        try:
            with io.open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError as exc:
            errors.append(f"{path}: {exc}")
            continue
        findings.extend(scan_text(text, path))
    return findings, errors


def _print_human(findings: Sequence[dict]) -> None:
    print(f"发前敏感信息扫描：命中 {len(findings)} 处，已阻断")
    for item in findings:
        print(f"  {item['file']}:{item['line']}  [{item['rule']}] {item['title']}")
        print(f"      打码片段: {item['preview']}")
    print()
    print(
        "处理方式：把上述内容从正文中删除或替换为占位符（如 ${{ secrets.XXX }}、<TOKEN>），"
    )
    print("改完重新扫描；本闸门不提供放行开关。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="发前敏感信息扫描（Issue / PR / 评论正文的远端写入口硬阻断）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python .agents/scripts/secret_scan.py .temp/issue_body.md\n"
            "  python .agents/scripts/secret_scan.py .temp/*.md --json\n"
            "退出码：0 未命中；1 命中（阻断）；2 用法/读取错误。"
        ),
    )
    parser.add_argument(
        "paths", nargs="+", help="待扫描的正文文件（--body-file 指向的那份）"
    )
    parser.add_argument(
        "--json", dest="json_out", action="store_true", help="输出 JSON"
    )
    parser.add_argument("--quiet", action="store_true", help="未命中时不打印")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
    args = build_parser().parse_args(argv)
    missing = [p for p in args.paths if not os.path.isfile(p)]
    if missing:
        print(f"错误：文件不存在：{', '.join(missing)}", file=sys.stderr)
        return 2
    findings, errors = scan_files(args.paths)
    if errors:
        for err in errors:
            print(f"错误：{err}", file=sys.stderr)
        return 2
    if args.json_out:
        print(
            json.dumps(
                {"findings": findings, "blocked": bool(findings)},
                ensure_ascii=False,
                indent=2,
            )
        )
    elif findings:
        _print_human(findings)
    elif not args.quiet:
        print(f"发前敏感信息扫描：未命中（{len(args.paths)} 个文件）")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
