---
name: retrieval-hub
description: Query the overseas retrieval gateway for GitHub repos, releases, commit files, OSV vulnerabilities, deps.dev package metadata and OpenAlex scholarly works. Use when the user asks about open-source project metadata, dependency vulnerabilities, package licenses/dependencies, or academic papers that need source URLs and fetch timestamps.
license: MIT
---

# Overseas Retrieval Hub

Use the deployed HTTP API as the source of truth. Never invent results when the API fails.

## Configuration

- Base URL: `RETRIEVAL_BASE_URL` environment variable (for example `https://api.example.com`).
- Token: `RETRIEVAL_API_TOKEN` environment variable.
- Never print the token, put it in a URL, or write it into a file.
- If either variable is missing, stop and ask the user to configure it.

## Rules

1. Every `/v1/*` request sends the token with curl's `--oauth2-bearer` flag (the API expects a bearer credential).
2. Always keep `source_url` and `fetched_at` in the answer.
3. If `cached` is true, say the data is cached; if `stale` is true, warn that it may be outdated.
4. On 429, wait for `Retry-After` seconds instead of retrying immediately.
5. On 5xx or timeout, retry at most twice with backoff; then report the error code and `request_id`.
6. Do not retry 401/422; fix the token or parameters instead.
7. If `results` is empty, report the `reason`; do not fabricate data.
8. `/v1/ecommerce/search` is not implemented yet. Say so instead of guessing.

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

## Answer format

For each result, report at least: title/name, one-line summary, `source_url`, `fetched_at`, and cache state. Group results by source. If the API returns an error, report the HTTP status, error code and `request_id`.
