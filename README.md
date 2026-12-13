# PDF Downloader

[![CI](https://github.com/alaminopu/pdf_downloader/actions/workflows/ci.yml/badge.svg)](https://github.com/alaminopu/pdf_downloader/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/alaminopu/pdf_downloader)](https://github.com/alaminopu/pdf_downloader/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-green.svg)](./LICENSE)

> [Español (ES)](./README.es-ES.md)

A fast, lightweight async CLI tool for downloading PDFs (and other documents like EPUBs or ZIPs) from any webpage — no code editing required.

---

## Features

- **One-command usage** — pass any webpage URL (or direct PDF URL) right from the terminal.
- **Smart link detection** — automatically finds `<a href>`, `<embed>`, `<iframe>`, `<object>`, and PDF.js viewer links, including files hosted on external CDNs.
- **Recursive crawling** — follow same-domain subpages with `--depth N`.
- **Safe filenames & resume** — decodes URL-encoded names, respects `Content-Disposition`, preserves dotted stems (e.g., arXiv IDs like `2401.12345.pdf`), prevents path traversal/collisions, validates `%PDF-` headers, and skips already-downloaded files by default.
- **Fast async downloads** — concurrent streaming with automatic retries, shared rate limiting (`--delay`), atomic `.part` writes, size guards (`--min-size` / `--max-size`), optional `--keep-structure`, and Rich progress bars.
- **Flexible filtering, JS & safe auth** — `--ext`, `--selector`, `--include`/`--exclude`, `--dry-run`, optional `--js` (Playwright) for JS-rendered pages, stdin piping (`--from-file -`), SHA-256 `--manifest`, custom headers & cookies (scoped to starting origins so credentials never leak to external CDNs), `cookies.txt`, and `--json` output.

---

## Quick Start

### Run without cloning (recommended with `uvx`)

```bash
uvx --from git+https://github.com/alaminopu/pdf_downloader.git pdf-downloader https://example.com/slides/
```

### Install with `pip`

```bash
pip install git+https://github.com/alaminopu/pdf_downloader.git
```

Or install locally from a cloned repo:

```bash
git clone https://github.com/alaminopu/pdf_downloader.git
cd pdf_downloader
pip install .
```

### Run

```bash
pdf-downloader https://example.com/slides/
```

Downloaded files are saved to `./downloads` by default.

---

## Common Recipes

```bash
# Preview discovered files before downloading
pdf-downloader https://example.com/slides/ --dry-run

# Save to a specific directory
pdf-downloader https://example.com/slides/ -o ./lecture-notes

# Crawl subpages 1 level deep (same domain)
pdf-downloader https://example.com/course/ --depth 1 -o ./course-pdfs

# Download both PDFs and EPUBs
pdf-downloader https://example.com/books/ --ext pdf,epub

# Filter URLs with regex
pdf-downloader https://example.com/docs/ --include 'chapter-\d+' --exclude 'draft'

# Use a custom CSS selector (bypasses --ext; Scrapy ::attr(href) syntax also supported)
pdf-downloader https://example.com/slides/ --selector 'table a[href$=".pdf"]'

# Batch download from a list of URLs (one per line)
pdf-downloader --from-file urls.txt -o ./batch-pdfs

# Authenticated pages using headers or a browser cookies.txt file
pdf-downloader https://portal.example.com/docs/ -H "Authorization: Bearer TOKEN"
pdf-downloader https://portal.example.com/docs/ --cookies-file cookies.txt

# Machine-readable JSON output for scripts
pdf-downloader https://example.com/slides/ --json

# Download specific public government forms (real example: IRS 1040 forms)
pdf-downloader https://www.irs.gov/forms-instructions --include '1040' -o ./irs-1040

# Download arXiv papers directly (preserves dotted IDs like 1706.03762.pdf)
pdf-downloader https://arxiv.org/pdf/1706.03762 https://arxiv.org/pdf/2303.08774 -o ./papers

# Polite, rate-limited recursive crawl for university or rate-limited servers
pdf-downloader https://university.edu/cs101/ --depth 2 --max-pages 50 -c 2 --delay 1.5 -o ./cs101

# High-speed concurrent download with longer timeouts and retries for large archives
pdf-downloader https://example.com/reports/ -c 10 --timeout 60 --retries 5 -o ./reports

# Resume an interrupted run (skips existing files by default) or force re-download
pdf-downloader https://example.com/slides/ -o ./lecture-notes
pdf-downloader https://example.com/slides/ -o ./lecture-notes --overwrite

# Download from multiple webpages in a single run
pdf-downloader https://example.com/2025/ https://example.com/2026/ -o ./annual-reports

# Pass inline cookies and a custom User-Agent
pdf-downloader https://intranet.example.com/docs/ --cookie "session_id=abc123" --user-agent "Mozilla/5.0"

# Download from an internal server with a self-signed TLS certificate
pdf-downloader https://internal.corp.local/manuals/ --insecure -o ./manuals

# Grab mixed document & slide formats (PDF, PPTX, DOCX, ZIP)
pdf-downloader https://example.com/workshop/ --ext pdf,pptx,docx,zip -o ./workshop-materials

# Automation with jq and quiet mode for cron jobs (errors still go to stderr)
pdf-downloader https://example.com/docs/ --json | jq '.files[] | select(.status == "failed")'
pdf-downloader https://example.com/daily-reports/ -o ./daily-reports --quiet

# Preserve site directory structure, enforce file size limits, and save a SHA-256 manifest
pdf-downloader https://example.com/course/ --depth 1 --keep-structure \
  --min-size 10KB --max-size 50MB --manifest ./downloads/manifest.json

# Pipe URLs from stdin
cat urls.txt | pdf-downloader --from-file - -o ./piped-pdfs

# JavaScript-rendered pages (requires: pip install 'pdf-downloader[js]' && playwright install chromium)
pdf-downloader https://spa.example.com/docs/ --js -o ./spa-pdfs
```

---

## Run with Docker

No Python installation needed. Downloaded files are persisted to `./downloads` on your host:

```bash
# Run prebuilt image directly from GitHub Container Registry (no clone needed)
mkdir -p downloads
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/downloads:/downloads" \
  ghcr.io/alaminopu/pdf_downloader:latest https://example.com/slides/

# Or using Docker Compose from a cloned repo
docker compose run --rm pdf-downloader https://example.com/slides/
```

---

## CLI Options

| Flag | Default | Description |
| --- | --- | --- |
| `URL [URL ...]` | — | One or more webpage or direct file URLs |
| `-f, --from-file PATH` | — | Read URLs from a file or `-` for stdin (one per line, `#` comments ignored) |
| `-o, --output DIR` | `./downloads` | Output directory (also configurable via `PDF_DOWNLOADER_OUTPUT`) |
| `--keep-structure` | off | Mirror remote host & directory structure inside the output directory |
| `-e, --ext EXT` | `pdf` | Extensions to download, comma-separated or repeated (e.g. `pdf,epub`) |
| `-s, --selector CSS` | auto | Custom CSS selector for extracting links (bypasses `--ext`) |
| `-d, --depth N` | `0` | Recursive same-domain crawl depth |
| `--max-pages N` | `100` | Maximum HTML pages to crawl when `--depth > 0` |
| `--include REGEX` | — | Only download URLs matching pattern (case-insensitive) |
| `--exclude REGEX` | — | Skip URLs matching pattern (case-insensitive) |
| `--min-size SIZE` | — | Skip files smaller than `SIZE` (e.g. `10KB`, `1MB`) |
| `--max-size SIZE` | — | Skip files larger than `SIZE` (e.g. `50MB`, `1GB`) |
| `--js` | off | Render pages in headless Chromium via Playwright (`pdf-downloader[js]`) |
| `--manifest PATH` | — | Write JSON download manifest (URL, path, size, SHA-256) to `PATH` |
| `-c, --concurrency N` | `5` | Number of concurrent downloads |
| `--delay SEC` | `0` | Politeness delay in seconds between request starts |
| `--timeout SEC` | `30` | HTTP request timeout |
| `--retries N` | `3` | Retry attempts on transient network/5xx errors |
| `--overwrite` | off | Overwrite existing files instead of skipping them |
| `--no-verify-content` | off | Skip PDF header / HTML error-page validation |
| `--insecure` | off | Disable TLS/SSL certificate verification |
| `-H, --header "K: V"` | — | Custom HTTP header (repeatable; sent same-origin only) |
| `--cookie "K=V"` | — | Custom cookie (repeatable; scoped to starting host) |
| `--cookies-file PATH` | — | Load cookies from a Netscape `cookies.txt` file |
| `--user-agent UA` | `pdf-downloader/...` | Custom `User-Agent` header |
| `-n, --dry-run` | off | List discovered files without downloading |
| `-q, --quiet` | off | Suppress progress bars and non-error output |
| `--json` | off | Output structured JSON summary to stdout |
| `-V, --version` | — | Show version and exit |

---

## Looking for the v1 Scrapy Spiders?

In **v2.0.0**, `pdf-downloader` moved from Scrapy to a lightweight async CLI (`httpx` + `beautifulsoup4` + `rich`) so it installs quickly without C-extension build issues.

- Modernized Scrapy & legacy Humble Bundle examples are kept in [`examples/`](./examples/).
- The exact original v1.0.0 codebase is preserved in the [v1.0.0 release](https://github.com/alaminopu/pdf_downloader/releases/tag/v1.0.0).

---

## Development

```bash
pip install -e ".[dev]"
ruff check src tests examples
pytest -v
```

## License

[GPL-3.0](./LICENSE)
