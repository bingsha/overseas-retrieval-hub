"""Health probe shell script tests: Feishu cards and state transitions.

The probe is a POSIX shell script; these tests run on Linux CI (and WSL) and are
skipped on native Windows, where the script is not executable.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="health probe is a POSIX shell script; exercised on Linux CI",
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "deploy" / "health-probe.sh"

FAKE_CURL = """#!/usr/bin/env bash
prev=""
for arg in "$@"; do
  if [ "$prev" = "-d" ]; then
    printf '%s' "$arg" > "$PROBE_RECORD"
    exit 0
  fi
  prev="$arg"
done
exit "${PROBE_PROBE_EXIT:-0}"
"""


def _run_probe(
    tmp_path: Path,
    *,
    probe_exit: int = 0,
    args: list[str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> dict | None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake_curl = bin_dir / "curl"
    fake_curl.write_text(FAKE_CURL, encoding="utf-8")
    fake_curl.chmod(0o755)
    record = tmp_path / "payload.json"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "ORH_PROBE_URL": "http://127.0.0.1:8000/readyz",
        "ORH_PROBE_STATE": str(tmp_path / "probe.state"),
        "ORH_PROBE_ENV": str(tmp_path / "absent.env"),
        "FEISHU_WEBHOOK_URL": "https://open.feishu.cn/open-apis/bot/v2/hook/test",
        "PROBE_RECORD": str(record),
        "PROBE_PROBE_EXIT": str(probe_exit),
    }
    if extra_env:
        env.update(extra_env)
    subprocess.run(
        [str(shutil.which("bash")), str(SCRIPT), *(args or [])],
        check=True,
        env=env,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    if not record.exists():
        return None
    return json.loads(record.read_text(encoding="utf-8"))


def _card_text(payload: dict) -> str:
    return json.dumps(payload["card"], ensure_ascii=False)


def test_failure_sends_red_interactive_card(tmp_path: Path) -> None:
    payload = _run_probe(tmp_path, probe_exit=22)

    assert payload is not None
    assert payload["msg_type"] == "interactive"
    card = payload["card"]
    assert card["header"]["template"] == "red"
    assert "readyz" in card["header"]["title"]["content"]
    text = _card_text(payload)
    assert "FAILED" in text
    assert "/readyz" in text


def test_reminder_sends_red_card_with_duration(tmp_path: Path) -> None:
    _run_probe(tmp_path, probe_exit=22)
    payload = _run_probe(
        tmp_path,
        probe_exit=22,
        extra_env={"ORH_PROBE_REMIND_SECONDS": "0"},
    )

    assert payload is not None
    assert payload["card"]["header"]["template"] == "red"
    text = _card_text(payload)
    assert "仍失败" in text
    assert "已持续" in text


def test_recovery_sends_green_interactive_card(tmp_path: Path) -> None:
    _run_probe(tmp_path, probe_exit=22)
    payload = _run_probe(tmp_path, probe_exit=0)

    assert payload is not None
    assert payload["card"]["header"]["template"] == "green"
    text = _card_text(payload)
    assert "已恢复" in text
    assert "RECOVERED" in text


def test_test_mode_sends_blue_card_without_state(tmp_path: Path) -> None:
    payload = _run_probe(tmp_path, args=["--test"])

    assert payload is not None
    assert payload["msg_type"] == "interactive"
    assert payload["card"]["header"]["template"] == "blue"
    text = _card_text(payload)
    assert "健康告警接入验证" in text
    assert "webhook" in text
    assert not (tmp_path / "probe.state").exists()


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not available")
def test_signed_payload_includes_timestamp_and_sign(tmp_path: Path) -> None:
    payload = _run_probe(
        tmp_path,
        args=["--test"],
        extra_env={"FEISHU_SIGNING_SECRET": "secret"},
    )

    assert payload is not None
    assert payload["msg_type"] == "interactive"
    assert payload["timestamp"]
    assert payload["sign"]


def test_healthy_probe_stays_silent(tmp_path: Path) -> None:
    assert _run_probe(tmp_path, probe_exit=0) is None
