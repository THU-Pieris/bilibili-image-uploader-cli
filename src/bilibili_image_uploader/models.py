"""Typed value objects shared by validation, HTTP, and CLI layers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ImageInfo:
    path: Path
    size_bytes: int
    mtime_ns: int
    width: int
    height: int
    format_name: str
    mime_type: str
    sha256: str

    def as_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "size_bytes": self.size_bytes,
            "width": self.width,
            "height": self.height,
            "format": self.format_name,
            "mime_type": self.mime_type,
            "sha256": self.sha256,
        }


@dataclass(frozen=True, slots=True)
class UploadResult:
    image: ImageInfo
    url: str
    trace_id: str | None
    publicly_verified: bool | None
    verification_error: str | None = None
    attempts: int = 1

    def as_dict(self) -> dict[str, object]:
        result = self.image.as_dict()
        result.update(
            {
                "stage": "upload",
                "status": (
                    "uploaded" if self.publicly_verified is not False else "uploaded_unverified"
                ),
                "url": self.url,
                "publicly_verified": self.publicly_verified,
                "attempts": self.attempts,
            }
        )
        if self.trace_id:
            result["trace_id"] = self.trace_id
        if self.verification_error:
            result["verification_error"] = self.verification_error
        return result
