from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path

import pytest
from conftest import ImageFactory

from bilibili_image_uploader.errors import FileValidationError
from bilibili_image_uploader.validation import detect_image_format, inspect_image


@pytest.mark.parametrize(
    ("filename", "image_format", "expected_format", "expected_mime"),
    [
        ("photo.jpg", "JPEG", "JPEG", "image/jpeg"),
        ("photo.JPEG", "JPEG", "JPEG", "image/jpeg"),
        ("photo.png", "PNG", "PNG", "image/png"),
        ("photo.gif", "GIF", "GIF", "image/gif"),
        ("photo.webp", "WEBP", "WEBP", "image/webp"),
    ],
)
def test_inspect_supported_images(
    image_factory: ImageFactory,
    filename: str,
    image_format: str,
    expected_format: str,
    expected_mime: str,
) -> None:
    path = image_factory(filename, image_format, (21, 13))
    before = path.read_bytes()

    info = inspect_image(path)

    assert info.path == path.resolve()
    assert info.format_name == expected_format
    assert info.mime_type == expected_mime
    assert (info.width, info.height) == (21, 13)
    assert info.sha256 == hashlib.sha256(before).hexdigest()
    assert path.read_bytes() == before


def test_rejects_extension_content_mismatch(image_factory: ImageFactory) -> None:
    path = image_factory("wrong.jpg", "PNG", (10, 10))

    with pytest.raises(FileValidationError, match="does not match"):
        inspect_image(path)


@pytest.mark.parametrize("name", ["missing.png", "image.svg", "image"])
def test_rejects_missing_or_unsupported_paths(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    if name != "missing.png":
        path.write_text("not an image", encoding="utf-8")

    with pytest.raises(FileValidationError):
        inspect_image(path)


def test_rejects_directory(tmp_path: Path) -> None:
    with pytest.raises(FileValidationError, match="regular file"):
        inspect_image(tmp_path)


def test_rejects_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "empty.png"
    path.touch()

    with pytest.raises(FileValidationError, match="empty"):
        inspect_image(path)


def test_rejects_local_size_limit(tmp_path: Path) -> None:
    path = tmp_path / "large.png"
    path.write_bytes(b"x" * 11)

    with pytest.raises(FileValidationError, match="configured local limit"):
        inspect_image(path, max_file_bytes=10)


def test_rejects_corrupt_image(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\ntruncated")

    with pytest.raises(FileValidationError, match="not a valid"):
        inspect_image(path)


def test_rejects_supported_extension_with_unsupported_image_format(
    image_factory: ImageFactory,
) -> None:
    path = image_factory("bitmap.png", "BMP", (4, 4))

    with pytest.raises(FileValidationError, match="not a valid supported image"):
        inspect_image(path)


def test_rejects_pixel_limit(image_factory: ImageFactory) -> None:
    path = image_factory("wide.png", "PNG", (11, 10))

    with pytest.raises(FileValidationError, match="110 pixels"):
        inspect_image(path, max_pixels=100)


def test_translates_pillow_decompression_bomb_error(tmp_path: Path) -> None:
    path = tmp_path / "bomb.png"
    ihdr_data = struct.pack(">IIBBBBB", 20_000, 10_000, 8, 2, 0, 0, 0)
    ihdr = b"IHDR" + ihdr_data
    png_header = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr_data))
        + ihdr
        + struct.pack(">I", zlib.crc32(ihdr))
    )
    path.write_bytes(png_header)

    with pytest.raises(FileValidationError, match="not a valid supported image"):
        inspect_image(path, max_pixels=300_000_000)


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        (b"\x89PNG\r\n\x1a\nrest", "PNG"),
        (b"\xff\xd8\xffrest", "JPEG"),
        (b"GIF89arest", "GIF"),
        (b"RIFF\x00\x00\x00\x00WEBPrest", "WEBP"),
        (b"<svg", None),
    ],
)
def test_detect_image_format(prefix: bytes, expected: str | None) -> None:
    assert detect_image_format(prefix) == expected


@pytest.mark.parametrize(("max_bytes", "max_pixels"), [(0, 100), (100, 0)])
def test_rejects_invalid_limits(
    image_factory: ImageFactory, max_bytes: int, max_pixels: int
) -> None:
    path = image_factory("limits.png", "PNG", (2, 2))
    with pytest.raises(ValueError):
        inspect_image(path, max_file_bytes=max_bytes, max_pixels=max_pixels)
