"""Tests for filename resolution, sanitization, and collision avoidance."""

from pathlib import Path

from pdf_downloader.filenames import (
    parse_content_disposition,
    reserve_output_path,
    resolve_filename,
    sanitize_filename,
)


def test_parse_content_disposition_quoted():
    assert parse_content_disposition('attachment; filename="Lecture 01.pdf"') == "Lecture 01.pdf"


def test_parse_content_disposition_rfc5987():
    header = "attachment; filename=fallback.pdf; filename*=UTF-8''My%20Report%20%282026%29.pdf"
    assert parse_content_disposition(header) == "My Report (2026).pdf"


def test_sanitize_prevents_path_traversal():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename(r"..\..\secret\doc.pdf") == "doc.pdf"


def test_sanitize_unquotes_and_cleans_invalid_chars():
    assert sanitize_filename("Lecture%201%3A%20Intro%3F.pdf") == "Lecture 1_ Intro_.pdf"


def test_resolve_filename_strips_query_and_fragment():
    url = "https://cdn.example.com/files/Week%203.pdf?token=abc123#page=4"
    assert resolve_filename(url) == "Week 3.pdf"


def test_resolve_filename_prefers_content_disposition():
    url = "https://example.com/download?id=99"
    name = resolve_filename(
        url,
        content_disposition='attachment; filename="Syllabus.pdf"',
        content_type="application/pdf",
    )
    assert name == "Syllabus.pdf"


def test_resolve_filename_falls_back_with_content_type_extension():
    url = "https://example.com/download?id=99"
    name = resolve_filename(url, content_type="application/pdf")
    assert name == "download.pdf"


def test_reserve_output_path_skip_and_collision(tmp_path: Path):
    existing = tmp_path / "slides.pdf"
    existing.write_bytes(b"%PDF-1.4 content")

    reserved: set[str] = set()
    path1, skipped1 = reserve_output_path(tmp_path, "slides.pdf", reserved, skip_existing=True)
    assert path1 == existing
    assert skipped1 is True

    # Second URL with the same filename in the same run gets a numbered suffix instead of skipping
    path2, skipped2 = reserve_output_path(tmp_path, "slides.pdf", reserved, skip_existing=True)
    assert path2 == tmp_path / "slides_1.pdf"
    assert skipped2 is False


def test_reserve_output_path_overwrite(tmp_path: Path):
    existing = tmp_path / "report.pdf"
    existing.write_bytes(b"%PDF-1.4 old")

    reserved: set[str] = set()
    path, skipped = reserve_output_path(
        tmp_path, "report.pdf", reserved, skip_existing=False, overwrite=True
    )
    assert path == existing
    assert skipped is False
