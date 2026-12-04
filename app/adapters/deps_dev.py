"""deps.dev adapter for package version metadata and dependencies."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from app.errors import ApiError, ErrorCode
from app.http_client import get_with_retry
from app.models.oss import (
    DEPS_DEV_SYSTEMS,
    DepsDevDependency,
    DepsDevMetadata,
    DepsDevPackageResult,
)


class DepsDevAdapter:
    """Translate deps.dev version and dependency lookups into one result."""

    def __init__(
        self, client: httpx.AsyncClient, *, base_url: str = "https://api.deps.dev"
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")

    async def get_package_version(
        self,
        ecosystem: str,
        package: str,
        version: str,
    ) -> DepsDevPackageResult:
        system = DEPS_DEV_SYSTEMS.get(ecosystem.strip().lower())
        if system is None:
            supported = ", ".join(sorted(DEPS_DEV_SYSTEMS.values()))
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                f"unsupported deps.dev ecosystem: {ecosystem}; expected one of {supported}",
            )

        version_url = (
            f"{self._base_url}/v3/systems/{system}/packages/{quote(package, safe='')}"
            f"/versions/{quote(version, safe='')}"
        )
        version_payload = self._decode_json(await self._get(version_url))
        # 依赖图只覆盖部分生态：端点 404/422 时降级为「无依赖数据」而不是让整条查询失败。
        dependencies_partial = False
        try:
            dependencies_payload = self._decode_json(await self._get(f"{version_url}:dependencies"))
        except ApiError as exc:
            if exc.upstream_status in {404, 422}:
                dependencies_payload = {"nodes": []}
                dependencies_partial = True
            else:
                raise
        return self._to_result(
            version_payload,
            dependencies_payload,
            dependencies_partial=dependencies_partial,
        )

    async def _get(self, url: str) -> httpx.Response:
        try:
            response = await get_with_retry(
                self._client,
                url,
                headers={"Accept": "application/json"},
            )
        except httpx.TimeoutException as exc:
            raise ApiError(
                504,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "deps.dev request timed out",
            ) from exc
        except httpx.TransportError as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "deps.dev request failed",
            ) from exc

        self._raise_for_status(response)
        return response

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        status = response.status_code
        if status == 200:
            return
        if status == 404:
            raise ApiError(
                404,
                ErrorCode.NOT_FOUND,
                "deps.dev package version not found",
                upstream_status=status,
            )
        if status == 429:
            raise ApiError(
                503,
                ErrorCode.UPSTREAM_RATE_LIMITED,
                "deps.dev API rate limit exceeded",
                upstream_status=status,
            )
        if status in {400, 422}:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "deps.dev rejected the package coordinates",
                upstream_status=status,
            )
        raise ApiError(
            502,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            f"deps.dev API returned HTTP {status}",
            upstream_status=status,
        )

    @staticmethod
    def _decode_json(response: httpx.Response) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "deps.dev returned a non-JSON response",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "deps.dev returned invalid JSON",
            ) from exc
        if not isinstance(payload, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "deps.dev returned an unexpected JSON shape",
            )
        return payload

    @classmethod
    def _to_result(
        cls,
        version_payload: dict[str, Any],
        dependencies_payload: dict[str, Any],
        *,
        dependencies_partial: bool = False,
    ) -> DepsDevPackageResult:
        version_key = version_payload.get("versionKey")
        if not isinstance(version_key, dict):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "deps.dev version response missing field: versionKey",
            )
        system = _required_str(version_key, "system", "versionKey")
        package = _required_str(version_key, "name", "versionKey")
        version = _required_str(version_key, "version", "versionKey")

        dependencies = cls._to_dependencies(dependencies_payload.get("nodes"))
        source_url = (
            f"https://deps.dev/{system.lower()}/{quote(package, safe='')}/{quote(version, safe='')}"
        )
        try:
            return DepsDevPackageResult(
                source="deps.dev",
                source_url=source_url,
                url=source_url,
                package=package,
                ecosystem=system,
                version=version,
                published_at=version_payload.get("publishedAt"),
                is_default=version_payload.get("isDefault") is True,
                licenses=_string_list(version_payload.get("licenses")),
                dependencies=dependencies,
                fetched_at=datetime.now(UTC),
                metadata=DepsDevMetadata(
                    system=system,
                    dependency_count=len(dependencies),
                    dependencies_partial=dependencies_partial,
                ),
            )
        except ValidationError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "deps.dev version response failed schema validation",
            ) from exc

    @staticmethod
    def _to_dependencies(nodes: object) -> list[DepsDevDependency]:
        if not isinstance(nodes, list):
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "deps.dev dependencies response missing field: nodes",
            )
        dependencies: list[DepsDevDependency] = []
        for node in nodes:
            if not isinstance(node, dict):
                raise ApiError(
                    502,
                    ErrorCode.PARSE_FAILED,
                    "deps.dev returned an unexpected dependency node",
                )
            relation = node.get("relation")
            if relation == "SELF":
                continue
            if not isinstance(relation, str) or not relation:
                raise ApiError(
                    502,
                    ErrorCode.PARSE_FAILED,
                    "deps.dev dependencies response missing field: relation",
                )
            version_key = node.get("versionKey")
            if not isinstance(version_key, dict):
                raise ApiError(
                    502,
                    ErrorCode.PARSE_FAILED,
                    "deps.dev dependencies response missing field: versionKey",
                )
            try:
                dependencies.append(
                    DepsDevDependency(
                        name=_required_str(version_key, "name", "versionKey"),
                        version=_required_str(version_key, "version", "versionKey"),
                        relation=relation,
                        ecosystem=_required_str(version_key, "system", "versionKey"),
                    )
                )
            except ValidationError as exc:
                raise ApiError(
                    502,
                    ErrorCode.PARSE_FAILED,
                    "deps.dev dependency failed schema validation",
                ) from exc
        return dependencies


def _required_str(payload: dict[str, Any], field: str, parent: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value:
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            f"deps.dev response missing field: {parent}.{field}",
        )
    return value


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]
