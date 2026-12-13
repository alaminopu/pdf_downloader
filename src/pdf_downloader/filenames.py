"""Filename extraction, sanitization, and collision handling."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

# Characters disallowed across Windows/macOS/Linux filesystems + control chars
_INVALID_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r"\s+")

# RFC 5987 filename*=charset'lang'value
_CD_FILENAME_STAR_RE = re.compile(
    r"""filename\*\s*=\s*(?P<charset>[^']*)'[^']*'(?P<value>[^;]+)""",
    re.IGNORECASE,
)
# Standard filename="..." or filename=...
_CD_FILENAME_RE = re.compile(
    r"""filename\s*=\s*(?:"(?P<quoted>[^"]+)"|(?P<unquoted>[^;\s]+))""",
    re.IGNORECASE,
)

_CONTENT_TYPE_EXT: dict[str, str] = {
    "application/pdf": ".pdf",
    "application/x-pdf": ".pdf",
    "application/epub+zip": ".epub",
    "application/zip": ".zip",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
}

MAX_FILENAME_LENGTH = 200


def parse_content_disposition(header: str | None) -> str | None:
    """Extract a filename from a Content-Disposition HTTP header, if present."""
    if not header:
        return None

    star_match = _CD_FILENAME_STAR_RE.search(header)
    if star_match:
        charset = star_match.group("charset").strip() or "utf-8"
        raw_val = star_match.group("value").strip().strip('"')
        try:
            return unquote(raw_val, encoding=charset)
        except LookupError:
            return unquote(raw_val)

    match = _CD_FILENAME_RE.search(header)
    if match:
        raw_val = match.group("quoted") or match.group("unquoted")
        if raw_val:
            return unquote(raw_val.strip())

    return None


def sanitize_filename(name: str, max_length: int = MAX_FILENAME_LENGTH) -> str:
    """Sanitize a filename against path traversal and invalid filesystem characters."""
    decoded = unquote(name).strip()
    # Strip any directory components from both POSIX and Windows separators
    basename = re.split(r"[/\\]", decoded)[-1]
    cleaned = _INVALID_CHARS_RE.sub("_", basename)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" .")

    if not cleaned or cleaned in {".", ".."}:
        return ""

    if len(cleaned) > max_length:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and stem and len(ext) <= 15:
            allowed_stem = max_length - len(ext) - 1
            cleaned = f"{stem[:allowed_stem].rstrip(' .')}.{ext}"
        else:
            cleaned = cleaned[:max_length].rstrip(" .")

    return cleaned


def _extension_from_content_type(content_type: str | None) -> str | None:
    if not content_type:
        return None
    mime = content_type.split(";", 1)[0].strip().lower()
    return _CONTENT_TYPE_EXT.get(mime)


def resolve_filename(
    url: str,
    content_disposition: str | None = None,
    content_type: str | None = None,
    extensions: tuple[str, ...] = ("pdf",),
) -> str:
    """Determine a safe local filename for a downloaded URL."""
    normalized_exts = tuple(f".{ext.lstrip('.').lower()}" for ext in extensions)
    default_ext = _extension_from_content_type(content_type) or (
        normalized_exts[0] if normalized_exts else ".pdf"
    )

    candidate = parse_content_disposition(content_disposition)
    if candidate:
        safe = sanitize_filename(candidate)
        if safe:
            return _ensure_extension(safe, default_ext, normalized_exts)

    parsed = urlparse(url)
    path_name = sanitize_filename(parsed.path.rsplit("/", 1)[-1]) if parsed.path else ""
    if path_name:
        lower = path_name.lower()
        if any(lower.endswith(ext) for ext in normalized_exts):
            return path_name
        # If URL path looks like a generic endpoint without a known doc extension,
        # still keep its stem and attach the expected extension.
        if "." not in path_name:
            return f"{path_name}{default_ext}"
        ct_ext = _extension_from_content_type(content_type)
        if ct_ext and not lower.endswith(ct_ext):
            return f"{Path(path_name).stem}{ct_ext}"
        return path_name

    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
    return f"document_{digest}{default_ext}"


def _ensure_extension(name: str, default_ext: str, allowed_exts: tuple[str, ...]) -> str:
    lower = name.lower()
    if any(lower.endswith(ext) for ext in allowed_exts):
        return name
    if "." in name and len(name.rsplit(".", 1)[-1]) <= 6:
        return name
    return f"{name}{default_ext}"


def reserve_output_path(
    output_dir: Path,
    filename: str,
    reserved: set[str],
    *,
    skip_existing: bool = True,
    overwrite: bool = False,
) -> tuple[Path, bool]:
    """Choose a non-colliding output path and mark it reserved for this run.

    Returns ``(path, should_skip)``.
    """
    candidate_name = filename
    key = candidate_name.lower()
    candidate_path = output_dir / candidate_name

    if (
        skip_existing
        and not overwrite
        and key not in reserved
        and candidate_path.exists()
        and candidate_path.stat().st_size > 0
    ):
        reserved.add(key)
        return candidate_path, True

    stem = Path(filename).stem
    suffix = Path(filename).suffix
    counter = 1

    while True:
        key = candidate_name.lower()
        candidate_path = output_dir / candidate_name
        disk_conflict = not overwrite and candidate_path.exists()
        if key not in reserved and not disk_conflict:
            reserved.add(key)
            return candidate_path, False
        candidate_name = f"{stem}_{counter}{suffix}"
        counter += 1
