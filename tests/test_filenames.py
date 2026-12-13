"""Tests for filename resolution, sanitization, and collision avoidance."""

from pathlib import Path

import pytest

from pdf_downloader.filenames import (
    MAX_FILENAME_BYTES,
    parse_content_disposition,
    parse_size,
    reserve_output_path,
    resolve_filename,
    resolve_output_subdir,
    sanitize_filename,
)


def test_parse_content_disposition_quoted():
    assert parse_content_disposition('attachment; filename="Lecture 01.pdf"') == "Lecture 01.pdf"


def test_parse_content_disposition_preserves_literal_percent():
    header = 'attachment; filename="100%25_report.pdf"'
    assert parse_content_disposition(header) == "100%25_report.pdf"
    assert (
        resolve_filename("https://example.com/dl", content_disposition=header)
        == "100%25_report.pdf"
    )


def test_parse_content_disposition_rfc5987():
    header = "attachment; filename=fallback.pdf; filename*=UTF-8''My%20Report%20%282026%29.pdf"
    assert parse_content_disposition(header) == "My Report (2026).pdf"


def test_sanitize_prevents_path_traversal():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename(r"..\..\secret\doc.pdf") == "doc.pdf"


def test_sanitize_windows_reserved_names():
    assert sanitize_filename("CON.pdf") == "_CON.pdf"
    assert sanitize_filename("nul") == "_nul"
    assert sanitize_filename("com1.pdf") == "_com1.pdf"


def test_sanitize_truncates_utf8_bytes():
    cjk_name = ("日本語ファイル名" * 30) + ".pdf"
    cleaned = sanitize_filename(cjk_name)
    assert cleaned.endswith(".pdf")
    assert len(cleaned.encode("utf-8")) <= MAX_FILENAME_BYTES


def test_resolve_filename_strips_query_and_fragment():
    url = "https://cdn.example.com/files/Week%203.pdf?token=abc123#page=4"
    assert resolve_filename(url) == "Week 3.pdf"


def test_resolve_filename_preserves_arxiv_dotted_stem():
    url = "https://arxiv.org/pdf/2401.12345"
    assert resolve_filename(url, content_type="application/pdf") == "2401.12345.pdf"


def test_resolve_filename_replaces_web_script_extension():
    url = "https://example.com/download.php?id=7"
    assert resolve_filename(url, content_type="application/pdf") == "download.pdf"


def test_resolve_filename_prefers_content_disposition():
    url = "https://example.com/download?id=99"
    name = resolve_filename(
        url,
        content_disposition='attachment; filename="Syllabus.pdf"',
        content_type="application/pdf",
    )
    assert name == "Syllabus.pdf"


def test_resolve_filename_root_url_falls_back_to_hash():
    name = resolve_filename("https://example.com/", content_type="application/pdf")
    assert name.startswith("document_") and name.endswith(".pdf")


def test_reserve_output_path_skip_and_no_infinite_duplicates(tmp_path: Path):
    f0 = tmp_path / "slides.pdf"
    f1 = tmp_path / "slides_1.pdf"
    f0.write_bytes(b"%PDF-1.4 one")
    f1.write_bytes(b"%PDF-1.4 two")

    reserved: set[str] = set()
    p0, skipped0 = reserve_output_path(tmp_path, "slides.pdf", reserved, skip_existing=True)
    p1, skipped1 = reserve_output_path(tmp_path, "slides.pdf", reserved, skip_existing=True)
    assert p0 == f0 and skipped0 is True
    assert p1 == f1 and skipped1 is True

    # Third duplicate URL with no file on disk gets slides_2.pdf
    p2, skipped2 = reserve_output_path(tmp_path, "slides.pdf", reserved, skip_existing=True)
    assert p2 == tmp_path / "slides_2.pdf" and skipped2 is False


def test_reserve_output_path_avoids_directories_and_symlinks(tmp_path: Path):
    (tmp_path / "slides.pdf").mkdir()
    target = tmp_path / "outside.txt"
    target.write_text("do not touch")
    (tmp_path / "slides_1.pdf").symlink_to(target)

    reserved: set[str] = set()
    path, skipped = reserve_output_path(tmp_path, "slides.pdf", reserved, skip_existing=True)
    assert path == tmp_path / "slides_2.pdf"
    assert skipped is False


def test_reserve_output_path_replaces_zero_byte_file(tmp_path: Path):
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")

    reserved: set[str] = set()
    path, skipped = reserve_output_path(tmp_path, "empty.pdf", reserved, skip_existing=True)
    assert path == empty
    assert skipped is False


def test_reserve_output_path_overwrite(tmp_path: Path):
    existing = tmp_path / "report.pdf"
    existing.write_bytes(b"%PDF-1.4 old")

    reserved: set[str] = set()
    path, skipped = reserve_output_path(
        tmp_path, "report.pdf", reserved, skip_existing=False, overwrite=True
    )
    assert path == existing
    assert skipped is False


def test_parse_size_units_and_validation():
    assert parse_size("512") == 512
    assert parse_size("10KB") == 10_000
    assert parse_size("10KiB") == 10_240
    assert parse_size("1.5MB") == 1_500_000
    assert parse_size("2MiB") == 2 * 1024 * 1024
    with pytest.raises(ValueError):
        parse_size("-5MB")
    with pytest.raises(ValueError):
        parse_size("10XB")


def test_resolve_output_subdir_mirrors_path_and_blocks_traversal(tmp_path: Path):
    sub = resolve_output_subdir(tmp_path, "https://example.com/cs101/week%201/../week2/slides.pdf")
    assert sub == tmp_path / "example.com" / "cs101" / "week 1" / "week2"
    assert sub.resolve().is_relative_to(tmp_path.resolve())
