"""Legacy Humble Bundle Scrapy spider (preserved from v1.0.0).

Note: Humble Bundle's web pages have changed significantly since 2018 and rely heavily
on client-side rendering / API endpoints. This script is kept for historical reference.

For modern use, try the main CLI with `--ext pdf,epub` and `--cookies-file cookies.txt`:
    pdf-downloader "https://www.humblebundle.com/downloads?key=YOUR_KEY" \\
        --ext pdf,epub --cookies-file cookies.txt -o ./humble_books
"""

import os
from pathlib import Path
from urllib.parse import unquote, urlparse

import scrapy
from scrapy.http import Request


class DownloadHumblebundle(scrapy.Spider):
    name = "download_humblebundle"

    def __init__(self, key: str | None = None, output: str = "downloads", *args, **kwargs):
        super().__init__(*args, **kwargs)
        resolved_key = key or os.environ.get("KEY", "")
        if not resolved_key:
            raise ValueError("Set KEY environment variable or pass -a key=YOUR_KEY")
        self.start_urls = [f"https://www.humblebundle.com/downloads?key={resolved_key}"]
        self.output_dir = Path(output)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def parse(self, response):
        selector = ".download a::attr(href)"
        for href in response.css(selector).getall():
            yield Request(url=response.urljoin(href), callback=self.save_file)

    def save_file(self, response):
        parsed = urlparse(response.url)
        filename = unquote(Path(parsed.path).name) or "download"
        dest = self.output_dir / filename
        self.logger.info("Saving file to %s", dest)
        dest.write_bytes(response.body)
