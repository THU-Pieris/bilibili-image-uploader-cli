"""Lossless local image validation."""

from __future__ import annotations

import hashlib
import warnings
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from .errors import FileValidationError
from .models import ImageInfo

DEFAULT_MAX_FILE_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_PIXELS = 100_000_000

FORMAT_MIME = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "GIF": "image/gif",
    "WEBP": "image/webp",
}

FORMAT_EXTENSIONS = {
    "JPEG": {".jpg", ".jpeg"},
    "PNG": {".png"},
    "GIF": {".gif"},
    "WEBP": {".webp"},
}

SUPPORTED_EXTENSIONS = frozenset(
    extension for extensions in FORMAT_EXTENSIONS.values() for extension in extensions
)


def detect_image_format(prefix: bytes) -> str | None:
    """Recognize supported image types from their signatures."""

    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if prefix.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if prefix.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if len(prefix) >= 12 and prefix[:4] == b"RIFF" and prefix[8:12] == b"WEBP":
        return "WEBP"
    return None


def inspect_image(
    path: str | Path,
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_pixels: int = DEFAULT_MAX_PIXELS,
) -> ImageInfo:
    """Validate an image without changing or re-encoding it."""

    if max_file_bytes <= 0:
        raise ValueError("max_file_bytes must be positive")
    if max_pixels <= 0:
        raise ValueError("max_pixels must be positive")

    candidate = Path(path).expanduser()
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise FileValidationError(
            f"Image does not exist or cannot be resolved: {candidate}"
        ) from exc

    if not resolved.is_file():
        raise FileValidationError(f"Not a regular file: {resolved}")

    try:
        before = resolved.stat()
    except OSError as exc:
        raise FileValidationError(f"Cannot read file metadata: {resolved}") from exc

    if before.st_size == 0:
        raise FileValidationError(f"Image is empty: {resolved}")
    if before.st_size > max_file_bytes:
        limit_mib = max_file_bytes / (1024 * 1024)
        raise FileValidationError(
            f"Image is {before.st_size} bytes; the configured local limit is {limit_mib:g} MiB: "
            f"{resolved}"
        )

    suffix = resolved.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        allowed = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise FileValidationError(
            f"Unsupported extension {suffix or '(none)'}; use one of: {allowed}"
        )

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(resolved, formats=tuple(FORMAT_MIME)) as image:
                format_name = (image.format or "").upper()
                width, height = image.size
                image.verify()
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        Image.DecompressionBombWarning,
        Image.DecompressionBombError,
    ) as exc:
        raise FileValidationError(f"File is not a valid supported image: {resolved}") from exc

    if format_name not in FORMAT_MIME:
        supported = ", ".join(FORMAT_MIME)
        raise FileValidationError(
            f"Unsupported image format {format_name or '(unknown)'}; supported formats: {supported}"
        )
    if suffix not in FORMAT_EXTENSIONS[format_name]:
        expected = ", ".join(sorted(FORMAT_EXTENSIONS[format_name]))
        raise FileValidationError(
            f"Extension {suffix} does not match detected {format_name} data; expected {expected}"
        )
    if width <= 0 or height <= 0:
        raise FileValidationError(f"Image dimensions must be positive: {resolved}")
    if width * height > max_pixels:
        raise FileValidationError(
            f"Image has {width * height:,} pixels; the local limit is {max_pixels:,}: {resolved}"
        )

    digest = hashlib.sha256()
    try:
        with resolved.open("rb") as file_handle:
            for chunk in iter(lambda: file_handle.read(1024 * 1024), b""):
                digest.update(chunk)
        after = resolved.stat()
    except OSError as exc:
        raise FileValidationError(f"Cannot read image: {resolved}") from exc

    if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
        raise FileValidationError(f"Image changed while it was being validated: {resolved}")

    return ImageInfo(
        path=resolved,
        size_bytes=before.st_size,
        mtime_ns=before.st_mtime_ns,
        width=width,
        height=height,
        format_name=format_name,
        mime_type=FORMAT_MIME[format_name],
        sha256=digest.hexdigest(),
    )
