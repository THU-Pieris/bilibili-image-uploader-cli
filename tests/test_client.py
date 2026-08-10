from __future__ import annotations

import json

import httpx
import pytest
from conftest import ImageFactory

from bilibili_image_uploader.client import AUTH_CHECK_URL, UPLOAD_URL, BilibiliClient
from bilibili_image_uploader.credentials import Credentials
from bilibili_image_uploader.errors import (
    ApiError,
    AuthenticationError,
    FileValidationError,
    NetworkError,
)
from bilibili_image_uploader.validation import inspect_image


def test_upload_request_and_cookie_free_public_verification(
    image_factory: ImageFactory,
) -> None:
    path = image_factory("space and ünicode.png", "PNG", (8, 6))
    image_bytes = path.read_bytes()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if str(request.url) == UPLOAD_URL:
            body = request.content
            assert request.method == "POST"
            assert b'name="bucket"' in body and b"openplatform" in body
            assert b'name="csrf"' in body and b"csrf-value" in body
            assert b'name="file"' in body and b"image/png" in body
            assert image_bytes in body
            assert request.headers["origin"] == "https://www.bilibili.com"
            cookie = request.headers["cookie"]
            assert "SESSDATA=session-value" in cookie
            assert "bili_jct=csrf-value" in cookie
            return httpx.Response(
                200,
                json={"code": 0, "message": "0", "data": {"location": "http://cdn.test/a.png"}},
                headers={"X-Bili-Trace-Id": "trace-123"},
            )
        assert str(request.url) == "https://cdn.test/a.png"
        assert "cookie" not in request.headers
        assert request.headers["referer"] == "https://blog.example/"
        assert request.headers["range"].startswith("bytes=0-")
        return httpx.Response(200, content=image_bytes, headers={"Content-Type": "image/png"})

    transport = httpx.MockTransport(handler)
    with BilibiliClient(
        Credentials("session-value", "csrf-value"),
        upload_transport=transport,
        public_transport=transport,
    ) as client:
        result = client.upload(
            inspect_image(path),
            public_referer="https://blog.example/",
        )

    assert result.url == "https://cdn.test/a.png"
    assert result.trace_id == "trace-123"
    assert result.publicly_verified is True
    assert len(requests) == 2


def test_skip_public_verification_makes_one_request(image_factory: ImageFactory) -> None:
    path = image_factory("only.png", "PNG", (3, 3))
    count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        return httpx.Response(
            200,
            json={"code": 0, "message": "0", "data": {"location": "//cdn.test/a.png"}},
        )

    with BilibiliClient(
        Credentials("session", "csrf"),
        upload_transport=httpx.MockTransport(handler),
    ) as client:
        result = client.upload(inspect_image(path), verify_public=False)

    assert result.url == "https://cdn.test/a.png"
    assert result.publicly_verified is None
    assert count == 1


@pytest.mark.parametrize("code", [-101, -111, -403])
def test_maps_authentication_codes(image_factory: ImageFactory, code: int) -> None:
    path = image_factory("auth.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": code, "message": "rejected"},
            headers={"X-Bili-Trace-Id": "trace-auth"},
        )

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(AuthenticationError) as captured,
    ):
        client.upload(inspect_image(path), verify_public=False)

    assert captured.value.api_code == code
    assert captured.value.trace_id == "trace-auth"


def test_maps_unknown_api_error(image_factory: ImageFactory) -> None:
    path = image_factory("api.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 12345, "message": "changed"})

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(ApiError, match="12345"),
    ):
        client.upload(inspect_image(path), verify_public=False)


def test_marks_rate_limit_api_code_retryable(image_factory: ImageFactory) -> None:
    path = image_factory("rate-limit.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": -509, "message": "rate limited"})

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(ApiError) as captured,
    ):
        client.upload(inspect_image(path), verify_public=False)

    assert captured.value.retryable is True


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 0, "message": "0"},
        {"code": 0, "message": "0", "data": {}},
        {"code": "0", "message": "0", "data": {"location": "https://cdn.test/a.png"}},
        [],
    ],
)
def test_rejects_malformed_success_payload(image_factory: ImageFactory, payload: object) -> None:
    path = image_factory("bad-response.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(ApiError),
    ):
        client.upload(inspect_image(path), verify_public=False)


def test_rejects_non_json_response(image_factory: ImageFactory) -> None:
    path = image_factory("html.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>risk control</html>")

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(ApiError, match="non-JSON"),
    ):
        client.upload(inspect_image(path), verify_public=False)


def test_rejects_http_error(image_factory: ImageFactory) -> None:
    path = image_factory("http.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server failure")

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(NetworkError, match="HTTP 500") as captured,
    ):
        client.upload(inspect_image(path), verify_public=False)

    assert captured.value.retryable is True
    assert captured.value.ambiguous is True
    assert captured.value.status_code == 500


def test_nonretryable_http_400_is_api_error(image_factory: ImageFactory) -> None:
    path = image_factory("http-400.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="bad request")

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(ApiError, match="HTTP 400") as captured,
    ):
        client.upload(inspect_image(path), verify_public=False)

    assert captured.value.retryable is False


def test_http_401_is_authentication_error(image_factory: ImageFactory) -> None:
    path = image_factory("http-401.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="expired")

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(AuthenticationError, match="HTTP 401"),
    ):
        client.upload(inspect_image(path), verify_public=False)


def test_client_reports_ambiguous_timeout_once(image_factory: ImageFactory) -> None:
    path = image_factory("timeout.png", "PNG", (3, 3))
    count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        raise httpx.ReadTimeout("ambiguous", request=request)

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(NetworkError, match="duplicate remote object") as captured,
    ):
        client.upload(inspect_image(path), verify_public=False)

    assert count == 1
    assert captured.value.retryable is True
    assert captured.value.ambiguous is True


def test_preserves_url_when_public_verification_fails(image_factory: ImageFactory) -> None:
    path = image_factory("verify.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == UPLOAD_URL:
            return httpx.Response(
                200,
                json={"code": 0, "message": "0", "data": {"location": "https://cdn.test/a.png"}},
            )
        assert "cookie" not in request.headers
        return httpx.Response(403, text="hotlink blocked")

    transport = httpx.MockTransport(handler)
    with BilibiliClient(
        Credentials("session", "csrf"),
        upload_transport=transport,
        public_transport=transport,
    ) as client:
        result = client.upload(inspect_image(path))

    assert result.url == "https://cdn.test/a.png"
    assert result.publicly_verified is False
    assert "HTTP 403" in (result.verification_error or "")


@pytest.mark.parametrize(
    "location",
    [
        "javascript:alert(1)",
        "https://user:password@cdn.test/a.png",
        "https://[/a.png",
        "https://cdn.test:bad/a.png",
        "/relative.png",
    ],
)
def test_rejects_hostile_result_urls(image_factory: ImageFactory, location: str) -> None:
    path = image_factory("hostile.png", "PNG", (3, 3))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 0, "message": "0", "data": {"location": location}},
        )

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(ApiError),
    ):
        client.upload(inspect_image(path), verify_public=False)


def test_refuses_file_changed_after_validation(image_factory: ImageFactory) -> None:
    path = image_factory("changed.png", "PNG", (3, 3))
    info = inspect_image(path)
    path.write_bytes(path.read_bytes() + b"changed")

    with (
        BilibiliClient(Credentials("session", "csrf")) as client,
        pytest.raises(FileValidationError, match="changed after validation"),
    ):
        client.upload(info, verify_public=False)


def test_read_only_credential_check() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == AUTH_CHECK_URL
        assert request.method == "GET"
        assert "SESSDATA=session" in request.headers["cookie"]
        return httpx.Response(200, json={"code": 0, "message": "0", "data": {"isLogin": True}})

    with BilibiliClient(
        Credentials("session", "csrf"),
        upload_transport=httpx.MockTransport(handler),
    ) as client:
        client.check_credentials()


def test_credential_check_rejects_logged_out() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=json.dumps({"code": -101, "message": "not logged in"}))

    with (
        BilibiliClient(
            Credentials("session", "csrf"),
            upload_transport=httpx.MockTransport(handler),
        ) as client,
        pytest.raises(AuthenticationError),
    ):
        client.check_credentials()
