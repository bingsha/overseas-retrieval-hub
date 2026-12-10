"""HTML 提取与拦截页识别的单元测试。"""

from __future__ import annotations

from app.adapters.html_extract import extract_html_page, looks_like_block_page

PAGE = """<!doctype html>
<html><head>
<meta property="og:title" content="OG title">
<meta name="description" content="Meta description">
<link rel="canonical" href="/canonical">
<script>window.secret = "do-not-return";</script>
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Article", "datePublished": "2026-05-02T03:04:05Z"}
</script>
</head>
<body>
<header>site header</header>
<main><p>Main body paragraph with enough words to be extracted.</p></main>
<footer>site footer</footer>
</body></html>"""


def test_extract_prefers_open_graph_and_drops_boilerplate() -> None:
    page = extract_html_page(PAGE, base_url="https://example.com/post", max_text_chars=1000)

    assert page.title == "OG title"
    assert page.description == "Meta description"
    assert page.canonical_url == "https://example.com/canonical"
    assert page.published_at is not None
    assert page.published_at.isoformat() == "2026-05-02T03:04:05+00:00"
    assert "Main body paragraph" in page.text
    assert "site header" not in page.text
    assert "do-not-return" not in page.text
    assert page.text_truncated is False


def test_extract_falls_back_to_json_ld_headline() -> None:
    html = """<html><head><script type="application/ld+json">
    {"@type": "Article", "headline": "LD headline", "description": "LD description"}
    </script></head><body><article>body text</article></body></html>"""

    page = extract_html_page(html, base_url="https://example.com", max_text_chars=100)

    assert page.title == "LD headline"
    assert page.description == "LD description"


def test_extract_truncates_long_text() -> None:
    html = "<html><body><article>" + ("word " * 100) + "</article></body></html>"

    page = extract_html_page(html, base_url="https://example.com", max_text_chars=50)

    assert page.text_truncated is True
    assert len(page.text) <= 50


def test_block_page_detection() -> None:
    assert looks_like_block_page(
        "<html><body>Enable JavaScript and cookies to continue</body></html>", ""
    )
    assert looks_like_block_page("<html><body>Please verify you are human</body></html>", "")


def test_weak_markers_only_trigger_on_short_pages() -> None:
    long_text = "captcha " + ("meaningful content " * 100)

    assert looks_like_block_page("<html>captcha</html>", "captcha") is True
    assert looks_like_block_page("<html>captcha</html>", long_text) is False
