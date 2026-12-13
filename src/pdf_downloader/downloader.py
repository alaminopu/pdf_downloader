"""Async crawler and concurrent document downloader powered by httpx."""

from __future__ import annotations

import asyncio
import email.utils
import hashlib
import http.cookiejar
import json
import os
import tempfile
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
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
from pdf_downloader.filenames import (
    extension_from_content_type,
    reserve_output_path,
    resolve_filename,
    resolve_output_subdir,
)
from pdf_downloader.js_renderer import JsPageRenderer

DEFAULT_USER_AGENT = (
    f"pdf-downloader/{__version__} (+https://github.com/alaminopu/pdf_downloader)"
)
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_HTML_BYTES = 15 * 1024 * 1024  # 15 MiB safety cap for HTML page crawling
PDF_PROBE_BYTES = 1024

_HTML_LIKE_MIMES = {
    "",
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/xml",
    "text/xml",
}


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
    sha256: str | None = None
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
        return sum(r.bytes_written for r in self.downloaded)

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
                    "sha256": r.sha256,
                    "error": r.error,
                }
                for r in self.results
            ],
        }


def write_manifest(summary: DownloadSummary, manifest_path: Path) -> None:
    """Write a JSON manifest mapping downloaded files to their source URLs and SHA-256 hashes."""
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "version": __version__,
        **summary.to_dict(),
    }
    manifest_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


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
    keep_structure: bool = False
    min_size: int | None = None
    max_size: int | None = None
    use_js: bool = False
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

    def on_download_retry(self, token: Any) -> None:
        pass

    def on_download_complete(self, token: Any, result: FileResult) -> None:
        pass


class _RateLimiter:
    """Shared async rate limiter that spaces request starts across concurrent workers."""

    def __init__(self, delay: float) -> None:
        self._delay = delay
        self._lock = asyncio.Lock()
        self._next_allowed = 0.0

    async def acquire(self) -> None:
        if self._delay <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            if now < self._next_allowed:
                await asyncio.sleep(self._next_allowed - now)
                now = time.monotonic()
            self._next_allowed = now + self._delay


def _default_file_mode() -> int:
    """Return standard user-readable file permissions respecting the current process umask."""
    if os.name == "nt":
        return 0o644
    current_umask = os.umask(0o022)
    os.umask(current_umask)
    return 0o666 & ~current_umask


def _make_origin_header_hook(
    scoped_headers: dict[str, str],
    trusted_origins: set[tuple[str, str]],
) -> Callable[[httpx.Request], Any]:
    """Attach custom headers only to trusted starting origins and strip them on redirects."""
    scoped_lower = {k.lower() for k in scoped_headers} | {
        "authorization",
        "proxy-authorization",
    }

    async def _on_request(request: httpx.Request) -> None:
        origin = (request.url.scheme.lower(), request.url.netloc.decode("ascii").lower())
        if origin in trusted_origins:
            for key, value in scoped_headers.items():
                request.headers[key] = value
        else:
            for header_key in list(request.headers.keys()):
                if header_key.lower() in scoped_lower:
                    del request.headers[header_key]

    return _on_request


def _build_scoped_cookies(config: DownloadConfig) -> httpx.Cookies:
    """Scope inline cookies strictly to the starting URLs' hosts (and HTTPS when applicable)."""
    jar = http.cookiejar.CookieJar()

    if config.cookie_jar is not None:
        source_jar = (
            config.cookie_jar.jar
            if isinstance(config.cookie_jar, httpx.Cookies)
            else config.cookie_jar
        )
        for cookie in source_jar:
            jar.set_cookie(cookie)

    if config.cookies:
        seen_hosts: set[tuple[str, str]] = set()
        for url in config.urls:
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            scheme = parsed.scheme.lower()
            if not host or (scheme, host) in seen_hosts:
                continue
            seen_hosts.add((scheme, host))
            is_secure = scheme == "https"
            for name, value in config.cookies.items():
                cookie = http.cookiejar.Cookie(
                    version=0,
                    name=name,
                    value=value,
                    port=None,
                    port_specified=False,
                    domain=host,
                    domain_specified=False,
                    domain_initial_dot=False,
                    path="/",
                    path_specified=True,
                    secure=is_secure,
                    expires=None,
                    discard=True,
                    comment=None,
                    comment_url=None,
                    rest={},
                    rfc2109=False,
                )
                jar.set_cookie(cookie)

    return httpx.Cookies(jar)


def _split_headers(config: DownloadConfig) -> tuple[str, dict[str, str]]:
    """Extract global User-Agent (case-insensitively) and separate origin-scoped headers."""
    user_agent = config.user_agent
    scoped: dict[str, str] = {}
    for key, value in config.headers.items():
        if key.lower() == "user-agent":
            user_agent = value
        else:
            scoped[key] = value
    return user_agent, scoped


def _is_direct_document_response(
    url: str,
    content_type: str,
    dot_exts: tuple[str, ...],
) -> bool:
    mime = content_type.split(";", 1)[0].strip().lower()
    ct_ext = extension_from_content_type(mime)
    if ct_ext and ct_ext in dot_exts:
        return True
    if mime in _HTML_LIKE_MIMES and mime != "":
        return False
    path_lower = urlparse(url).path.lower()
    return any(path_lower.endswith(ext) for ext in dot_exts)


def _retry_delay(attempt: int, response: httpx.Response | None = None) -> float:
    if response is not None:
        retry_after = (response.headers.get("retry-after") or "").strip()
        if retry_after:
            if retry_after.isdigit():
                return min(float(retry_after), 30.0)
            try:
                target_dt = email.utils.parsedate_to_datetime(retry_after)
                if target_dt.tzinfo is None:
                    target_dt = target_dt.replace(tzinfo=timezone.utc)
                delta = (target_dt - datetime.now(timezone.utc)).total_seconds()
                if delta > 0:
                    return min(delta, 30.0)
            except (TypeError, ValueError, OverflowError):
                pass
    return min(0.5 * (2**attempt), 15.0)


def _validate_document_chunk(
    probe: bytes,
    filename: str,
    content_type: str | None,
) -> str | None:
    """Return an error reason if the downloaded payload does not look like a valid document."""
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    is_pdf = filename.lower().endswith(".pdf") or mime in {"application/pdf", "application/x-pdf"}

    if is_pdf:
        header = probe[:PDF_PROBE_BYTES]
        if b"%PDF-" not in header:
            if "html" in mime or header.lstrip().lower().startswith((b"<!doctype", b"<html")):
                return "Server returned an HTML page instead of a PDF"
            return "Response does not start with a valid PDF header (%PDF-)"
    elif "html" in mime:
        return f"Server returned HTML ({mime}) instead of a document"

    return None


@dataclass(slots=True)
class _PageFetchResult:
    kind: str  # "html" | "direct" | "skip"
    final_url: str
    html: str = ""


class _SkipBySize(Exception):
    """Internal control-flow signal when a file is skipped due to --min-size / --max-size."""


async def _fetch_page_with_retries(
    client: httpx.AsyncClient,
    url: str,
    dot_exts: tuple[str, ...],
    retries: int,
    rate_limiter: _RateLimiter,
    js_renderer: JsPageRenderer | None = None,
) -> _PageFetchResult:
    if js_renderer is not None:
        await rate_limiter.acquire()
        final_url, html = await js_renderer.fetch_html(url)
        return _PageFetchResult(kind="html", final_url=final_url, html=html)

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        retry_wait: float | None = None
        try:
            await rate_limiter.acquire()
            async with client.stream("GET", url) as response:
                if response.status_code in RETRYABLE_STATUS_CODES and attempt < retries:
                    retry_wait = _retry_delay(attempt, response)
                else:
                    response.raise_for_status()
                    final_url = str(response.url)
                    content_type = response.headers.get("content-type", "")

                    if _is_direct_document_response(final_url, content_type, dot_exts):
                        return _PageFetchResult(kind="direct", final_url=final_url)

                    mime = content_type.split(";", 1)[0].strip().lower()
                    if mime not in _HTML_LIKE_MIMES:
                        return _PageFetchResult(kind="skip", final_url=final_url)

                    chunks = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        remaining = MAX_HTML_BYTES - len(chunks)
                        if remaining <= 0:
                            break
                        chunks.extend(chunk[:remaining])

                    encoding = response.encoding or "utf-8"
                    try:
                        html = chunks.decode(encoding, errors="replace")
                    except LookupError:
                        html = chunks.decode("utf-8", errors="replace")
                    return _PageFetchResult(kind="html", final_url=final_url, html=html)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            last_exc = exc
            if attempt < retries:
                retry_wait = _retry_delay(attempt)
            else:
                raise

        if retry_wait is not None:
            await asyncio.sleep(retry_wait)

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
    rate_limiter: _RateLimiter,
    file_mode: int,
    hooks: ProgressHooks,
) -> FileResult:
    async with semaphore:
        last_error: str | None = None
        for attempt in range(config.retries + 1):
            token: Any = None
            part_path: Path | None = None
            reserved_key: str | None = None
            retry_wait: float | None = None
            try:
                await rate_limiter.acquire()
                async with client.stream("GET", url) as response:
                    if response.status_code in RETRYABLE_STATUS_CODES and attempt < config.retries:
                        retry_wait = _retry_delay(attempt, response)
                    else:
                        response.raise_for_status()

                        content_type = response.headers.get("content-type")
                        content_disp = response.headers.get("content-disposition")
                        total_header = response.headers.get("content-length")
                        total_bytes = (
                            int(total_header)
                            if total_header and total_header.isdigit()
                            else None
                        )

                        # Early size guard before allocating disk space or reading body
                        if (
                            config.max_size is not None
                            and total_bytes is not None
                            and total_bytes > config.max_size
                        ):
                            raise _SkipBySize(
                                f"size {total_bytes} B exceeds --max-size ({config.max_size} B)"
                            )
                        if (
                            config.min_size is not None
                            and total_bytes is not None
                            and total_bytes < config.min_size
                        ):
                            raise _SkipBySize(
                                f"size {total_bytes} B below --min-size ({config.min_size} B)"
                            )

                        final_url_str = str(response.url)
                        filename = resolve_filename(
                            final_url_str,
                            content_disposition=content_disp,
                            content_type=content_type,
                            extensions=config.extensions,
                        )

                        target_dir = (
                            resolve_output_subdir(config.output_dir, final_url_str)
                            if config.keep_structure
                            else config.output_dir
                        )
                        target_dir.mkdir(parents=True, exist_ok=True)

                        async with lock:
                            dest_path, should_skip = reserve_output_path(
                                target_dir,
                                filename,
                                reserved,
                                skip_existing=config.skip_existing,
                                overwrite=config.overwrite,
                            )
                            if not should_skip:
                                reserved_key = f"{target_dir.resolve()}/{dest_path.name}".lower()

                        if should_skip:
                            result = FileResult(
                                url=url,
                                status=FileStatus.SKIPPED,
                                path=dest_path,
                                bytes_written=0,
                            )
                            hooks.on_download_complete(None, result)
                            return result

                        token = hooks.on_download_start(url, dest_path.name, total_bytes)
                        bytes_written = 0
                        validated = not config.verify_content
                        probe_buf = bytearray()
                        hasher = hashlib.sha256()

                        # O_CREAT | O_EXCL temp file prevents predictable-name symlink attacks
                        with tempfile.NamedTemporaryFile(
                            mode="wb",
                            dir=target_dir,
                            prefix=".dl-",
                            suffix=".part",
                            delete=False,
                        ) as tmp_fh:
                            part_path = Path(tmp_fh.name)
                            async for chunk in response.aiter_bytes(chunk_size=65536):
                                if not chunk:
                                    continue

                                projected = bytes_written + len(probe_buf) + len(chunk)
                                if config.max_size is not None and projected > config.max_size:
                                    raise _SkipBySize(
                                        f"exceeds --max-size ({config.max_size} B)"
                                    )

                                if not validated:
                                    probe_buf.extend(chunk)
                                    if len(probe_buf) >= PDF_PROBE_BYTES:
                                        err = _validate_document_chunk(
                                            bytes(probe_buf), dest_path.name, content_type
                                        )
                                        if err:
                                            raise ValueError(err)
                                        tmp_fh.write(probe_buf)
                                        hasher.update(probe_buf)
                                        bytes_written += len(probe_buf)
                                        hooks.on_download_chunk(token, len(probe_buf))
                                        probe_buf.clear()
                                        validated = True
                                else:
                                    tmp_fh.write(chunk)
                                    hasher.update(chunk)
                                    bytes_written += len(chunk)
                                    hooks.on_download_chunk(token, len(chunk))

                            if not validated and probe_buf:
                                err = _validate_document_chunk(
                                    bytes(probe_buf), dest_path.name, content_type
                                )
                                if err:
                                    raise ValueError(err)
                                tmp_fh.write(probe_buf)
                                hasher.update(probe_buf)
                                bytes_written += len(probe_buf)
                                hooks.on_download_chunk(token, len(probe_buf))
                                probe_buf.clear()

                        if bytes_written == 0:
                            raise ValueError("Server returned an empty file")

                        if config.min_size is not None and bytes_written < config.min_size:
                            raise _SkipBySize(
                                f"size {bytes_written} B below --min-size ({config.min_size} B)"
                            )

                        if os.name != "nt":
                            os.chmod(part_path, file_mode)
                        part_path.replace(dest_path)
                        part_path = None
                        reserved_key = None
                        result = FileResult(
                            url=url,
                            status=FileStatus.DOWNLOADED,
                            path=dest_path,
                            bytes_written=bytes_written,
                            sha256=hasher.hexdigest(),
                        )
                        hooks.on_download_complete(token, result)
                        return result

            except _SkipBySize as exc:
                result = FileResult(
                    url=url,
                    status=FileStatus.SKIPPED,
                    error=str(exc),
                )
                hooks.on_download_complete(token, result)
                return result
            except ValueError as exc:
                result = FileResult(url=url, status=FileStatus.FAILED, error=str(exc))
                hooks.on_download_complete(token, result)
                return result
            except (httpx.HTTPStatusError, httpx.TransportError, httpx.TimeoutException) as exc:
                last_error = str(exc)
                retryable = isinstance(exc, (httpx.TransportError, httpx.TimeoutException)) or (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code in RETRYABLE_STATUS_CODES
                )
                if retryable and attempt < config.retries:
                    if token is not None:
                        hooks.on_download_retry(token)
                        token = None
                    retry_wait = _retry_delay(
                        attempt,
                        exc.response if isinstance(exc, httpx.HTTPStatusError) else None,
                    )
                else:
                    result = FileResult(url=url, status=FileStatus.FAILED, error=last_error)
                    hooks.on_download_complete(token, result)
                    return result
            except Exception as exc:
                result = FileResult(url=url, status=FileStatus.FAILED, error=str(exc))
                hooks.on_download_complete(token, result)
                return result
            finally:
                # Always clean up partial files & failed reservations (including CancelledError)
                if part_path is not None:
                    part_path.unlink(missing_ok=True)
                if reserved_key is not None:
                    async with lock:
                        reserved.discard(reserved_key)

            if retry_wait is not None:
                await asyncio.sleep(retry_wait)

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
    js_renderer: JsPageRenderer | None = None,
) -> DownloadSummary:
    """Crawl starting URL(s) and download discovered files concurrently."""
    active_hooks = hooks or ProgressHooks()
    summary = DownloadSummary()
    dot_exts = normalize_extensions(config.extensions)
    rate_limiter = _RateLimiter(config.delay)
    file_mode = _default_file_mode()

    user_agent, scoped_headers = _split_headers(config)
    trusted_origins = {
        (urlparse(u).scheme.lower(), urlparse(u).netloc.lower())
        for u in config.urls
        if urlparse(u).netloc
    }
    allowed_hosts = {netloc for _, netloc in trusted_origins}
    cookies = _build_scoped_cookies(config)

    event_hooks = (
        {"request": [_make_origin_header_hook(scoped_headers, trusted_origins)]}
        if scoped_headers
        else None
    )

    client_kwargs: dict[str, Any] = {
        "headers": {"User-Agent": user_agent},
        "cookies": cookies,
        "event_hooks": event_hooks,
        "follow_redirects": True,
        "timeout": httpx.Timeout(config.timeout),
        "verify": config.verify_ssl,
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    async with httpx.AsyncClient(**client_kwargs) as client:
        visited_pages: set[str] = set()
        queued_pages: set[str] = set(config.urls)
        queue: deque[tuple[str, int]] = deque((u, 0) for u in config.urls)
        discovered_set: set[str] = set()
        discovered_urls: list[str] = []
        pages_attempted = 0

        def record_file(file_url: str) -> None:
            if file_url not in discovered_set:
                discovered_set.add(file_url)
                discovered_urls.append(file_url)

        async def _crawl(active_js: JsPageRenderer | None) -> None:
            nonlocal pages_attempted
            while queue and pages_attempted < config.max_pages:
                page_url, current_depth = queue.popleft()
                if page_url in visited_pages:
                    continue
                visited_pages.add(page_url)

                # Fast-path: if a starting URL directly points to a target file extension,
                # queue it for download without fetching the body during crawl.
                path_lower = urlparse(page_url).path.lower()
                if current_depth == 0 and any(path_lower.endswith(ext) for ext in dot_exts):
                    record_file(page_url)
                    active_hooks.on_crawl_page(page_url, current_depth, 1)
                    continue

                pages_attempted += 1
                try:
                    page = await _fetch_page_with_retries(
                        client,
                        page_url,
                        dot_exts,
                        config.retries,
                        rate_limiter,
                        js_renderer=active_js,
                    )
                except Exception as exc:
                    summary.crawl_errors.append((page_url, str(exc)))
                    continue

                summary.pages_crawled += 1
                final_url = page.final_url
                visited_pages.add(final_url)

                final_host = urlparse(final_url).netloc.lower()
                if current_depth == 0 and final_host:
                    allowed_hosts.add(final_host)

                if page.kind == "direct":
                    record_file(final_url)
                    active_hooks.on_crawl_page(final_url, current_depth, 1)
                    continue

                if page.kind == "skip":
                    active_hooks.on_crawl_page(final_url, current_depth, 0)
                    continue

                # If a recursive subpage redirected to an external host, do not scrape it
                if current_depth > 0 and final_host not in allowed_hosts:
                    active_hooks.on_crawl_page(final_url, current_depth, 0)
                    continue

                found = extract_file_urls(
                    page.html,
                    final_url,
                    extensions=config.extensions,
                    css_selector=config.selector,
                )
                for file_url in found:
                    record_file(file_url)

                active_hooks.on_crawl_page(final_url, current_depth, len(found))

                if current_depth < config.depth:
                    sub_links = extract_page_links(
                        page.html,
                        final_url,
                        allowed_hosts=allowed_hosts,
                        skip_extensions=config.extensions,
                    )
                    for link in sub_links:
                        if link not in visited_pages and link not in queued_pages:
                            queued_pages.add(link)
                            queue.append((link, current_depth + 1))

        if js_renderer is not None:
            await _crawl(js_renderer)
        elif config.use_js:
            async with JsPageRenderer(
                user_agent=user_agent,
                scoped_headers=scoped_headers,
                trusted_origins=trusted_origins,
                cookies=cookies,
                timeout=config.timeout,
                verify_ssl=config.verify_ssl,
            ) as owned_js:
                await _crawl(owned_js)
        else:
            await _crawl(None)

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
                rate_limiter=rate_limiter,
                file_mode=file_mode,
                hooks=active_hooks,
            )
            for file_url in filtered
        ]
        summary.results = list(await asyncio.gather(*tasks))

    return summary
