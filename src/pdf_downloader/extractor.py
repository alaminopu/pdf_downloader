"""HTML link and embedded-document extraction utilities."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urldefrag, urljoin, urlparse

import soupsieve
from bs4 import BeautifulSoup

# Scrapy-style `selector::attr(href)` compatibility
_SCRAPY_ATTR_RE = re.compile(r"::attr\(\s*([a-zA-Z0-9_-]+)\s*\)\s*$")

_IGNORED_SCHEMES = {"javascript", "mailto", "tel", "data", "blob", "about"}

_NON_HTML_EXTENSIONS = {
    ".pdf",
    ".epub",
    ".mobi",
    ".zip",
    ".tar",
    ".gz",
    ".bz2",
    ".xz",
    ".7z",
    ".rar",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".mp3",
    ".mp4",
    ".wav",
    ".mov",
    ".avi",
    ".mkv",
    ".webm",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".csv",
    ".css",
    ".js",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".exe",
    ".dmg",
    ".pkg",
    ".deb",
    ".rpm",
}

_VIEWER_QUERY_KEYS = {"file", "url", "pdf", "src", "document", "doc"}


def normalize_extensions(extensions: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Normalize file extensions into lowercase dot-prefixed tuples (e.g., ('.pdf',))."""
    result: list[str] = []
    for ext in extensions:
        cleaned = ext.strip().lower().lstrip(".")
        if cleaned and f".{cleaned}" not in result:
            result.append(f".{cleaned}")
    return tuple(result) or (".pdf",)


def parse_css_selector(css_selector: str) -> tuple[str, str | None]:
    """Split an optional Scrapy-style ``::attr(name)`` suffix and validate the CSS selector."""
    selector = css_selector.strip()
    attr_name: str | None = None
    attr_match = _SCRAPY_ATTR_RE.search(selector)
    if attr_match:
        attr_name = attr_match.group(1)
        selector = selector[: attr_match.start()].strip()

    if not selector:
        raise ValueError("CSS selector cannot be empty")

    try:
        soupsieve.compile(selector)
    except soupsieve.SelectorSyntaxError as exc:
        raise ValueError(f"Invalid CSS selector '{css_selector}': {exc}") from exc

    return selector, attr_name


def _effective_base_url(soup: BeautifulSoup, page_url: str) -> str:
    base_tag = soup.find("base", href=True)
    if base_tag:
        href = base_tag.get("href")
        if isinstance(href, str) and href.strip():
            resolved = _resolve_http_url(page_url, href)
            if resolved:
                return resolved
    return page_url


def _resolve_http_url(base_url: str, raw_url: str | None) -> str | None:
    if not raw_url:
        return None
    stripped = raw_url.strip()
    if not stripped or stripped.startswith("#"):
        return None
    parsed_raw = urlparse(stripped)
    if parsed_raw.scheme and parsed_raw.scheme.lower() in _IGNORED_SCHEMES:
        return None
    joined = urljoin(base_url, stripped)
    clean, _ = urldefrag(joined)
    parsed = urlparse(clean)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    return clean


def _matches_extension(url: str, dot_exts: tuple[str, ...]) -> bool:
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in dot_exts)


def _extract_embedded_viewer_url(url: str, base_url: str, dot_exts: tuple[str, ...]) -> str | None:
    """Extract target document URL from PDF.js-style viewer links like viewer.html?file=doc.pdf."""
    parsed = urlparse(url)
    if not parsed.query:
        return None
    params = parse_qs(parsed.query)
    for key, values in params.items():
        if key.lower() not in _VIEWER_QUERY_KEYS:
            continue
        for value in values:
            resolved = _resolve_http_url(url, value) or _resolve_http_url(base_url, value)
            if resolved and _matches_extension(resolved, dot_exts):
                return resolved
    return None


def extract_file_urls(
    html: str,
    base_url: str,
    *,
    extensions: tuple[str, ...] = ("pdf",),
    css_selector: str | None = None,
) -> list[str]:
    """Extract deduplicated document URLs from an HTML page."""
    dot_exts = normalize_extensions(extensions)
    soup = BeautifulSoup(html, "html.parser")
    effective_base = _effective_base_url(soup, base_url)
    seen: set[str] = set()
    urls: list[str] = []

    def add(candidate: str | None) -> None:
        if candidate and candidate not in seen:
            seen.add(candidate)
            urls.append(candidate)

    if css_selector:
        selector, attr_name = parse_css_selector(css_selector)
        for elem in soup.select(selector):
            raw = (
                elem.get(attr_name)
                if attr_name
                else (elem.get("href") or elem.get("src") or elem.get("data"))
            )
            if isinstance(raw, str):
                add(_resolve_http_url(effective_base, raw))
        return urls

    # Default smart extraction across anchors and embedded documents
    tag_attrs = (
        ("a", "href"),
        ("embed", "src"),
        ("iframe", "src"),
        ("object", "data"),
        ("source", "src"),
    )

    wants_pdf = ".pdf" in dot_exts

    for tag_name, attr in tag_attrs:
        for elem in soup.find_all(tag_name):
            raw = elem.get(attr)
            if not isinstance(raw, str):
                continue
            resolved = _resolve_http_url(effective_base, raw)
            if not resolved:
                continue

            if _matches_extension(resolved, dot_exts):
                add(resolved)
                continue

            # Handle <embed type="application/pdf" src="/view?id=123"> (Issue #1)
            elem_type = elem.get("type")
            if (
                wants_pdf
                and tag_name in {"embed", "object", "source"}
                and isinstance(elem_type, str)
                and "pdf" in elem_type.lower()
            ):
                add(resolved)
                continue

            # Handle PDF.js / viewer URLs like viewer.html?file=/docs/slides.pdf
            viewer_target = _extract_embedded_viewer_url(resolved, effective_base, dot_exts)
            if viewer_target:
                add(viewer_target)

    return urls


def extract_page_links(
    html: str,
    base_url: str,
    *,
    allowed_hosts: set[str] | None = None,
    skip_extensions: tuple[str, ...] = (),
) -> list[str]:
    """Extract HTML page links for recursive crawling."""
    soup = BeautifulSoup(html, "html.parser")
    effective_base = _effective_base_url(soup, base_url)
    extra_exts = normalize_extensions(skip_extensions) if skip_extensions else ()
    ignored_exts = _NON_HTML_EXTENSIONS | set(extra_exts)
    seen: set[str] = set()
    links: list[str] = []

    for elem in soup.find_all("a", href=True):
        raw = elem.get("href")
        if not isinstance(raw, str):
            continue
        resolved = _resolve_http_url(effective_base, raw)
        if not resolved or resolved in seen:
            continue
        parsed = urlparse(resolved)
        host = parsed.netloc.lower()
        if allowed_hosts is not None and host not in allowed_hosts:
            continue
        path_lower = parsed.path.lower()
        if any(path_lower.endswith(ext) for ext in ignored_exts):
            continue
        seen.add(resolved)
        links.append(resolved)

    return links


def filter_urls(
    urls: list[str],
    *,
    include: str | None = None,
    exclude: str | None = None,
) -> list[str]:
    """Filter URLs using optional case-insensitive regex include/exclude patterns."""
    include_re = re.compile(include, re.IGNORECASE) if include else None
    exclude_re = re.compile(exclude, re.IGNORECASE) if exclude else None

    result: list[str] = []
    for url in urls:
        if include_re and not include_re.search(url):
            continue
        if exclude_re and exclude_re.search(url):
            continue
        result.append(url)
    return result
