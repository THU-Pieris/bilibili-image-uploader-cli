from __future__ import annotations

import httpx
import pytest
from conftest import ImageFactory

from bilibili_image_uploader.client import AUTH_CHECK_URL, UPLOAD_URL, BilibiliClient
from bilibili_image_uploader.credentials import Credentials
from bilibili_image_uploader.errors import AuthenticationError, FileValidationError, NetworkError
from bilibili_image_uploader.validation import inspect_image


@pytest.mark.parametrize("timeout", [0.0, float("nan"), float("inf"), 86_400.1])
def test_rejects_invalid_timeout(timeout: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        BilibiliClient(Credentials("session", "csrf"), timeout_seconds=timeout)


def test_credential_check_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == AUTH_CHECK_URL
        return httpx.Response(503, text="unavailable")

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(NetworkError, match="HTTP 503"),
    ):
        client.check_credentials()


def test_credential_check_data_says_logged_out() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 0, "message": "0", "data": {"isLogin": False}},
        )

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(AuthenticationError, match="not logged in"),
    ):
        client.check_credentials()


@pytest.mark.parametrize("exception_type", [httpx.ReadTimeout, httpx.ConnectError])
def test_credential_check_transport_errors(
    exception_type: type[httpx.RequestError],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exception_type("failed", request=request)

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(NetworkError),
    ):
        client.check_credentials()


@pytest.mark.parametrize(
    ("public_response", "expected"),
    [
        (
            httpx.Response(200, content=b"not an image", headers={"Content-Type": "image/png"}),
            "recognizable",
        ),
        (
            httpx.Response(
                200,
                content=b"\x89PNG\r\n\x1a\nrest",
                headers={"Content-Type": "text/plain"},
            ),
            "non-image content type",
        ),
        (
            httpx.Response(
                200,
                content=b"\x89PNG\r\n\x1a\nrest",
                headers={"Content-Type": "image/jpeg"},
            ),
            "bytes are",
        ),
    ],
)
def test_public_verification_content_failures(
    image_factory: ImageFactory,
    public_response: httpx.Response,
    expected: str,
) -> None:
    path = image_factory("public.png", "PNG", (4, 4))

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == UPLOAD_URL:
            return httpx.Response(
                200,
                json={"code": 0, "message": "0", "data": {"location": "https://cdn.test/a.png"}},
            )
        return public_response

    transport = httpx.MockTransport(handler)
    with BilibiliClient(
        Credentials("session", "csrf"),
        upload_transport=transport,
        public_transport=transport,
    ) as client:
        result = client.upload(inspect_image(path))

    assert result.publicly_verified is False
    assert expected in (result.verification_error or "")


def test_public_verification_timeout_preserves_url(image_factory: ImageFactory) -> None:
    path = image_factory("public-timeout.png", "PNG", (4, 4))

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == UPLOAD_URL:
            return httpx.Response(
                200,
                json={"code": 0, "message": "0", "data": {"location": "https://cdn.test/a.png"}},
            )
        raise httpx.ReadTimeout("timeout", request=request)

    transport = httpx.MockTransport(handler)
    with BilibiliClient(
        Credentials("session", "csrf"),
        upload_transport=transport,
        public_transport=transport,
    ) as client:
        result = client.upload(inspect_image(path))

    assert result.url == "https://cdn.test/a.png"
    assert result.publicly_verified is False
    assert "timed out" in (result.verification_error or "")


@pytest.mark.parametrize(
    "referer",
    [
        "relative",
        "https://user:password@example.com/",
        "https://[/",
        "https://example.com:bad/",
    ],
)
def test_invalid_public_referer_is_reported(
    image_factory: ImageFactory,
    referer: str,
) -> None:
    path = image_factory("referer.png", "PNG", (4, 4))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 0, "message": "0", "data": {"location": "https://cdn.test/a.png"}},
        )

    with BilibiliClient(
        Credentials("session", "csrf"),
        upload_transport=httpx.MockTransport(handler),
    ) as client:
        result = client.upload(inspect_image(path), public_referer=referer)

    assert result.publicly_verified is False
    assert "Referer" in (result.verification_error or "")


def test_missing_file_after_validation_is_rejected(image_factory: ImageFactory) -> None:
    path = image_factory("removed.png", "PNG", (4, 4))
    original = path.read_bytes()
    info = inspect_image(path)
    path.unlink()

    try:
        with (
            BilibiliClient(Credentials("session", "csrf")) as client,
            pytest.raises(FileValidationError, match="no longer readable"),
        ):
            client.upload(info, verify_public=False)
    finally:
        path.write_bytes(original)
