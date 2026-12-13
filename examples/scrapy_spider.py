"""Modernized Scrapy spider example for downloading PDFs from a webpage.

Requires Scrapy (`pip install scrapy`).

Usage:
    scrapy runspider examples/scrapy_spider.py -a url=https://example.com/slides/
    scrapy runspider examples/scrapy_spider.py -a url=https://example.com/slides/ -a output=./pdfs
    scrapy runspider examples/scrapy_spider.py -a url=https://example.com/slides/ \\
        -a selector='a[href$=".pdf"]::attr(href)'
"""

import re
from pathlib import Path
from urllib.parse import unquote, urlparse

import scrapy
from scrapy.http import Request


def _safe_filename(url: str, fallback: str = "document.pdf") -> str:
    decoded_path = unquote(urlparse(url).path)
    basename = re.split(r"[/\\]", decoded_path)[-1]
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]+', "_", basename).strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned


class PdfDownloaderSpider(scrapy.Spider):
    name = "pdf_downloader"

    def __init__(
        self,
        url: str = "",
        output: str = "downloads",
        selector: str = 'a[href$=".pdf"]::attr(href)',
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        if not url:
            raise ValueError(
                "Please pass a target URL: "
                "scrapy runspider examples/scrapy_spider.py -a url=https://example.com/slides/"
            )
        self.start_urls = [url]
        self.output_dir = Path(output).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.selector = selector

    def parse(self, response):
        for href in response.css(self.selector).getall():
            yield Request(
                url=response.urljoin(href),
                callback=self.save_pdf,
                dont_filter=False,
            )

    def save_pdf(self, response):
        filename = _safe_filename(response.url)
        dest = (self.output_dir / filename).resolve()
        if not dest.is_relative_to(self.output_dir):
            raise ValueError(f"Unsafe output path: {dest}")
        self.logger.info("Saving PDF to %s", dest)
        dest.write_bytes(response.body)
