"""Async crawler and concurrent document downloader powered by httpx."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from pdf_downloader import __version__
from pdf_downloader.extractor import (
    extract_file_urls,
    extract_page_links,
    filter_urls,
    normalize_extensions,
)
from pdf_downloader.filenames import reserve_output_path, resolve_filename

DEFAULT_USER_AGENT = (
    f"pdf-downloader/{__version__} (+https://github.com/alaminopu/pdf_downloader)"
)
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class FileStatus(str, Enum):
    DOWNLOADED = "downloaded"
    SKIPPED = "skipped"
    FAILED = "failed"
    DRY_RUN = "dry_run"


@dataclass(slots=True)
class FileResult:
    url: str
    status: FileStatus
    path: Path | None = None
    bytes_written: int = 0
    error: str | None = None


@dataclass(slots=True)
class DownloadSummary:
    pages_crawled: int = 0
    discovered: list[str] = field(default_factory=list)
    results: list[FileResult] = field(default_factory=list)
    crawl_errors: list[tuple[str, str]] = field(default_factory=list)

    @property
    def downloaded(self) -> list[FileResult]:
        return [r for r in self.results if r.status == FileStatus.DOWNLOADED]

    @property
    def skipped(self) -> list[FileResult]:
        return [r for r in self.results if r.status == FileStatus.SKIPPED]

    @property
    def failed(self) -> list[FileResult]:
        return [r for r in self.results if r.status == FileStatus.FAILED]

    @property
    def total_bytes(self) -> int:
        return sum(r.bytes_written for r in self.results)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pages_crawled": self.pages_crawled,
            "discovered": len(self.discovered),
            "downloaded": len(self.downloaded),
            "skipped": len(self.skipped),
            "failed": len(self.failed),
            "total_bytes": self.total_bytes,
            "crawl_errors": [
                {"url": url, "error": err} for url, err in self.crawl_errors
            ],
            "files": [
                {
                    "url": r.url,
                    "status": r.status.value,
                    "path": str(r.path) if r.path else None,
                    "bytes": r.bytes_written,
                    "error": r.error,
                }
                for r in self.results
            ],
        }


@dataclass(slots=True)
class DownloadConfig:
    urls: list[str]
    output_dir: Path = Path("downloads")
    extensions: tuple[str, ...] = ("pdf",)
    selector: str | None = None
    depth: int = 0
    max_pages: int = 100
    include: str | None = None
    exclude: str | None = None
    concurrency: int = 5
    delay: float = 0.0
    timeout: float = 30.0
    retries: int = 3
    skip_existing: bool = True
    overwrite: bool = False
    verify_content: bool = True
    verify_ssl: bool = True
    headers: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    cookie_jar: Any = None
    user_agent: str = DEFAULT_USER_AGENT
    dry_run: bool = False


class ProgressHooks:
    """Optional callbacks for reporting crawl and download progress."""

    def on_crawl_page(self, url: str, depth: int, found_count: int) -> None:
        pass

    def on_download_start(self, url: str, filename: str, total_bytes: int | None) -> Any:
        return None

    def on_download_chunk(self, token: Any, chunk_size: int) -> None:
        pass

    def on_download_complete(self, token: Any, result: FileResult) -> None:
        pass


def _is_direct_document_response(
    url: str,
    content_type: str,
    dot_exts: tuple[str, ...],
) -> bool:
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in {"application/pdf", "application/x-pdf", "application/epub+zip"}:
        return True
    if "html" in mime or "xhtml" in mime or "xml" in mime:
        return False
    path_lower = urlparse(url).path.lower()
    return any(path_lower.endswith(ext) for ext in dot_exts)


def _retry_delay(attempt: int, response: httpx.Response | None = None) -> float:
    if response is not None:
        retry_after = response.headers.get("retry-after")
        if retry_after and retry_after.isdigit():
            return min(float(retry_after), 30.0)
    return min(0.5 * (2**attempt), 15.0)


def _validate_document_chunk(
    first_chunk: bytes,
    filename: str,
    content_type: str | None,
) -> str | None:
    """Return an error reason if the downloaded payload does not look like a valid document."""
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    is_pdf = filename.lower().endswith(".pdf") or mime in {"application/pdf", "application/x-pdf"}

    if is_pdf:
        header = first_chunk[:1024]
        if b"%PDF-" not in header:
            if "html" in mime or header.lstrip().lower().startswith((b"<!doctype", b"<html")):
                return "Server returned an HTML page instead of a PDF"
            return "Response does not start with a valid PDF header (%PDF-)"
    elif "html" in mime:
        return f"Server returned HTML ({mime}) instead of a document"

    return None


async def _fetch_page_with_retries(
    client: httpx.AsyncClient,
    url: str,
    retries: int,
) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = await client.get(url)
            if response.status_code in RETRYABLE_STATUS_CODES and attempt < retries:
                await asyncio.sleep(_retry_delay(attempt, response))
                continue
            response.raise_for_status()
            return response
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(_retry_delay(attempt))
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError(f"Failed to fetch {url}")


async def _download_single_file(
    client: httpx.AsyncClient,
    url: str,
    config: DownloadConfig,
    reserved: set[str],
    lock: asyncio.Lock,
    semaphore: asyncio.Semaphore,
    hooks: ProgressHooks,
) -> FileResult:
    async with semaphore:
        if config.delay > 0:
            await asyncio.sleep(config.delay)

        last_error: str | None = None
        for attempt in range(config.retries + 1):
            token: Any = None
            part_path: Path | None = None
            reserved_key: str | None = None
            try:
                async with client.stream("GET", url) as response:
                    if response.status_code in RETRYABLE_STATUS_CODES and attempt < config.retries:
                        await asyncio.sleep(_retry_delay(attempt, response))
                        continue
                    response.raise_for_status()

                    content_type = response.headers.get("content-type")
                    content_disp = response.headers.get("content-disposition")
                    total_header = response.headers.get("content-length")
                    total_bytes = (
                        int(total_header) if total_header and total_header.isdigit() else None
                    )

                    filename = resolve_filename(
                        str(response.url),
                        content_disposition=content_disp,
                        content_type=content_type,
                        extensions=config.extensions,
                    )

                    async with lock:
                        dest_path, should_skip = reserve_output_path(
                            config.output_dir,
                            filename,
                            reserved,
                            skip_existing=config.skip_existing,
                            overwrite=config.overwrite,
                        )
                        if not should_skip:
                            reserved_key = dest_path.name.lower()

                    if should_skip:
                        result = FileResult(
                            url=url,
                            status=FileStatus.SKIPPED,
                            path=dest_path,
                            bytes_written=dest_path.stat().st_size,
                        )
                        hooks.on_download_complete(None, result)
                        return result

                    token = hooks.on_download_start(url, dest_path.name, total_bytes)
                    part_path = dest_path.with_name(f".{dest_path.name}.part")
                    bytes_written = 0
                    validated = not config.verify_content

                    with part_path.open("wb") as fh:
                        async for chunk in response.aiter_bytes(chunk_size=65536):
                            if not chunk:
                                continue
                            if not validated:
                                err = _validate_document_chunk(chunk, dest_path.name, content_type)
                                if err:
                                    raise ValueError(err)
                                validated = True
                            fh.write(chunk)
                            bytes_written += len(chunk)
                            hooks.on_download_chunk(token, len(chunk))

                    if bytes_written == 0:
                        raise ValueError("Server returned an empty file")

                    part_path.replace(dest_path)
                    part_path = None
                    reserved_key = None
                    result = FileResult(
                        url=url,
                        status=FileStatus.DOWNLOADED,
                        path=dest_path,
                        bytes_written=bytes_written,
                    )
                    hooks.on_download_complete(token, result)
                    return result

            except ValueError as exc:
                if part_path and part_path.exists():
                    part_path.unlink(missing_ok=True)
                if reserved_key is not None:
                    async with lock:
                        reserved.discard(reserved_key)
                result = FileResult(url=url, status=FileStatus.FAILED, error=str(exc))
                hooks.on_download_complete(token, result)
                return result
            except (httpx.HTTPStatusError, httpx.TransportError, httpx.TimeoutException) as exc:
                if part_path and part_path.exists():
                    part_path.unlink(missing_ok=True)
                if reserved_key is not None:
                    async with lock:
                        reserved.discard(reserved_key)
                last_error = str(exc)
                retryable = isinstance(exc, (httpx.TransportError, httpx.TimeoutException)) or (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code in RETRYABLE_STATUS_CODES
                )
                if retryable and attempt < config.retries:
                    await asyncio.sleep(_retry_delay(attempt))
                    continue
                result = FileResult(url=url, status=FileStatus.FAILED, error=last_error)
                hooks.on_download_complete(token, result)
                return result
            except Exception as exc:
                if part_path and part_path.exists():
                    part_path.unlink(missing_ok=True)
                if reserved_key is not None:
                    async with lock:
                        reserved.discard(reserved_key)
                result = FileResult(url=url, status=FileStatus.FAILED, error=str(exc))
                hooks.on_download_complete(token, result)
                return result

        result = FileResult(
            url=url,
            status=FileStatus.FAILED,
            error=last_error or "Download failed after retries",
        )
        hooks.on_download_complete(None, result)
        return result


async def run_downloader(
    config: DownloadConfig,
    *,
    hooks: ProgressHooks | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    on_discovered: Callable[[list[str]], None] | None = None,
) -> DownloadSummary:
    """Crawl starting URL(s) and download discovered files concurrently."""
    active_hooks = hooks or ProgressHooks()
    summary = DownloadSummary()
    dot_exts = normalize_extensions(config.extensions)

    headers = {"User-Agent": config.user_agent, **config.headers}
    cookies: Any = config.cookie_jar if config.cookie_jar is not None else config.cookies

    allowed_hosts = {
        urlparse(u).netloc.lower() for u in config.urls if urlparse(u).netloc
    }

    client_kwargs: dict[str, Any] = {
        "headers": headers,
        "cookies": cookies,
        "follow_redirects": True,
        "timeout": httpx.Timeout(config.timeout),
        "verify": config.verify_ssl,
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    async with httpx.AsyncClient(**client_kwargs) as client:
        visited_pages: set[str] = set()
        queue: deque[tuple[str, int]] = deque((u, 0) for u in config.urls)
        discovered_set: set[str] = set()
        discovered_urls: list[str] = []

        def record_file(file_url: str) -> None:
            if file_url not in discovered_set:
                discovered_set.add(file_url)
                discovered_urls.append(file_url)

        while queue and summary.pages_crawled < config.max_pages:
            page_url, current_depth = queue.popleft()
            if page_url in visited_pages:
                continue
            visited_pages.add(page_url)

            # Fast-path: if the starting URL directly points to a target file extension,
            # queue it for download without fetching the whole binary body during crawl.
            path_lower = urlparse(page_url).path.lower()
            if current_depth == 0 and any(path_lower.endswith(ext) for ext in dot_exts):
                record_file(page_url)
                active_hooks.on_crawl_page(page_url, current_depth, 1)
                continue

            if config.delay > 0 and summary.pages_crawled > 0:
                await asyncio.sleep(config.delay)

            try:
                response = await _fetch_page_with_retries(client, page_url, config.retries)
            except Exception as exc:
                summary.crawl_errors.append((page_url, str(exc)))
                continue

            summary.pages_crawled += 1
            final_url = str(response.url)
            content_type = response.headers.get("content-type", "")

            if _is_direct_document_response(final_url, content_type, dot_exts):
                record_file(final_url)
                active_hooks.on_crawl_page(final_url, current_depth, 1)
                continue

            html = response.text
            found = extract_file_urls(
                html,
                final_url,
                extensions=config.extensions,
                css_selector=config.selector,
            )
            for file_url in found:
                record_file(file_url)

            active_hooks.on_crawl_page(final_url, current_depth, len(found))

            if current_depth < config.depth:
                sub_links = extract_page_links(html, final_url, allowed_hosts=allowed_hosts)
                for link in sub_links:
                    if link not in visited_pages:
                        queue.append((link, current_depth + 1))

        filtered = filter_urls(
            discovered_urls,
            include=config.include,
            exclude=config.exclude,
        )
        summary.discovered = filtered

        if on_discovered is not None:
            on_discovered(filtered)

        if config.dry_run or not filtered:
            if config.dry_run:
                summary.results = [
                    FileResult(url=u, status=FileStatus.DRY_RUN) for u in filtered
                ]
            return summary

        config.output_dir.mkdir(parents=True, exist_ok=True)
        reserved: set[str] = set()
        lock = asyncio.Lock()
        semaphore = asyncio.Semaphore(max(1, config.concurrency))

        tasks = [
            _download_single_file(
                client=client,
                url=file_url,
                config=config,
                reserved=reserved,
                lock=lock,
                semaphore=semaphore,
                hooks=active_hooks,
            )
            for file_url in filtered
        ]
        summary.results = list(await asyncio.gather(*tasks))

    return summary
