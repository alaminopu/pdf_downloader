"""Command-line interface for pdf-downloader."""

from __future__ import annotations

import argparse
import asyncio
import http.cookiejar
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from rich.console import Console
from rich.markup import escape
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TransferSpeedColumn,
)
from rich.table import Table

from pdf_downloader import __version__
from pdf_downloader.downloader import (
    DEFAULT_USER_AGENT,
    DownloadConfig,
    DownloadSummary,
    FileResult,
    FileStatus,
    ProgressHooks,
    run_downloader,
    write_manifest,
)
from pdf_downloader.extractor import parse_css_selector
from pdf_downloader.filenames import parse_size, resolve_filename
from pdf_downloader.js_renderer import ensure_playwright_available


def _format_bytes(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} GB"


def _parse_key_value_items(items: list[str], separator: str, label: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in items:
        if separator not in item:
            raise ValueError(f"Invalid {label} '{item}'. Expected format: Key{separator}Value")
        key, value = item.split(separator, 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Invalid {label} '{item}': key cannot be empty")
        parsed[key] = value.strip()
    return parsed


def _parse_extensions(raw_exts: list[str]) -> tuple[str, ...]:
    result: list[str] = []
    for item in raw_exts:
        for part in item.split(","):
            cleaned = part.strip().lower().lstrip(".")
            if cleaned and cleaned not in result:
                result.append(cleaned)
    return tuple(result) or ("pdf",)


def _load_cookie_jar(cookies_file: Path | None) -> http.cookiejar.MozillaCookieJar | None:
    if cookies_file is None:
        return None
    if not cookies_file.is_file():
        raise ValueError(f"Cookies file not found: {cookies_file}")

    jar = http.cookiejar.MozillaCookieJar(str(cookies_file))
    try:
        jar.load(ignore_discard=True, ignore_expires=True)
    except Exception as exc:
        raise ValueError(f"Could not parse cookies file '{cookies_file}': {exc}") from exc
    return jar


def _load_urls(cli_urls: list[str], from_file: str | None) -> list[str]:
    urls = list(cli_urls)
    if from_file is not None:
        if from_file == "-":
            content = sys.stdin.read()
        else:
            path = Path(from_file)
            if not path.is_file():
                raise ValueError(f"URL list file not found: {from_file}")
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise ValueError(f"Could not read URL list file '{from_file}': {exc}") from exc
        for line in content.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                urls.append(stripped)

    deduped: list[str] = []
    seen: set[str] = set()
    for url in urls:
        parsed = urlparse(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"Invalid URL '{url}'. URLs must start with http:// or https://")
        if url not in seen:
            seen.add(url)
            deduped.append(url)
    return deduped


def build_parser() -> argparse.ArgumentParser:
    default_output = os.environ.get("PDF_DOWNLOADER_OUTPUT") or "downloads"

    parser = argparse.ArgumentParser(
        prog="pdf-downloader",
        description="Fast async CLI tool for downloading PDFs and documents from webpages.",
        epilog=(
            "Examples:\n"
            "  pdf-downloader https://example.com/slides/\n"
            "  pdf-downloader https://example.com/course/ --depth 1 -o ./lecture-pdfs\n"
            "  pdf-downloader https://example.com/books/ --ext pdf,epub --dry-run\n"
            "  pdf-downloader https://example.com/docs/ --include 'chapter-\\d+' -c 8"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "urls",
        nargs="*",
        metavar="URL",
        help="Webpage URL(s) or direct document URL(s) to download from.",
    )
    parser.add_argument(
        "-f",
        "--from-file",
        metavar="PATH",
        help="Read starting URLs from a text file or '-' for stdin (one per line, # comments).",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path(default_output),
        metavar="DIR",
        help=f"Output directory for downloaded files (default: {default_output}).",
    )
    parser.add_argument(
        "--keep-structure",
        action="store_true",
        help="Preserve remote host and directory path structure inside the output directory.",
    )
    parser.add_argument(
        "-e",
        "--ext",
        action="append",
        default=[],
        metavar="EXT",
        help="File extension(s) to download, comma-separated or repeated (default: pdf).",
    )
    parser.add_argument(
        "-s",
        "--selector",
        metavar="CSS",
        help=(
            "Custom CSS selector for extracting links (bypasses --ext filtering; "
            "also supports Scrapy ::attr(href))."
        ),
    )
    parser.add_argument(
        "-d",
        "--depth",
        type=int,
        default=0,
        metavar="N",
        help="Recursive same-domain crawl depth (default: 0, only given page).",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=100,
        metavar="N",
        help="Maximum number of HTML pages to crawl when --depth > 0 (default: 100).",
    )
    parser.add_argument(
        "--include",
        metavar="REGEX",
        help="Only download URLs matching this case-insensitive regular expression.",
    )
    parser.add_argument(
        "--exclude",
        metavar="REGEX",
        help="Skip URLs matching this case-insensitive regular expression.",
    )
    parser.add_argument(
        "--min-size",
        metavar="SIZE",
        help="Skip files smaller than SIZE (e.g. 10KB, 1MB).",
    )
    parser.add_argument(
        "--max-size",
        metavar="SIZE",
        help="Skip files larger than SIZE (e.g. 50MB, 1GB).",
    )
    parser.add_argument(
        "--js",
        action="store_true",
        help="Render pages with headless Chromium via Playwright (requires pdf-downloader[js]).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        metavar="PATH",
        help="Write a JSON download manifest (URL, path, size, SHA-256) to PATH.",
    )
    parser.add_argument(
        "-c",
        "--concurrency",
        type=int,
        default=5,
        metavar="N",
        help="Number of concurrent downloads (default: 5).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        metavar="SEC",
        help="Politeness delay in seconds between requests (default: 0).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        metavar="SEC",
        help="HTTP request timeout in seconds (default: 30).",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        metavar="N",
        help="Retry attempts for transient network/5xx errors (default: 3).",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing files instead of skipping them.",
    )
    parser.add_argument(
        "--no-verify-content",
        action="store_true",
        help="Disable PDF header / content-type validation.",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS/SSL certificate verification.",
    )
    parser.add_argument(
        "-H",
        "--header",
        action="append",
        default=[],
        metavar="K: V",
        help="Custom HTTP header in 'Name: Value' format (repeatable, same-origin only).",
    )
    parser.add_argument(
        "--cookie",
        action="append",
        default=[],
        metavar="K=V",
        help="Custom cookie in 'name=value' format (repeatable, scoped to start host).",
    )
    parser.add_argument(
        "--cookies-file",
        type=Path,
        metavar="PATH",
        help="Load cookies from a Netscape cookies.txt file.",
    )
    parser.add_argument(
        "--user-agent",
        default=DEFAULT_USER_AGENT,
        metavar="UA",
        help="Custom User-Agent header.",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="List discovered files without downloading them.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress progress bars and non-error output.",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Print structured JSON summary to stdout.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


class _RichProgressHooks(ProgressHooks):
    def __init__(
        self,
        progress: Progress | None,
        out_console: Console,
        err_console: Console,
        quiet: bool,
    ) -> None:
        self._progress = progress
        self._out = out_console
        self._err = err_console
        self._quiet = quiet

    def on_discovered(self, urls: list[str]) -> None:
        if not self._quiet and urls:
            self._out.print(
                f"[bold cyan]Found {len(urls)} file(s)[/bold cyan] — starting downloads..."
            )

    def on_download_start(self, url: str, filename: str, total_bytes: int | None) -> Any:
        if self._progress is None or self._quiet:
            return None
        display = filename if len(filename) <= 36 else f"{filename[:33]}..."
        return self._progress.add_task(
            f"[white]{escape(display)}",
            total=total_bytes,
        )

    def on_download_chunk(self, token: Any, chunk_size: int) -> None:
        if self._progress is not None and token is not None:
            self._progress.update(token, advance=chunk_size)

    def on_download_retry(self, token: Any) -> None:
        if self._progress is not None and token is not None:
            self._progress.remove_task(token)

    def on_download_complete(self, token: Any, result: FileResult) -> None:
        if self._progress is not None and token is not None:
            self._progress.remove_task(token)

        if result.status == FileStatus.FAILED:
            err_msg = escape(result.error or "Error")
            self._err.print(f"  [red]✗[/red] {escape(result.url)} — [red]{err_msg}[/red]")
            return

        if self._quiet:
            return

        if result.status == FileStatus.DOWNLOADED and result.path:
            self._out.print(
                f"  [green]✓[/green] {escape(result.path.name)} "
                f"[dim]({_format_bytes(result.bytes_written)})[/dim]"
            )
        elif result.status == FileStatus.SKIPPED:
            label = escape(result.path.name) if result.path else escape(result.url)
            reason = escape(result.error) if result.error else "exists"
            self._out.print(f"  [yellow]↷[/yellow] {label} [dim]({reason})[/dim]")


def _render_dry_run(
    console: Console, summary: DownloadSummary, extensions: tuple[str, ...]
) -> None:
    if not summary.discovered:
        console.print("[yellow]No matching files found.[/yellow]")
        return

    table = Table(title=f"Discovered Files ({len(summary.discovered)})", show_lines=False)
    table.add_column("#", style="dim", justify="right")
    table.add_column("Filename", style="cyan")
    table.add_column("URL", style="white", overflow="fold")

    for idx, url in enumerate(summary.discovered, start=1):
        name = resolve_filename(url, extensions=extensions)
        table.add_row(str(idx), escape(name), escape(url))

    console.print(table)


def _render_crawl_errors(err_console: Console, summary: DownloadSummary) -> None:
    if not summary.crawl_errors:
        return
    err_console.print("[red]Page crawl errors:[/red]")
    for url, err in summary.crawl_errors:
        err_console.print(f"  [red]•[/red] {escape(url)}: {escape(err)}")


def _render_summary(
    out_console: Console, err_console: Console, summary: DownloadSummary, output_dir: Path
) -> None:
    out_console.print()
    parts = [
        f"[green]{len(summary.downloaded)} downloaded[/green]",
        f"[yellow]{len(summary.skipped)} skipped[/yellow]",
        f"[red]{len(summary.failed)} failed[/red]",
    ]
    size_text = _format_bytes(summary.total_bytes)
    out_console.print(
        f"[bold]Done:[/bold] {', '.join(parts)} "
        f"[dim]({size_text} saved to {escape(str(output_dir))})[/dim]"
    )
    _render_crawl_errors(err_console, summary)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    err_console = Console(stderr=True)
    out_console = Console()

    try:
        urls = _load_urls(args.urls, args.from_file)
        if not urls:
            parser.print_usage(sys.stderr)
            err_console.print(
                "[red]Error:[/red] Provide at least one URL or pass --from-file PATH."
            )
            return 2

        if args.depth < 0:
            raise ValueError("--depth must be >= 0")
        if args.max_pages < 1:
            raise ValueError("--max-pages must be >= 1")
        if args.concurrency < 1:
            raise ValueError("--concurrency must be >= 1")
        if not math.isfinite(args.delay) or args.delay < 0:
            raise ValueError("--delay must be a finite number >= 0")
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError("--timeout must be a finite number > 0")
        if args.retries < 0:
            raise ValueError("--retries must be >= 0")

        if args.selector:
            parse_css_selector(args.selector)

        min_size = parse_size(args.min_size) if args.min_size else None
        max_size = parse_size(args.max_size) if args.max_size else None
        if min_size is not None and max_size is not None and min_size > max_size:
            raise ValueError("--min-size cannot be greater than --max-size")

        if args.js:
            ensure_playwright_available()

        for flag, pattern in (("--include", args.include), ("--exclude", args.exclude)):
            if pattern:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise ValueError(f"Invalid regex for {flag}: {exc}") from exc

        headers = _parse_key_value_items(args.header, ":", "header")
        inline_cookies = _parse_key_value_items(args.cookie, "=", "cookie")
        cookie_jar = _load_cookie_jar(args.cookies_file)
        extensions = _parse_extensions(args.ext)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        return 2

    config = DownloadConfig(
        urls=urls,
        output_dir=args.output,
        extensions=extensions,
        selector=args.selector,
        depth=args.depth,
        max_pages=args.max_pages,
        include=args.include,
        exclude=args.exclude,
        keep_structure=args.keep_structure,
        min_size=min_size,
        max_size=max_size,
        use_js=args.js,
        concurrency=args.concurrency,
        delay=args.delay,
        timeout=args.timeout,
        retries=args.retries,
        skip_existing=not args.overwrite,
        overwrite=args.overwrite,
        verify_content=not args.no_verify_content,
        verify_ssl=not args.insecure,
        headers=headers,
        cookies=inline_cookies,
        cookie_jar=cookie_jar,
        user_agent=args.user_agent,
        dry_run=args.dry_run,
    )

    try:
        if args.as_json or args.dry_run:
            summary = asyncio.run(run_downloader(config))
        elif args.quiet:
            hooks = _RichProgressHooks(None, out_console, err_console, quiet=True)
            summary = asyncio.run(run_downloader(config, hooks=hooks))
        else:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                DownloadColumn(),
                TransferSpeedColumn(),
                console=out_console,
                transient=True,
            ) as progress:
                hooks = _RichProgressHooks(progress, out_console, err_console, quiet=False)
                summary = asyncio.run(
                    run_downloader(
                        config,
                        hooks=hooks,
                        on_discovered=hooks.on_discovered,
                    )
                )
    except KeyboardInterrupt:
        if not args.as_json:
            err_console.print("\n[yellow]Interrupted by user.[/yellow]")
        return 130

    if args.manifest is not None:
        try:
            write_manifest(summary, args.manifest)
        except OSError as exc:
            err_console.print(f"[red]Error writing manifest:[/red] {escape(str(exc))}")
            return 1

    if args.as_json:
        print(json.dumps(summary.to_dict(), indent=2))
    elif args.quiet:
        _render_crawl_errors(err_console, summary)
    else:
        if args.dry_run:
            _render_dry_run(out_console, summary, extensions)
            _render_crawl_errors(err_console, summary)
        elif not summary.discovered:
            out_console.print(
                f"[yellow]No matching ({escape(', '.join(extensions))}) files found.[/yellow]"
            )
            _render_crawl_errors(err_console, summary)
        else:
            _render_summary(out_console, err_console, summary, config.output_dir)

    if summary.failed or (summary.crawl_errors and not summary.discovered):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
