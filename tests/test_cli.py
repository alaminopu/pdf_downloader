"""Tests for the CLI argument parsing and execution."""

from pathlib import Path

from pdf_downloader.cli import _load_urls, _parse_extensions, _parse_key_value_items, main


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
    urls = _load_urls(["https://example.com/c"], url_file)
    assert urls == [
        "https://example.com/c",
        "https://example.com/a",
        "https://example.com/b",
    ]


def test_cli_missing_url_returns_exit_code_2():
    assert main([]) == 2


def test_cli_invalid_url_returns_exit_code_2():
    assert main(["not-a-url"]) == 2


def test_cli_invalid_regex_returns_exit_code_2():
    assert main(["https://example.com/", "--include", "[unclosed"]) == 2
