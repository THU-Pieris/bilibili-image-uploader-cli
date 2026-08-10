from __future__ import annotations

from collections.abc import Callable, Generator
from pathlib import Path

import pytest
from PIL import Image

from bilibili_image_uploader.credentials import CredentialStore

ImageFactory = Callable[[str, str | None, tuple[int, int]], Path]


class MemoryBackend:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str) -> str | None:
        return self.values.get((service, account))

    def set_password(self, service: str, account: str, password: str) -> None:
        self.values[(service, account)] = password

    def delete_password(self, service: str, account: str) -> None:
        self.values.pop((service, account), None)


@pytest.fixture
def memory_backend() -> MemoryBackend:
    return MemoryBackend()


@pytest.fixture
def credential_store(memory_backend: MemoryBackend) -> CredentialStore:
    return CredentialStore(memory_backend)


@pytest.fixture
def image_factory(tmp_path: Path) -> Generator[ImageFactory, None, None]:
    created: list[Path] = []

    def create(
        name: str = "image.png",
        image_format: str | None = None,
        size: tuple[int, int] = (16, 12),
    ) -> Path:
        path = tmp_path / name
        mode = "RGB" if (image_format or path.suffix.lower()) not in {"GIF"} else "P"
        image = Image.new(mode, size, color=(12, 34, 56) if mode == "RGB" else 1)
        image.save(path, format=image_format)
        created.append(path)
        return path

    yield create

    for path in created:
        assert path.exists()
