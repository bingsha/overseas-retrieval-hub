"""Process-local egress self-probe with a short in-memory cache."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.errors import ApiError, ErrorCode
from app.models.health import EgressResponse

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger("app.egress")

DEFAULT_TTL_SECONDS = 60


class EgressCache:
    """Layer 1 cache: egress is current state, so nothing is written to SQLite."""

    def __init__(
        self,
        *,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._entry: tuple[EgressResponse, float] | None = None

    def get(self) -> EgressResponse | None:
        if self._entry is None:
            return None
        response, stored_at = self._entry
        if self._clock() - stored_at < self._ttl_seconds:
            return response.model_copy(update={"cached": True})
        self._entry = None
        return None

    def set(self, response: EgressResponse) -> None:
        self._entry = (response, self._clock())


class EgressService:
    """Query a fixed upstream; never accepts a caller-supplied URL."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        url: str,
        cache: EgressCache,
    ) -> None:
        self._client = client
        self._url = url
        self._source_url = _public_source_url(url)
        self._cache = cache

    async def check(self) -> EgressResponse:
        cached = self._cache.get()
        if cached is not None:
            return cached

        try:
            response = await self._client.get(self._url, headers={"Accept": "application/json"})
        except httpx.InvalidURL as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "egress probe URL is invalid",
            ) from exc
        except httpx.DecodingError as exc:
            raise ApiError(
                502,
                ErrorCode.PARSE_FAILED,
                "egress probe could not be decoded",
            ) from exc
        except httpx.TimeoutException as exc:
            raise ApiError(
                504,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "egress probe timed out",
            ) from exc
        except httpx.TransportError as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "egress probe request failed",
            ) from exc
        except httpx.HTTPError as exc:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "egress probe request failed",
            ) from exc

        if response.status_code != 200:
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                f"egress probe returned HTTP {response.status_code}",
                upstream_status=response.status_code,
            )
        payload = _parse_payload(response)
        result = EgressResponse(
            ip=payload["ip"],
            country=_optional_text(payload.get("country")),
            region=_optional_text(payload.get("region")),
            source_url=self._source_url,
            fetched_at=datetime.now(UTC),
        )
        logger.info("egress probe completed", extra={"country": result.country})
        self._cache.set(result)
        return result


def _parse_payload(response: httpx.Response) -> dict[str, object]:
    try:
        payload = response.json()
    except httpx.DecodingError as exc:
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            "egress probe could not be decoded",
        ) from exc
    except ValueError as exc:
        raise ApiError(
            502,
            ErrorCode.PARSE_FAILED,
            "egress probe returned invalid JSON",
        ) from exc
    if not isinstance(payload, dict):
        raise ApiError(502, ErrorCode.PARSE_FAILED, "egress probe returned an invalid payload")
    ip = payload.get("ip")
    if not isinstance(ip, str) or not ip.strip():
        raise ApiError(502, ErrorCode.PARSE_FAILED, "egress probe returned no IP address")
    payload["ip"] = ip.strip()
    return payload


def _optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _public_source_url(url: str) -> str:
    """Strip userinfo and query/fragment so deployment credentials never leak."""
    parts = urlsplit(url)
    netloc = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
