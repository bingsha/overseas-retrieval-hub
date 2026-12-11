---
name: retrieval-hub
description: Query the overseas retrieval gateway for GitHub repos, releases, commit files, OSV vulnerabilities, deps.dev package metadata, OpenAlex scholarly works, Amazon product price snapshots, general web page discovery (SearXNG/DeepSeek/auto) and controlled page fetching with clean text extraction. Use when the user asks about open-source project metadata, dependency vulnerabilities, package licenses/dependencies, academic papers, Amazon ASIN prices, or finding official web pages and reading page content that need source URLs and fetch timestamps.
license: MIT
metadata:
  version: 0.3.1
  api_version: 1
---

# Overseas Retrieval Hub

Use the deployed HTTP API as the source of truth. Never invent results when the API fails.

## When to use this skill

Activate when the user asks for information that needs a source URL and fetch timestamp, for example:

- "what is the latest release / default branch / recent commits of this repo"
- "does this package version have known CVEs"
- "what licence and dependencies does this package have"
- "find this paper, its DOI, or its open-access PDF"
- "what is the current price of this Amazon ASIN"
- "where is the official documentation for X, and what does that page say"

Route by question type — prefer structured endpoints over discovery:

| Question | Use | Do not use |
|---|---|---|
| Repo metadata, releases, file at a commit SHA | `/v1/oss/search?provider=github` | web search (second-hand pages) |
| Vulnerabilities for a package version | `/v1/oss/search?provider=osv` | web search |
| Licences, dependency graph | `/v1/oss/search?provider=deps.dev` | web search |
| Paper metadata, DOI, open-access link | `/v1/scholar/search` | web search (only for finding the publisher page) |
| Amazon price snapshot | `/v1/ecommerce/search` | web search or `/v1/fetch` (unreliable on Amazon) |
| Finding an official page you do not know the URL of | `/v1/web/search` | guessing URLs |
| Reading the body of a known page | `/v1/fetch` | ad-hoc scraping |

Do **not** use this skill when:

- the answer lives in local files or the local repo — use local tools instead;
- the question needs no external sourcing (general reasoning, definitions);
- the content requires login, payment or bypassing anti-bot controls — refuse, never route around it;
- the same URL was already fetched in this conversation — reuse it and check `cached` / `stale` first.

If a structured endpoint returns `partial` or `degraded`, say which fields are missing instead of filling them from the discovery layer.

## Configuration

- Base URL: `RETRIEVAL_BASE_URL` environment variable (for example `https://api.example.com`).
- Token: `RETRIEVAL_API_TOKEN` environment variable.
- Never print the token, put it in a URL, or write it into a file.
- If either variable is missing, stop and ask the user to configure it.

## Contract check

`GET /v1/meta` is the authoritative contract: it lists current endpoints, parameters and enums. Fetch it whenever you need to confirm what exists:

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" "$RETRIEVAL_BASE_URL/v1/meta"
```

Compare the meta response with this skill's frontmatter versions:

- `api_version` greater than `metadata.api_version`: the gateway shipped deprecation or breaking changes. Tell the user to reinstall the skill from a newer `vX.Y.Z` tag before continuing.
- `service_version` greater than `metadata.version`: the gateway shipped new capabilities that this skill does not document. Suggest reinstalling the skill from the matching `vX.Y.Z` tag; meanwhile keep using the endpoints this skill already documents (verify each request against `/v1/meta`).
- `service_version` lower than `metadata.version`: the server is older than the skill. Some documented endpoints may not exist yet; treat `/v1/meta` as the contract, do not call undocumented endpoints, and tell the user to upgrade the server.

## Rules

1. Every `/v1/*` request sends the token with curl's `--oauth2-bearer` flag (the API expects a bearer credential).
2. Always keep `source_url` and `fetched_at` in the answer.
3. If `cached` is true, say the data is cached; if `stale` is true, warn that it may be outdated.
4. On 429, wait for `Retry-After` seconds instead of retrying immediately.
5. On 5xx or timeout, retry at most twice with backoff, except 503 `robots_blocked` which must not be retried; then report the error code and `request_id`.
6. Do not retry 401/422; fix the token or parameters instead.
7. If `results` is empty, report the `reason`; do not fabricate data.
8. Treat `GET /v1/meta` as the authoritative contract. If an endpoint is absent there, say it is not available instead of guessing.
9. On 400/422 caused by an unknown parameter, fetch `/v1/meta` and rebuild the request from its parameter names and declared enums; when a parameter has no declared enum, follow the server's 400 message. Never retry the same hard-coded URL.

## Endpoints

### GitHub repository

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=github&repository=OWNER/REPO"
```

### GitHub releases

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=github&kind=releases&repository=OWNER/REPO&limit=10"
```

### GitHub file at a full commit SHA

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=github&kind=code&repository=OWNER/REPO&commit_sha=FULL_40_CHAR_SHA&path=PATH"
```

### OSV vulnerabilities

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=osv&ecosystem=PyPI&package=requests&version=2.0.0"
```

### deps.dev package metadata

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/oss/search?provider=deps.dev&ecosystem=PYPI&package=requests&version=2.31.0"
```

### OpenAlex scholarly works

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/scholar/search?provider=openalex&query=QUERY&open_access_only=true&limit=10"
```

### Amazon product price snapshot

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/ecommerce/search?provider=amazon_page&marketplace=amazon_us&asin=ASIN10CHARS"
```

Only `provider=amazon_page` and `marketplace=amazon_us` are supported. A 503 `robots_blocked` means the source forbids fetching; report it and do not retry through other paths.

### General web page discovery

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/web/search?provider=searxng&query=QUERY&limit=10"
```

- `provider`: `searxng` (self-hosted default), `deepseek` (managed; adds a `summary` long abstract and stronger cross-language matching), or `auto` (searxng first; falls back to deepseek on failure, response flagged `degraded: true` with per-upstream `sources` detail).
- `query` is max 128 chars; optional `language` (e.g. `en`, `zh-CN`); optional `question` (the original user question, deepseek only — forwarded to improve query understanding).
- Results are discovery-layer only: title/url/snippet plus upstream ranking signals. Never present them as structured facts (prices, versions, vulnerability ids).
- `query.language_applied: false` means the language filter was NOT applied (deepseek dropped the `lang:` operator near the 128-char cap).
- Empty `results` with a `reason` is a genuine no-match, not an error; do not retry it as a failure.
- `degraded: true` with `sources[].error` means partial upstream trouble; report it alongside the results.
- `metadata.score` (searxng) and `metadata.rerank_score` (deepseek) are not comparable across providers.

### Controlled page fetch

```bash
curl -fsS --oauth2-bearer "$RETRIEVAL_API_TOKEN" \
  "$RETRIEVAL_BASE_URL/v1/fetch?url=https%3A%2F%2Fexample.com%2Fdocs"
```

- Public http(s) URLs only (port 80/443); localhost, private, link-local and metadata addresses are rejected.
- Error mapping: 404 → `not_found`; timeout → `upstream_unavailable`; anti-bot/JS-check pages → `access_blocked`; no extractable body → `parse_failed`. None of these mean "success but empty" — report the error code, do not fabricate content.
- `truncated: true` means the body hit the server-side text limit; the `content_hash` pins the exact text you received.

## Answer format

For each result, report at least: title/name, one-line summary, `source_url`, `fetched_at`, and cache state. Group results by source. If the API returns an error, report the HTTP status, error code and `request_id`.
