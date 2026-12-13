"""Tests for async crawling and downloading with httpx.MockTransport."""

from pathlib import Path

import httpx
import pytest

from pdf_downloader.downloader import DownloadConfig, FileStatus, run_downloader

FAKE_PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
FAKE_EPUB = b"PK\x03\x04fake-epub-bytes"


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

    # Second run skips existing files
    second = await run_downloader(config, transport=httpx.MockTransport(handler))
    assert len(second.downloaded) == 0
    assert len(second.skipped) == 2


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
async def test_retries_transient_503_and_preserves_filename(tmp_path: Path):
    attempts = {"pdf": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://example.com/":
            return httpx.Response(
                200, text='<a href="/flaky.pdf">Flaky</a>', headers={"content-type": "text/html"}
            )
        attempts["pdf"] += 1
        if attempts["pdf"] == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=FAKE_PDF, headers={"content-type": "application/pdf"})

    config = DownloadConfig(urls=["https://example.com/"], output_dir=tmp_path, retries=2)
    summary = await run_downloader(config, transport=httpx.MockTransport(handler))

    assert attempts["pdf"] == 2
    assert len(summary.downloaded) == 1
    assert (tmp_path / "flaky.pdf").exists()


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
