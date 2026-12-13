# Examples & Legacy Spiders

As of **v2.0.0**, `pdf-downloader` is a standalone async CLI powered by `httpx`, `beautifulsoup4`, and `rich` — no Scrapy installation required.

If you are specifically looking for Scrapy spider examples (from v1.x), they are preserved and modernized here:

- [`scrapy_spider.py`](./scrapy_spider.py) — Standalone Scrapy spider accepting `-a url=...`, `-a output=...`, and `-a selector=...`.
- [`download_humblebundle.py`](./download_humblebundle.py) — Legacy Humble Bundle spider from v1.0.0 (preserved for reference).

> Looking for the exact original v1.0.0 codebase? See the [v1.0.0 release](https://github.com/alaminopu/pdf_downloader/releases/tag/v1.0.0).
