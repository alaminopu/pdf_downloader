"""Programmatic Python API example for pdf-downloader v2+.

Usage:
    python examples/python_api.py https://www.irs.gov/forms-instructions
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from pdf_downloader.downloader import (
    DownloadConfig,
    FileResult,
    ProgressHooks,
    run_downloader,
    write_manifest,
)


class SimpleHooks(ProgressHooks):
    def on_crawl_page(self, url: str, depth: int, found_count: int) -> None:
        print(f"[crawl depth={depth}] {url} -> {found_count} file(s)")

    def on_download_complete(self, token: object, result: FileResult) -> None:
        detail = result.path.name if result.path else (result.error or result.url)
        print(f"  [{result.status.value}] {detail}")


async def main(url: str) -> None:
    output_dir = Path("downloads/api_example")
    config = DownloadConfig(
        urls=[url],
        output_dir=output_dir,
        extensions=("pdf",),
        include="1040",
        keep_structure=True,
        max_size=50_000_000,  # 50 MB
        concurrency=5,
        delay=0.25,
    )

    summary = await run_downloader(config, hooks=SimpleHooks())
    write_manifest(summary, output_dir / "manifest.json")

    print(
        f"\nDone: {len(summary.downloaded)} downloaded, "
        f"{len(summary.skipped)} skipped, {len(summary.failed)} failed "
        f"({summary.total_bytes} bytes)"
    )


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "https://www.irs.gov/forms-instructions"
    asyncio.run(main(target))
