"""OSV adapter for known vulnerabilities of an open-source package version."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from app.errors import ApiError, ErrorCode
from app.models.oss import OsvMetadata, OsvVulnerability, OsvVulnerabilityResult

OSV_WEB_BASE = "https://osv.dev"


class OsvAdapter:
    """Translate an OSV package query into the unified vulnerability result."""

    def __init__(self, client: httpx.AsyncClient, *, base_url: str = "https://api.osv.dev") -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")

    async def query(
        self,
        ecosystem: str,
        package: str,
        version: str | None,
    ) -> OsvVulnerabilityResult:
        body: dict[str, Any] = {"package": {"name": package, "ecosystem": ecosystem}}
        if version:
            body["version"] = version

        url = f"{self._base_url}/v1/query"
        vulnerabilities: list[Any] = []
        page_token: str | None = None
        # OSV 结果可能分页；上限 3 页，避免异常响应导致无限翻页。
        for _ in range(3):
            request_body = dict(body)
            if page_token:
                request_body["page_token"] = page_token
            try:
                # OSV 查询是 POST；POST 不自动重试，避免重复提交。
                response = await self._client.post(
                    url,
                    json=request_body,
                    headers={"Accept": "application/json"},
                )
            except httpx.TimeoutException as exc:
                raise ApiError(
                    504,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "OSV request timed out",
                ) from exc
            except httpx.TransportError as exc:
                raise ApiError(
                    502,
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "OSV request failed",
                ) from exc

            self._raise_for_status(response)
            payload = self._decode_json(response)
            raw_vulns = payload.get("vulns")
            if raw_vulns is None:
                raw_vulns = []
            if not isinstance(raw_vulns, list):
                raise ApiError(
                    502,
                    ErrorCode.PARSE_FAILED,
                    "OSV returned an unexpected vulns field",
                )
            vulnerabilities.extend(raw_vulns)
            token = payload.get("next_page_token")
            if not isinstance(token, str) or not token:
                page_token = None
                break
            page_token = token

        # 命中 3 页上限且仍有下一页时标记截断，避免把不完整结果伪装成完整列表。
        truncated = page_token is not None
        return self._to_result(
            {"vulns": vulnerabilities},
            ecosystem,
            package,
            version,
            truncated=truncated,
        )

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        status = response.status_code
        if status == 200:
            return
        if status == 429:
            raise ApiError(
                503,
                ErrorCode.UPSTREAM_RATE_LIMITED,
                "OSV API rate limit exceeded",
                upstream_status=status,
            )
        if status in {400, 422}:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "OSV rejected the package coordinates",
                upstream_status=status,
            )
        if status == 404:
            raise ApiError(
                503,
                ErrorCode.SERVER_MISCONFIGURED,
                "OSV query endpoint is misconfigured",
                upstream_status=status,
            )
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"OSV API returned HTTP {status}",
            upstream_status=status,
        )

    @staticmethod
    def _decode_json(response: httpx.Response) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OSV returned a non-JSON response",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OSV returned invalid JSON",
            ) from exc
        if not isinstance(payload, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OSV returned an unexpected JSON shape",
            )
        return payload

    @classmethod
    def _to_result(
        cls,
        payload: dict[str, Any],
        ecosystem: str,
        package: str,
        version: str | None,
        *,
        truncated: bool = False,
    ) -> OsvVulnerabilityResult:
        raw_vulns = payload.get("vulns")
        if raw_vulns is None:
            raw_vulns = []
        if not isinstance(raw_vulns, list):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OSV returned an unexpected vulns field",
            )

        vulnerabilities = [cls._to_vulnerability(raw, ecosystem, package) for raw in raw_vulns]
        query_url = _query_url(ecosystem, package)
        return OsvVulnerabilityResult(
            source="osv",
            source_url=query_url,
            url=query_url,
            package=package,
            ecosystem=ecosystem,
            version=version,
            vulnerabilities=vulnerabilities,
            fetched_at=datetime.now(UTC),
            metadata=OsvMetadata(
                vulnerability_count=len(vulnerabilities),
                truncated=truncated,
            ),
        )

    @staticmethod
    def _to_vulnerability(
        raw: object,
        ecosystem: str,
        package: str,
    ) -> OsvVulnerability:
        if not isinstance(raw, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OSV returned an unexpected vulnerability entry",
            )
        vulnerability_id = raw.get("id")
        if not isinstance(vulnerability_id, str) or not vulnerability_id:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OSV vulnerability response missing field: id",
            )

        aliases = raw.get("aliases")
        try:
            return OsvVulnerability(
                id=vulnerability_id,
                url=f"{OSV_WEB_BASE}/vulnerability/{quote(vulnerability_id, safe='')}",
                aliases=(
                    [alias for alias in aliases if isinstance(alias, str)]
                    if isinstance(aliases, list)
                    else []
                ),
                summary=_optional_str(raw.get("summary")),
                published=raw.get("published"),
                modified=raw.get("modified"),
                fixed_versions=_fixed_versions(raw.get("affected"), ecosystem, package),
            )
        except ValidationError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "OSV vulnerability failed schema validation",
            ) from exc


def _query_url(ecosystem: str, package: str) -> str:
    return f"{OSV_WEB_BASE}/list?ecosystem={quote(ecosystem, safe='')}&q={quote(package, safe='')}"


def _fixed_versions(affected: object, ecosystem: str, package: str) -> list[str]:
    """Collect fixed versions from ranges that target the queried package."""
    if not isinstance(affected, list):
        return []
    versions: list[str] = []
    for entry in affected:
        if not isinstance(entry, dict):
            continue
        affected_package = entry.get("package")
        if not _matches_package(affected_package, ecosystem, package):
            continue
        ranges = entry.get("ranges")
        if not isinstance(ranges, list):
            continue
        for version_range in ranges:
            if not isinstance(version_range, dict):
                continue
            if version_range.get("type") == "GIT":
                # GIT range 的 fixed 是 commit SHA，不是可比较的版本号。
                continue
            events = version_range.get("events")
            if not isinstance(events, list):
                continue
            for event in events:
                fixed = event.get("fixed") if isinstance(event, dict) else None
                if isinstance(fixed, str) and fixed and fixed not in versions:
                    versions.append(fixed)
    return versions


def _matches_package(affected_package: object, ecosystem: str, package: str) -> bool:
    if not isinstance(affected_package, dict):
        return False
    name = affected_package.get("name")
    affected_ecosystem = affected_package.get("ecosystem")
    return (
        isinstance(name, str)
        and isinstance(affected_ecosystem, str)
        and _normalise_package_name(ecosystem, name) == _normalise_package_name(ecosystem, package)
        and affected_ecosystem.casefold() == ecosystem.casefold()
    )


def _normalise_package_name(ecosystem: str, name: str) -> str:
    """PyPI 包名按 PEP 503 归一，其余生态只做大小写折叠。"""
    if ecosystem.strip().casefold() == "pypi":
        return re.sub(r"[-_.]+", "-", name).casefold()
    return name.casefold()


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None
