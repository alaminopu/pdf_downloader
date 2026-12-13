"""Legacy Humble Bundle Scrapy spider (preserved from v1.0.0).

Note: Humble Bundle's web pages have changed significantly since 2018 and rely heavily
on client-side rendering / API endpoints. This script is kept for historical reference.

For modern use, try the main CLI with `--js`, `--ext pdf,epub`, and `--cookies-file cookies.txt`:
    pdf-downloader "https://www.humblebundle.com/downloads?key=YOUR_KEY" \\
        --js --ext pdf,epub --cookies-file cookies.txt -o ./humble_books
"""

import os
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

import scrapy
from scrapy.http import Request


def _safe_filename(url: str, fallback: str = "download") -> str:
    decoded_path = unquote(urlparse(url).path)
    basename = re.split(r"[/\\]", decoded_path)[-1]
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]+', "_", basename).strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned


class DownloadHumblebundle(scrapy.Spider):
    name = "download_humblebundle"

    def __init__(self, key: str | None = None, output: str = "downloads", *args, **kwargs):
        super().__init__(*args, **kwargs)
        resolved_key = key or os.environ.get("KEY", "")
        if not resolved_key:
            raise ValueError("Set KEY environment variable or pass -a key=YOUR_KEY")
        self.start_urls = [f"https://www.humblebundle.com/downloads?key={resolved_key}"]
        self.output_dir = Path(output).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def parse(self, response):
        selector = ".download a::attr(href)"
        for href in response.css(selector).getall():
            yield Request(url=response.urljoin(href), callback=self.save_file)

    def save_file(self, response):
        filename = _safe_filename(response.url)
        dest = (self.output_dir / filename).resolve()
        if not dest.is_relative_to(self.output_dir):
            raise ValueError(f"Unsafe output path: {dest}")
        self.logger.info("Saving file to %s", dest)
        dest.write_bytes(response.body)
