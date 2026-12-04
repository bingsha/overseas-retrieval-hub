"""OpenAlex 适配器测试：字段映射、DOI 归一与去重、OA 链接、缺字段与错误映射。"""

from __future__ import annotations

import httpx
import pytest

from app.adapters.openalex import OpenAlexAdapter
from app.errors import ApiError, ErrorCode

OPENALEX_RESPONSE = {
    "meta": {"count": 4, "page": 1, "per_page": 5},
    "results": [
        {
            "id": "https://openalex.org/W2741809807",
            "doi": "https://doi.org/10.48550/arXiv.1706.03762",
            "title": "Attention Is All You Need",
            "publication_year": 2017,
            "type": "preprint",
            "authorships": [
                {"author": {"display_name": "Ashish Vaswani"}},
                {"author": {"display_name": "Noam Shazeer"}},
            ],
            "open_access": {
                "is_oa": True,
                "oa_url": "https://arxiv.org/abs/1706.03762",
                "oa_status": "green",
            },
            "primary_location": {"landing_page_url": "https://arxiv.org/abs/1706.03762"},
        },
        {
            "id": "https://openalex.org/W2963403868",
            "doi": "https://doi.org/10.1234/journal.1",
            "title": "Attention Is All You Need",
            "publication_year": 2018,
            "type": "article",
            "authorships": [],
            "open_access": {
                "is_oa": False,
                "oa_url": "https://example.com/paywalled.pdf",
                "oa_status": "closed",
            },
            "primary_location": {"landing_page_url": "https://example.com/paywalled.pdf"},
        },
        {
            "id": "https://openalex.org/W999999",
            "doi": "http://dx.doi.org/10.48550/ARXIV.1706.03762",
            "title": "Attention Is All You Need (duplicate)",
            "publication_year": 2017,
            "open_access": {
                "is_oa": True,
                "oa_url": "https://arxiv.org/abs/1706.03762",
            },
        },
        {
            "id": "https://openalex.org/W111111",
            "doi": None,
            "title": "Retrieval augmented generation survey",
            "publication_year": 2020,
            "open_access": {"is_oa": True, "oa_url": "ftp://example.org/paper.pdf"},
        },
    ],
}


async def _no_backoff(_attempt: int) -> None:
    return None


def make_adapter(
    handler,
    *,
    mailto: str | None = "dev@example.com",
) -> tuple[OpenAlexAdapter, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OpenAlexAdapter(client, base_url="https://api.openalex.org", mailto=mailto)
    return adapter, client


async def test_search_maps_works_and_deduplicates_doi() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/works"
        assert request.url.params.get("search") == "retrieval augmented generation"
        assert request.url.params.get("per-page") == "5"
        assert request.url.params.get("filter") == "is_oa:true"
        assert request.url.params.get("mailto") == "dev@example.com"
        return httpx.Response(200, json=OPENALEX_RESPONSE)

    adapter, client = make_adapter(handler)
    async with client:
        results = await adapter.search(
            "retrieval augmented generation",
            open_access_only=True,
            limit=5,
        )

    # 同一 DOI 的重复记录被移除，保留首次出现
    assert len(results) == 3

    first = results[0]
    assert first.source == "openalex"
    assert first.id == "W2741809807"
    assert first.source_url == "https://openalex.org/W2741809807"
    assert first.url == "https://arxiv.org/abs/1706.03762"
    assert first.title == "Attention Is All You Need"
    assert first.doi == "10.48550/arxiv.1706.03762"
    assert first.publication_year == 2017
    assert first.type == "preprint"
    assert first.authors == ["Ashish Vaswani", "Noam Shazeer"]
    assert first.is_open_access is True
    assert first.open_access_url == "https://arxiv.org/abs/1706.03762"
    assert first.metadata.total_count == 4
    assert first.fetched_at.tzinfo is not None

    # 非 OA 记录不能把付费墙 URL 标成开放全文
    assert results[1].is_open_access is False
    assert results[1].open_access_url is None
    assert results[1].doi == "10.1234/journal.1"

    # 非 http/https 的 OA 链接不采信
    assert results[2].doi is None
    assert results[2].open_access_url is None


async def test_search_omits_filter_and_mailto_when_not_requested() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "filter" not in request.url.params
        assert "mailto" not in request.url.params
        return httpx.Response(200, json={"meta": {"count": 0}, "results": []})

    adapter, client = make_adapter(handler, mailto=None)
    async with client:
        results = await adapter.search("rag", open_access_only=False, limit=10)

    assert results == []


async def test_search_rejects_missing_results_field() -> None:
    adapter, client = make_adapter(
        lambda _request: httpx.Response(200, json={"meta": {"count": 0}})
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.search("rag", open_access_only=False, limit=10)

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "results" in error.value.message


async def test_search_rejects_work_without_title() -> None:
    payload = {
        "meta": {"count": 1},
        "results": [{"id": "https://openalex.org/W1", "doi": None}],
    }
    adapter, client = make_adapter(lambda _request: httpx.Response(200, json=payload))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.search("rag", open_access_only=False, limit=10)

    assert error.value.code is ErrorCode.PARSE_FAILED
    assert "title" in error.value.message


async def test_search_maps_rate_limit(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, json={"error": "slow down"})

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.search("rag", open_access_only=False, limit=10)

    assert calls == 3
    assert error.value.status_code == 503
    assert error.value.code is ErrorCode.UPSTREAM_RATE_LIMITED
    assert error.value.upstream_status == 429


async def test_search_maps_server_error(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)

    adapter, client = make_adapter(
        lambda _request: httpx.Response(503, json={"error": "unavailable"})
    )
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.search("rag", open_access_only=False, limit=10)

    assert error.value.status_code == 502
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert error.value.upstream_status == 503


async def test_search_maps_timeout(monkeypatch) -> None:
    monkeypatch.setattr("app.http_client._backoff", _no_backoff)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    adapter, client = make_adapter(handler)
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.search("rag", open_access_only=False, limit=10)

    assert error.value.status_code == 504
    assert error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


async def test_search_rejects_non_json_response() -> None:
    adapter, client = make_adapter(lambda _request: httpx.Response(200, text="<html>nope</html>"))
    async with client:
        with pytest.raises(ApiError) as error:
            await adapter.search("rag", open_access_only=False, limit=10)

    assert error.value.code is ErrorCode.PARSE_FAILED
