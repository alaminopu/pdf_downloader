"""Tests for HTML link extraction and URL filtering."""

import pytest

from pdf_downloader.extractor import (
    extract_file_urls,
    extract_page_links,
    filter_urls,
    parse_css_selector,
)

SAMPLE_HTML = """
<!doctype html>
<html>
  <body>
    <a href="/slides/lecture1.pdf">Lecture 1</a>
    <a href="slides/lecture2.PDF?download=1#page=2">Lecture 2</a>
    <a href="https://cdn.otherdomain.org/books/handbook.pdf">External CDN PDF</a>
    <a href="https://cdn.otherdomain.org/books/handbook.epub">EPUB</a>
    <a href="javascript:void(0)">JS</a>
    <a href="mailto:test@example.com">Mail</a>
    <a href="/slides/lecture1.pdf">Duplicate</a>
    <embed src="/viewer/embedded_doc?id=7" type="application/pdf" />
    <iframe src="/pdfjs/web/viewer.html?FILE=/docs/syllabus.pdf"></iframe>
    <object data="/archive/appendix.pdf" type="application/pdf"></object>
    <a href="/week2/">Week 2</a>
    <a href="/book.djvu">DJVU</a>
    <a href="https://other.org/about">Other Site</a>
  </body>
</html>
"""


def test_extract_file_urls_default_pdf():
    urls = extract_file_urls(SAMPLE_HTML, "https://example.com/course/")
    assert urls == [
        "https://example.com/slides/lecture1.pdf",
        "https://example.com/course/slides/lecture2.PDF?download=1",
        "https://cdn.otherdomain.org/books/handbook.pdf",
        "https://example.com/viewer/embedded_doc?id=7",
        "https://example.com/docs/syllabus.pdf",
        "https://example.com/archive/appendix.pdf",
    ]


def test_extract_file_urls_respects_base_href():
    html = '<html><head><base href="https://cdn.example.com/assets/"></head>'
    html += '<body><a href="guide.pdf">Guide</a></body></html>'
    assert extract_file_urls(html, "https://example.com/page") == [
        "https://cdn.example.com/assets/guide.pdf"
    ]


def test_extract_file_urls_multiple_extensions():
    urls = extract_file_urls(SAMPLE_HTML, "https://example.com/course/", extensions=("pdf", "epub"))
    assert "https://cdn.otherdomain.org/books/handbook.epub" in urls
    assert "https://cdn.otherdomain.org/books/handbook.pdf" in urls


def test_extract_file_urls_custom_selector_and_scrapy_attr():
    html = """
    <table><tr><td><a class="dl" href="/files/a.pdf">A</a></td></tr></table>
    <a href="/files/b.pdf">B</a>
    """
    assert extract_file_urls(html, "https://example.com/", css_selector="table a.dl") == [
        "https://example.com/files/a.pdf"
    ]
    assert extract_file_urls(
        html, "https://example.com/", css_selector='table a[href$=".pdf"]::attr(href)'
    ) == ["https://example.com/files/a.pdf"]


def test_parse_css_selector_rejects_invalid():
    with pytest.raises(ValueError):
        parse_css_selector("a[unclosed")
    with pytest.raises(ValueError):
        parse_css_selector("::attr(href)")


def test_extract_page_links_restricts_host_and_skips_custom_extensions():
    links = extract_page_links(
        SAMPLE_HTML,
        "https://example.com/course/",
        allowed_hosts={"example.com"},
        skip_extensions=("djvu",),
    )
    assert links == ["https://example.com/week2/"]


def test_filter_urls_include_and_exclude():
    urls = [
        "https://example.com/chapter-1.pdf",
        "https://example.com/chapter-2-draft.pdf",
        "https://example.com/appendix.pdf",
    ]
    filtered = filter_urls(urls, include=r"chapter-\d+", exclude="draft")
    assert filtered == ["https://example.com/chapter-1.pdf"]
