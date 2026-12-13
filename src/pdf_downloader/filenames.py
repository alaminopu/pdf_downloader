"""Filename extraction, sanitization, and collision handling."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

# Characters disallowed across Windows/macOS/Linux filesystems + control chars (incl. DEL)
_INVALID_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]+')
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

# Script / web endpoint suffixes that should be replaced when Content-Type indicates a document
_WEB_SCRIPT_EXTENSIONS = {
    ".php",
    ".asp",
    ".aspx",
    ".jsp",
    ".jspx",
    ".cgi",
    ".do",
    ".action",
    ".html",
    ".htm",
    ".xhtml",
    ".cfm",
    ".pl",
}

_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *{f"COM{i}" for i in range(1, 10)},
    *{f"LPT{i}" for i in range(1, 10)},
}

# Safe UTF-8 byte cap leaving headroom for collision suffixes (_99) and temp .part names
MAX_FILENAME_BYTES = 200

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*$")
_SIZE_MULTIPLIERS: dict[str, int] = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1000,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1000**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1000**3,
    "gib": 1024**3,
}


def parse_size(spec: str) -> int:
    """Parse a human-readable byte size like '50MB', '10KB', '1.5GiB', or '4096'."""
    match = _SIZE_RE.match(spec)
    if not match:
        raise ValueError(
            f"Invalid size '{spec}'. Examples: 500KB, 50MB, 1.5GB, 1024"
        )
    number = float(match.group(1))
    unit = match.group(2).lower()
    if unit not in _SIZE_MULTIPLIERS:
        raise ValueError(
            f"Unknown size unit '{match.group(2)}' in '{spec}'. Use B, KB, MB, GB, KiB, MiB, GiB."
        )
    return int(number * _SIZE_MULTIPLIERS[unit])


def resolve_output_subdir(root_dir: Path, url: str) -> Path:
    """Build a safe subdirectory under ``root_dir`` mirroring the URL's host and directory path."""
    resolved_root = root_dir.resolve()
    parsed = urlparse(url)
    host = sanitize_filename((parsed.hostname or "unknown").lower(), max_bytes=120) or "unknown"

    raw_parts = [p for p in parsed.path.split("/")[:-1] if p]
    safe_parts = [host]
    for raw_part in raw_parts:
        decoded = unquote(raw_part)
        if decoded in {".", ".."}:
            continue
        cleaned = sanitize_filename(decoded, max_bytes=120)
        if cleaned and cleaned not in {".", ".."}:
            safe_parts.append(cleaned)

    target = root_dir.joinpath(*safe_parts)
    if not target.resolve().is_relative_to(resolved_root):
        raise ValueError(f"Refusing subdirectory outside output directory: {target}")
    return target


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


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
        # RFC 6266 standard filename="..." is NOT percent-encoded; preserve literal % chars
        raw_val = match.group("quoted") or match.group("unquoted")
        if raw_val:
            return raw_val.strip()

    return None


def sanitize_filename(name: str, max_bytes: int = MAX_FILENAME_BYTES) -> str:
    """Sanitize a filename against path traversal, OS reserved names, and byte-length limits."""
    raw = name.strip()
    # Strip any directory components from both POSIX and Windows separators
    basename = re.split(r"[/\\]", raw)[-1]
    cleaned = _INVALID_CHARS_RE.sub("_", basename)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" .")

    if not cleaned or cleaned in {".", ".."}:
        return ""

    # Avoid Windows reserved device names (e.g., CON, NUL, COM1.pdf)
    stem_part = cleaned.split(".", 1)[0].upper()
    if stem_part in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned.encode("utf-8")) > max_bytes:
        stem, dot, ext = cleaned.rpartition(".")
        ext_bytes = len(ext.encode("utf-8"))
        if dot and stem and 1 <= ext_bytes <= 15:
            allowed_stem_bytes = max(1, max_bytes - ext_bytes - 1)
            truncated_stem = _truncate_utf8(stem, allowed_stem_bytes).rstrip(" .")
            cleaned = f"{truncated_stem}.{ext}" if truncated_stem else _truncate_utf8(
                cleaned, max_bytes
            ).rstrip(" .")
        else:
            cleaned = _truncate_utf8(cleaned, max_bytes).rstrip(" .")

    return cleaned


def extension_from_content_type(content_type: str | None) -> str | None:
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
    ct_ext = extension_from_content_type(content_type)
    default_ext = ct_ext or (normalized_exts[0] if normalized_exts else ".pdf")

    candidate = parse_content_disposition(content_disposition)
    if candidate:
        safe = sanitize_filename(candidate)
        if safe:
            return _ensure_extension(safe, default_ext, normalized_exts)

    parsed = urlparse(url)
    # Unquote the URL path segment ONCE before sanitizing (avoids double-unquoting)
    raw_segment = unquote(parsed.path.rsplit("/", 1)[-1]) if parsed.path else ""
    path_name = sanitize_filename(raw_segment) if raw_segment else ""

    if path_name:
        lower = path_name.lower()
        if any(lower.endswith(ext) for ext in normalized_exts):
            return path_name
        if ct_ext and lower.endswith(ct_ext):
            return path_name
        # Replace dynamic script suffixes (e.g. download.php -> download.pdf),
        # but preserve dotted stems like arXiv IDs (2401.12345 -> 2401.12345.pdf).
        suffix_lower = Path(path_name).suffix.lower()
        if suffix_lower in _WEB_SCRIPT_EXTENSIONS:
            stem = Path(path_name).stem or "document"
            return sanitize_filename(f"{stem}{default_ext}")
        return _ensure_extension(path_name, default_ext, normalized_exts)

    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
    return f"document_{digest}{default_ext}"


def _ensure_extension(name: str, default_ext: str, allowed_exts: tuple[str, ...]) -> str:
    lower = name.lower()
    if any(lower.endswith(ext) for ext in allowed_exts):
        return name
    if lower.endswith(default_ext):
        return name
    # Preserve known alphabetic document extensions (e.g. .epub, .zip),
    # but append default_ext to numeric/versioned dots like 2401.12345 or v2.1
    suffix = Path(name).suffix.lower()
    if suffix and suffix in set(_CONTENT_TYPE_EXT.values()):
        return name
    return sanitize_filename(f"{name}{default_ext}")


def _is_nonempty_regular_file(path: Path) -> bool:
    return not path.is_symlink() and path.is_file() and path.stat().st_size > 0


def reserve_output_path(
    output_dir: Path,
    filename: str,
    reserved: set[str],
    *,
    skip_existing: bool = True,
    overwrite: bool = False,
) -> tuple[Path, bool]:
    """Choose a non-colliding output path safely inside ``output_dir`` and reserve it.

    Returns ``(path, should_skip)``.
    """
    resolved_dir = output_dir.resolve()
    safe_name = sanitize_filename(filename) or "document.pdf"
    stem = Path(safe_name).stem
    suffix = Path(safe_name).suffix
    candidate_name = safe_name
    counter = 1

    while True:
        candidate_path = output_dir / candidate_name
        key = f"{resolved_dir}/{candidate_name}".lower()

        # Defense-in-depth containment check
        if candidate_path.parent.resolve() != resolved_dir:
            raise ValueError(f"Refusing path outside output directory: {candidate_path}")

        if key not in reserved:
            is_link = candidate_path.is_symlink()
            is_dir = not is_link and candidate_path.is_dir()

            # Never overwrite or skip a directory or symlink; pick a numbered alternative
            if not is_link and not is_dir:
                if skip_existing and not overwrite and _is_nonempty_regular_file(candidate_path):
                    reserved.add(key)
                    return candidate_path, True

                # Existing 0-byte regular file can be cleanly replaced; non-empty needs overwrite
                has_nonempty_file = _is_nonempty_regular_file(candidate_path)
                if overwrite or not has_nonempty_file:
                    reserved.add(key)
                    return candidate_path, False

        candidate_name = f"{stem}_{counter}{suffix}"
        counter += 1
