"""Allow running the package via `python -m pdf_downloader`."""

import sys

from pdf_downloader.cli import main

if __name__ == "__main__":
    sys.exit(main())
