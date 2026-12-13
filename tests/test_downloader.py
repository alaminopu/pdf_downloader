"""Tests for async crawling and downloading with httpx.MockTransport."""

import hashlib
import json
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from pdf_downloader.downloader import (
    DownloadConfig,
    FileStatus,
    ProgressHooks,
    run_downloader,
    write_manifest,
)

FAKE_PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
FAKE_EPUB = b"PK\x03\x04fake-epub-bytes"


class _ChunkedStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], fail_after: int | None = None) -> None:
        self._chunks = chunks
        self._fail_after = fail_after

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for idx, chunk in enumerate(self._chunks):
            if self._fail_after is not None and idx == self._fail_after:
                raise httpx.ReadError("simulated mid-stream reset")
            yield chunk


@pytest.mark.asyncio
async def test_download_from_page_including_external_cdn(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://example.com/slides/":
            html = (
                '<a href="/files/week%201.pdf">W1</a>'
                '<a href="https://cdn.example.org/week2.pdf?sig=xyz">W2</a>'
            )
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})
        if url == "https://example.com/files/week%201.pdf":
            return httpx.Response(
                200, content=FAKE_PDF, headers={"content-type": "application/pdf"}
            )
        if url == "https://cdn.example.org/week2.pdf?sig=xyz":
            return httpx.Response(
                200,
                content=FAKE_PDF,
                headers={
                    "content-type": "application/pdf",
                    "content-disposition": 'attachment; filename="Week 2 Final.pdf"',
                },
            )
        return httpx.Response(404)

    config = DownloadConfig(urls=["https://example.com/slides/"], output_dir=tmp_path)
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))

    assert summary.pages_crawled == 1
    assert len(summary.downloaded) == 2
    assert len(summary.failed) == 0
    assert (tmp_path / "week 1.pdf").read_bytes() == FAKE_PDF
    assert (tmp_path / "Week 2 Final.pdf").read_bytes() == FAKE_PDF


@pytest.mark.asyncio
async def test_cross_origin_credentials_are_not_leaked(tmp_path: Path):
    seen_headers: dict[str, dict[str, str]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_headers[url] = {k.lower(): v for k, v in request.headers.items()}

        if url == "https://portal.example.com/docs/":
            html = (
                '<a href="https://portal.example.com/internal.pdf">Internal</a>'
                '<a href="https://cdn.thirdparty.net/public.pdf">CDN</a>'
                '<a href="https://portal.example.com/redirect-out.pdf">Redirect</a>'
                '<a href="http://portal.example.com/downgrade.pdf">HTTP Downgrade</a>'
            )
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})
        if url == "https://portal.example.com/redirect-out.pdf":
            return httpx.Response(
                302, headers={"location": "https://s3.thirdparty.net/signed.pdf"}
            )
        return httpx.Response(200, content=FAKE_PDF, headers={"content-type": "application/pdf"})

    config = DownloadConfig(
        urls=["https://portal.example.com/docs/"],
        output_dir=tmp_path,
        headers={
            "Authorization": "Bearer TOP_SECRET",
            "X-API-Key": "secret-key",
            "User-Agent": "custom-agent/1.0",
        },
        cookies={"session": "secret-cookie"},
    )
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert len(summary.downloaded) == 4

    # Same-origin HTTPS gets credentials
    internal = seen_headers["https://portal.example.com/internal.pdf"]
    assert internal["authorization"] == "Bearer TOP_SECRET"
    assert internal["x-api-key"] == "secret-key"
    assert "session=secret-cookie" in internal.get("cookie", "")
    assert internal["user-agent"] == "custom-agent/1.0"

    # External CDN, cross-origin redirect target, and HTTPS->HTTP downgrade MUST NOT get credentials
    for untrusted in (
        "https://cdn.thirdparty.net/public.pdf",
        "https://s3.thirdparty.net/signed.pdf",
        "http://portal.example.com/downgrade.pdf",
    ):
        hdrs = seen_headers[untrusted]
        assert "authorization" not in hdrs, f"Authorization leaked to {untrusted}"
        assert "x-api-key" not in hdrs, f"X-API-Key leaked to {untrusted}"
        assert (
            "session=secret-cookie" not in hdrs.get("cookie", "")
        ), f"Cookie leaked to {untrusted}"
        assert hdrs["user-agent"] == "custom-agent/1.0"


@pytest.mark.asyncio
async def test_recursive_crawl_depth_and_resume_skip(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://example.com/course/":
            return httpx.Response(
                200,
                text='<a href="/course/mod1">Module 1</a><a href="/a.pdf">A</a>',
                headers={"content-type": "text/html"},
            )
        if url == "https://example.com/course/mod1":
            return httpx.Response(
                200,
                text='<a href="/b.pdf">B</a><a href="/course/mod2">Too Deep</a>',
                headers={"content-type": "text/html"},
            )
        if url in {"https://example.com/a.pdf", "https://example.com/b.pdf"}:
            return httpx.Response(
                200, content=FAKE_PDF, headers={"content-type": "application/pdf"}
            )
        return httpx.Response(404)

    config = DownloadConfig(urls=["https://example.com/course/"], output_dir=tmp_path, depth=1)
    first = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert first.pages_crawled == 2
    assert len(first.downloaded) == 2
    assert first.total_bytes == len(FAKE_PDF) * 2

    # Second run skips existing files and reports 0 bytes downloaded
    second = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert len(second.downloaded) == 0
    assert len(second.skipped) == 2
    assert second.total_bytes == 0


@pytest.mark.asyncio
async def test_redirect_to_www_allows_recursive_crawl(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://example.com/course/":
            return httpx.Response(301, headers={"location": "https://www.example.com/course/"})
        if url == "https://www.example.com/course/":
            return httpx.Response(
                200,
                text='<a href="/course/week1">Week 1</a>',
                headers={"content-type": "text/html"},
            )
        if url == "https://www.example.com/course/week1":
            return httpx.Response(
                200, text='<a href="/files/w1.pdf">W1</a>', headers={"content-type": "text/html"}
            )
        if url == "https://www.example.com/files/w1.pdf":
            return httpx.Response(
                200, content=FAKE_PDF, headers={"content-type": "application/pdf"}
            )
        return httpx.Response(404)

    config = DownloadConfig(urls=["https://example.com/course/"], output_dir=tmp_path, depth=1)
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert len(summary.downloaded) == 1
    assert (tmp_path / "w1.pdf").exists()


@pytest.mark.asyncio
async def test_max_pages_enforced_when_crawl_pages_fail(tmp_path: Path):
    fetches = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        fetches["count"] += 1
        if str(request.url) == "https://example.com/":
            links = "".join(f'<a href="/broken-{i}">B{i}</a>' for i in range(20))
            return httpx.Response(200, text=links, headers={"content-type": "text/html"})
        return httpx.Response(404)

    config = DownloadConfig(
        urls=["https://example.com/"], output_dir=tmp_path, depth=1, max_pages=3, retries=0
    )
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert fetches["count"] == 3
    assert len(summary.crawl_errors) == 2


@pytest.mark.asyncio
async def test_split_pdf_header_chunks_and_midstream_retry(tmp_path: Path):
    attempts = {"count": 0}
    retries_recorded: list[Any] = []

    class _TrackingHooks(ProgressHooks):
        def on_download_start(self, url: str, filename: str, total_bytes: int | None) -> Any:
            return f"tok-{attempts['count']}"

        def on_download_retry(self, token: Any) -> None:
            retries_recorded.append(token)

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://example.com/":
            return httpx.Response(
                200, text='<a href="/split.pdf">Split</a>', headers={"content-type": "text/html"}
            )
        attempts["count"] += 1
        # Split %PDF- across tiny 2-byte chunks; fail mid-stream on attempt 1
        chunks = [b"%P", b"DF", b"-1.7\nbody\n%%EOF\n"]
        fail_at = 2 if attempts["count"] == 1 else None
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            stream=_ChunkedStream(chunks, fail_after=fail_at),
        )

    config = DownloadConfig(urls=["https://example.com/"], output_dir=tmp_path, retries=2)
    summary = await run_downloader(
        config, hooks=_TrackingHooks(), transport=httpx.MockTransport(handler)
    )

    assert attempts["count"] == 2
    assert len(retries_recorded) == 1
    assert len(summary.downloaded) == 1
    assert (tmp_path / "split.pdf").read_bytes() == b"%PDF-1.7\nbody\n%%EOF\n"
    # No leftover .part files
    assert [p.name for p in tmp_path.iterdir()] == ["split.pdf"]


@pytest.mark.asyncio
async def test_rejects_html_masquerading_as_pdf(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://example.com/":
            return httpx.Response(
                200,
                text='<a href="/login-gated.pdf">PDF</a>',
                headers={"content-type": "text/html"},
            )
        return httpx.Response(
            200,
            text="<html><body>Please log in</body></html>",
            headers={"content-type": "text/html"},
        )

    config = DownloadConfig(urls=["https://example.com/"], output_dir=tmp_path, retries=0)
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))

    assert len(summary.downloaded) == 0
    assert len(summary.failed) == 1
    assert "HTML" in (summary.failed[0].error or "")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_ext_zip_ignores_pdf_direct_response(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=FAKE_PDF, headers={"content-type": "application/pdf"})

    config = DownloadConfig(
        urls=["https://example.com/download?id=1"], output_dir=tmp_path, extensions=("zip",)
    )
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert summary.discovered == []
    assert len(summary.downloaded) == 0


@pytest.mark.asyncio
async def test_direct_pdf_url_and_dry_run(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=FAKE_PDF, headers={"content-type": "application/pdf"})

    dry_cfg = DownloadConfig(
        urls=["https://example.com/paper.pdf"], output_dir=tmp_path, dry_run=True
    )
    dry_summary = await run_downloader(dry_cfg, transport=httpx.MockTransport(handler))
    assert dry_summary.discovered == ["https://example.com/paper.pdf"]
    assert dry_summary.results[0].status == FileStatus.DRY_RUN
    assert list(tmp_path.iterdir()) == []

    real_cfg = DownloadConfig(urls=["https://example.com/paper.pdf"], output_dir=tmp_path)
    real_summary = await run_downloader(real_cfg, transport=httpx.MockTransport(handler))
    assert len(real_summary.downloaded) == 1
    assert (tmp_path / "paper.pdf").read_bytes() == FAKE_PDF


@pytest.mark.asyncio
async def test_multi_extension_epub_download(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://example.com/books/":
            return httpx.Response(
                200,
                text='<a href="/b1.epub">Book</a>',
                headers={"content-type": "text/html"},
            )
        return httpx.Response(
            200, content=FAKE_EPUB, headers={"content-type": "application/epub+zip"}
        )

    config = DownloadConfig(
        urls=["https://example.com/books/"],
        output_dir=tmp_path,
        extensions=("pdf", "epub"),
    )
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert len(summary.downloaded) == 1
    assert (tmp_path / "b1.epub").read_bytes() == FAKE_EPUB


@pytest.mark.asyncio
async def test_keep_structure_permissions_sha256_and_manifest(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://example.com/course/":
            html = (
                '<a href="/week1/slides.pdf">W1</a>'
                '<a href="/week2/slides.pdf">W2</a>'
            )
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})
        return httpx.Response(200, content=FAKE_PDF, headers={"content-type": "application/pdf"})

    config = DownloadConfig(
        urls=["https://example.com/course/"],
        output_dir=tmp_path,
        keep_structure=True,
    )
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert len(summary.downloaded) == 2

    p1 = tmp_path / "example.com" / "week1" / "slides.pdf"
    p2 = tmp_path / "example.com" / "week2" / "slides.pdf"
    assert p1.read_bytes() == FAKE_PDF
    assert p2.read_bytes() == FAKE_PDF

    # Verify non-0600 standard file mode on POSIX (group/other readable unless umask restricts)
    if os.name != "nt":
        mode = stat.S_IMODE(p1.stat().st_mode)
        assert mode & stat.S_IRUSR
        assert mode & stat.S_IWUSR
        # NamedTemporaryFile default was 0600; verify group-read bit when umask allows it
        assert mode != 0o600 or (os.umask(0o022) and False)

    expected_sha = hashlib.sha256(FAKE_PDF).hexdigest()
    assert all(r.sha256 == expected_sha for r in summary.downloaded)

    manifest_path = tmp_path / "manifest.json"
    write_manifest(summary, manifest_path)
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["downloaded"] == 2
    assert data["files"][0]["sha256"] == expected_sha


@pytest.mark.asyncio
async def test_min_size_and_max_size_guards(tmp_path: Path):
    big_pdf = b"%PDF-1.7\n" + (b"x" * 2000)
    small_pdf = b"%PDF-1.7\nok"
    just_right = b"%PDF-1.7\n" + (b"y" * 200)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://example.com/":
            html = (
                '<a href="/big.pdf">Big</a>'
                '<a href="/big_stream.pdf">Big Stream</a>'
                '<a href="/small.pdf">Small</a>'
                '<a href="/good.pdf">Good</a>'
            )
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})
        if url.endswith("/big.pdf"):
            return httpx.Response(
                200,
                content=big_pdf,
                headers={"content-type": "application/pdf", "content-length": str(len(big_pdf))},
            )
        if url.endswith("/big_stream.pdf"):
            # Omit Content-Length to test mid-stream enforcement
            return httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                stream=_ChunkedStream([big_pdf[:500], big_pdf[500:]]),
            )
        if url.endswith("/small.pdf"):
            return httpx.Response(
                200, content=small_pdf, headers={"content-type": "application/pdf"}
            )
        return httpx.Response(
            200, content=just_right, headers={"content-type": "application/pdf"}
        )

    config = DownloadConfig(
        urls=["https://example.com/"],
        output_dir=tmp_path,
        min_size=50,
        max_size=1000,
    )
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert len(summary.downloaded) == 1
    assert len(summary.skipped) == 3
    assert len(summary.failed) == 0
    assert [p.name for p in tmp_path.iterdir()] == ["good.pdf"]


@pytest.mark.asyncio
async def test_js_renderer_hook_extracts_dynamic_links(tmp_path: Path):
    class _FakeJsRenderer:
        async def fetch_html(self, url: str) -> tuple[str, str]:
            return url, '<div id="app"><a href="/dynamic.pdf">Dynamic</a></div>'

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://spa.example.com/dynamic.pdf":
            return httpx.Response(
                200, content=FAKE_PDF, headers={"content-type": "application/pdf"}
            )
        return httpx.Response(404)

    config = DownloadConfig(urls=["https://spa.example.com/"], output_dir=tmp_path, use_js=True)
    summary = await run_downloader(
        config,
        transport=httpx.MockTransport(handler),
        js_renderer=_FakeJsRenderer(),  # type: ignore[arg-type]
    )
    assert len(summary.downloaded) == 1
    assert (tmp_path / "dynamic.pdf").read_bytes() == FAKE_PDF
