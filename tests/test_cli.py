"""Tests for the CLI argument parsing, validation, and output rendering."""

import io
import json
from pathlib import Path

import pytest

from pdf_downloader import cli
from pdf_downloader.cli import (
    _load_cookie_jar,
    _load_urls,
    _parse_extensions,
    _parse_key_value_items,
    build_parser,
    main,
)
from pdf_downloader.downloader import DownloadSummary, FileResult, FileStatus


def test_parse_extensions():
    assert _parse_extensions([]) == ("pdf",)
    assert _parse_extensions(["pdf,epub", ".ZIP", "pdf"]) == ("pdf", "epub", "zip")


def test_parse_headers_and_cookies():
    assert _parse_key_value_items(["Authorization: Bearer abc"], ":", "header") == {
        "Authorization": "Bearer abc"
    }
    assert _parse_key_value_items(["session=xyz123"], "=", "cookie") == {"session": "xyz123"}


def test_load_urls_from_file(tmp_path: Path):
    url_file = tmp_path / "urls.txt"
    url_file.write_text(
        "# comment\nhttps://example.com/a\n\nhttps://example.com/b\nhttps://example.com/a\n",
        encoding="utf-8",
    )
    urls = _load_urls(["https://example.com/c"], str(url_file))
    assert urls == [
        "https://example.com/c",
        "https://example.com/a",
        "https://example.com/b",
    ]


def test_load_urls_from_stdin(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("# header\nhttps://example.com/s1\n"))
    assert _load_urls([], "-") == ["https://example.com/s1"]


def test_load_cookie_jar_netscape(tmp_path: Path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        "example.com\tFALSE\t/\tTRUE\t0\tsession\tabc123\n",
        encoding="utf-8",
    )
    jar = _load_cookie_jar(cookie_file)
    assert jar is not None
    assert len(list(jar)) == 1


def test_env_output_fallback(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PDF_DOWNLOADER_OUTPUT", "")
    assert build_parser().parse_args([]).output == Path("downloads")

    monkeypatch.setenv("PDF_DOWNLOADER_OUTPUT", "/custom/out")
    assert build_parser().parse_args([]).output == Path("/custom/out")


def test_cli_validation_errors(tmp_path: Path):
    assert main([]) == 2
    assert main(["not-a-url"]) == 2
    assert main(["https://example.com/", "--include", "[unclosed"]) == 2
    assert main(["https://example.com/", "--selector", "a[bad"]) == 2
    assert main(["https://example.com/", "--timeout", "0"]) == 2
    assert main(["https://example.com/", "--timeout", "nan"]) == 2
    assert main(["https://example.com/", "--delay", "-1"]) == 2
    assert main(["--from-file", str(tmp_path)]) == 2
    assert main(["https://example.com/", "--max-size", "not-a-size"]) == 2
    assert main(["https://example.com/", "--min-size", "50MB", "--max-size", "10MB"]) == 2


def test_cli_js_flag_without_playwright_gives_clear_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    def fake_missing():
        raise ValueError("JavaScript rendering (--js) requires the optional Playwright dependency.")

    monkeypatch.setattr(cli, "ensure_playwright_available", fake_missing)
    assert main(["https://example.com/", "--js"]) == 2
    assert "Playwright" in capsys.readouterr().err


def test_cli_handles_rich_markup_brackets_safely(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    async def fake_run(config, **kwargs):
        return DownloadSummary(
            pages_crawled=1,
            discovered=["https://example.com/notes[/red].pdf"],
            results=[
                FileResult(
                    url="https://example.com/notes[/red].pdf",
                    status=FileStatus.DRY_RUN,
                )
            ],
        )

    monkeypatch.setattr(cli, "run_downloader", fake_run)
    rc = main(["https://example.com/", "--dry-run"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "notes[/red].pdf" in captured.out


def test_cli_json_and_quiet_error_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    async def fake_run(config, **kwargs):
        return DownloadSummary(
            pages_crawled=1,
            discovered=["https://example.com/a.pdf"],
            results=[
                FileResult(
                    url="https://example.com/a.pdf",
                    status=FileStatus.SKIPPED,
                    path=tmp_path / "a.pdf",
                    bytes_written=0,
                )
            ],
            crawl_errors=[("https://example.com/bad", "HTTP 500")],
        )

    monkeypatch.setattr(cli, "run_downloader", fake_run)

    # JSON mode outputs pure JSON with total_bytes == 0 for skipped files
    rc_json = main(["https://example.com/", "--json"])
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["skipped"] == 1
    assert payload["total_bytes"] == 0

    # Quiet mode still prints crawl errors to stderr
    rc_quiet = main(["https://example.com/", "--quiet"])
    assert rc_quiet == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "HTTP 500" in captured.err
