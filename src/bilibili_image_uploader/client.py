"""HTTP client for Bilibili's web image upload endpoint."""

from __future__ import annotations

import math
from types import TracebackType
from urllib.parse import SplitResult, urlsplit, urlunsplit

import httpx

from .credentials import Credentials
from .errors import (
    ApiError,
    AuthenticationError,
    FileValidationError,
    NetworkError,
    PublicVerificationError,
)
from .models import ImageInfo, UploadResult
from .validation import FORMAT_MIME, detect_image_format

UPLOAD_URL = "https://api.bilibili.com/x/upload/web/image"
AUTH_CHECK_URL = "https://api.bilibili.com/x/web-interface/nav"
DEFAULT_PUBLIC_REFERER = "https://example.com/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_PUBLIC_PREFIX_BYTES = 65_536
MAX_TIMEOUT_SECONDS = 86_400.0
RETRYABLE_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}
RETRYABLE_API_CODES = {-509}


class BilibiliClient:
    """Synchronous, single-user Bilibili upload client."""

    def __init__(
        self,
        credentials: Credentials,
        *,
        timeout_seconds: float = 60.0,
        upload_transport: httpx.BaseTransport | None = None,
        public_transport: httpx.BaseTransport | None = None,
    ) -> None:
        if (
            not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or timeout_seconds > MAX_TIMEOUT_SECONDS
        ):
            raise ValueError(
                f"timeout_seconds must be finite and between 0 and {MAX_TIMEOUT_SECONDS:g}"
            )
        self._credentials = credentials
        self._timeout = httpx.Timeout(
            connect=min(10.0, timeout_seconds),
            read=timeout_seconds,
            write=timeout_seconds,
            pool=min(10.0, timeout_seconds),
        )
        self._upload_transport = upload_transport
        self._public_transport = public_transport
        self._upload_client: httpx.Client | None = None
        self._public_client: httpx.Client | None = None

    def __enter__(self) -> BilibiliClient:
        self._ensure_clients()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._upload_client is not None:
            self._upload_client.close()
            self._upload_client = None
        if self._public_client is not None:
            self._public_client.close()
            self._public_client = None

    def check_credentials(self) -> None:
        """Perform a read-only authenticated request."""

        upload_client, _ = self._ensure_clients()
        try:
            response = upload_client.get(
                AUTH_CHECK_URL,
                headers=self._browser_headers(),
            )
        except httpx.TimeoutException as exc:
            raise NetworkError("Timed out while checking Bilibili credentials.") from exc
        except httpx.HTTPError as exc:
            raise NetworkError(f"Could not check Bilibili credentials: {exc}") from exc

        trace_id = _trace_id(response)
        if not response.is_success:
            raise NetworkError(
                _with_trace(f"Credential check returned HTTP {response.status_code}.", trace_id)
            )
        payload = _json_object(response, trace_id=trace_id)
        code, message = _api_status(payload, trace_id=trace_id)
        if code != 0:
            raise AuthenticationError(
                _with_trace(
                    f"Bilibili rejected the credentials (code {code}: {message}).", trace_id
                ),
                api_code=code,
                trace_id=trace_id,
            )
        data = payload.get("data")
        if not isinstance(data, dict) or data.get("isLogin") is not True:
            raise AuthenticationError(
                _with_trace("Bilibili reports that the account is not logged in.", trace_id),
                api_code=code,
                trace_id=trace_id,
            )

    def upload(
        self,
        image: ImageInfo,
        *,
        verify_public: bool = True,
        public_referer: str = DEFAULT_PUBLIC_REFERER,
    ) -> UploadResult:
        upload_client, _ = self._ensure_clients()
        _ensure_file_unchanged(image)

        try:
            with image.path.open("rb") as file_handle:
                response = upload_client.post(
                    UPLOAD_URL,
                    data={"bucket": "openplatform", "csrf": self._credentials.bili_jct},
                    files={"file": (image.path.name, file_handle, image.mime_type)},
                    headers=self._browser_headers(),
                )
        except OSError as exc:
            raise FileValidationError(f"Could not read image for upload: {image.path}") from exc
        except httpx.ConnectTimeout as exc:
            raise NetworkError("Timed out while connecting to Bilibili.") from exc
        except httpx.PoolTimeout as exc:
            raise NetworkError("Timed out while waiting for an HTTP connection.") from exc
        except (httpx.ReadTimeout, httpx.WriteTimeout) as exc:
            raise NetworkError(
                "The upload timed out. Bilibili may have received the image; "
                "retrying can create a duplicate remote object.",
                ambiguous=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise NetworkError(
                f"Could not upload to Bilibili: {exc}",
                ambiguous=True,
            ) from exc

        trace_id = _trace_id(response)
        if not response.is_success:
            preview = _safe_preview(response.text)
            detail = f"Bilibili returned HTTP {response.status_code}"
            if preview:
                detail += f": {preview}"
            detail = _with_trace(detail, trace_id)
            if response.status_code in {401, 403}:
                raise AuthenticationError(detail, trace_id=trace_id)
            if response.status_code in RETRYABLE_HTTP_STATUSES:
                raise NetworkError(
                    detail,
                    ambiguous=response.status_code >= 500,
                    status_code=response.status_code,
                )
            raise ApiError(detail, trace_id=trace_id)

        payload = _json_object(response, trace_id=trace_id)
        code, message = _api_status(payload, trace_id=trace_id)
        if code != 0:
            error_message = _with_trace(
                f"Bilibili rejected the upload (code {code}: {message}).", trace_id
            )
            if code in {-101, -111, -403}:
                raise AuthenticationError(
                    error_message,
                    api_code=code,
                    trace_id=trace_id,
                )
            raise ApiError(
                error_message,
                api_code=code,
                trace_id=trace_id,
                retryable=code in RETRYABLE_API_CODES,
            )

        data = payload.get("data")
        if not isinstance(data, dict):
            raise ApiError(
                _with_trace("Bilibili returned success without a data object.", trace_id),
                api_code=code,
                trace_id=trace_id,
            )
        location = data.get("location")
        if not isinstance(location, str) or not location.strip():
            raise ApiError(
                _with_trace("Bilibili returned success without an image location.", trace_id),
                api_code=code,
                trace_id=trace_id,
            )
        url = _normalize_image_url(location)

        if not verify_public:
            return UploadResult(
                image=image,
                url=url,
                trace_id=trace_id,
                publicly_verified=None,
            )

        try:
            self.verify_public_url(url, public_referer=public_referer)
        except PublicVerificationError as exc:
            return UploadResult(
                image=image,
                url=url,
                trace_id=trace_id,
                publicly_verified=False,
                verification_error=str(exc),
            )
        return UploadResult(
            image=image,
            url=url,
            trace_id=trace_id,
            publicly_verified=True,
        )

    def verify_public_url(self, url: str, *, public_referer: str) -> None:
        """Confirm that the returned URL is externally readable without Bilibili cookies."""

        _, public_client = self._ensure_clients()
        normalized_url = _normalize_image_url(url)
        referer = normalize_public_referer(public_referer)
        headers = {
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            "Range": f"bytes=0-{MAX_PUBLIC_PREFIX_BYTES - 1}",
            "Referer": referer,
            "User-Agent": USER_AGENT,
        }
        try:
            with public_client.stream("GET", normalized_url, headers=headers) as response:
                if response.status_code not in {200, 206}:
                    raise PublicVerificationError(
                        f"Public image check returned HTTP {response.status_code}. "
                        "The upload URL was preserved, but external hotlinking was not verified."
                    )
                content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                prefix = bytearray()
                for chunk in response.iter_bytes():
                    remaining = MAX_PUBLIC_PREFIX_BYTES - len(prefix)
                    prefix.extend(chunk[:remaining])
                    if len(prefix) >= MAX_PUBLIC_PREFIX_BYTES:
                        break
        except PublicVerificationError:
            raise
        except httpx.TimeoutException as exc:
            raise PublicVerificationError(
                "The image uploaded, but its public URL timed out during verification."
            ) from exc
        except httpx.HTTPError as exc:
            raise PublicVerificationError(
                f"The image uploaded, but its public URL could not be verified: {exc}"
            ) from exc

        remote_format = detect_image_format(bytes(prefix))
        if remote_format is None:
            raise PublicVerificationError(
                "The upload URL did not return recognizable JPEG, PNG, GIF, or WebP bytes."
            )
        if content_type and not content_type.startswith("image/"):
            raise PublicVerificationError(
                f"The upload URL returned non-image content type {content_type!r}."
            )
        expected_mime = FORMAT_MIME[remote_format]
        if content_type and content_type != expected_mime:
            raise PublicVerificationError(
                f"The upload URL returned {content_type!r}, but its bytes are {expected_mime!r}."
            )

    def _ensure_clients(self) -> tuple[httpx.Client, httpx.Client]:
        if self._upload_client is None:
            self._upload_client = httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                transport=self._upload_transport,
                cookies=self._cookies(),
            )
        if self._public_client is None:
            public_transport = (
                self._public_transport
                if self._public_transport is not None
                else self._upload_transport
            )
            self._public_client = httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                transport=public_transport,
            )
        return self._upload_client, self._public_client

    def _cookies(self) -> dict[str, str]:
        return {
            "SESSDATA": self._credentials.sessdata,
            "bili_jct": self._credentials.bili_jct,
        }

    @staticmethod
    def _browser_headers() -> dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://www.bilibili.com",
            "Referer": "https://www.bilibili.com/",
            "User-Agent": USER_AGENT,
        }


def _ensure_file_unchanged(image: ImageInfo) -> None:
    try:
        current = image.path.stat()
    except OSError as exc:
        raise FileValidationError(f"Image is no longer readable: {image.path}") from exc
    if current.st_size != image.size_bytes or current.st_mtime_ns != image.mtime_ns:
        raise FileValidationError(
            f"Image changed after validation; refusing to upload: {image.path}"
        )


def _json_object(response: httpx.Response, *, trace_id: str | None) -> dict[str, object]:
    try:
        decoded: object = response.json()
    except ValueError as exc:
        preview = _safe_preview(response.text)
        detail = "Bilibili returned a non-JSON response"
        if preview:
            detail += f": {preview}"
        raise ApiError(_with_trace(detail, trace_id), trace_id=trace_id) from exc
    if not isinstance(decoded, dict):
        raise ApiError(_with_trace("Bilibili returned a non-object JSON response.", trace_id))
    return {str(key): value for key, value in decoded.items()}


def _api_status(payload: dict[str, object], *, trace_id: str | None) -> tuple[int, str]:
    code = payload.get("code")
    if isinstance(code, bool) or not isinstance(code, int):
        raise ApiError(_with_trace("Bilibili response is missing an integer code.", trace_id))
    message_value = payload.get("message", "Unknown error")
    message = message_value if isinstance(message_value, str) else str(message_value)
    return code, _safe_preview(message) or "Unknown error"


def _normalize_image_url(location: str) -> str:
    value = location.strip()
    if value.startswith("//"):
        value = f"https:{value}"
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        _ = parts.port
    except ValueError as exc:
        raise ApiError("Bilibili returned a malformed image URL.") from exc
    if parts.scheme == "http":
        parts = SplitResult("https", parts.netloc, parts.path, parts.query, parts.fragment)
    if parts.scheme != "https" or not hostname:
        raise ApiError("Bilibili returned an invalid image URL.")
    if parts.username is not None or parts.password is not None:
        raise ApiError("Bilibili returned an unsafe image URL containing user information.")
    return urlunsplit(parts)


def normalize_public_referer(referer: str) -> str:
    """Validate and normalize the external Referer used for a public URL check."""

    try:
        parts = urlsplit(referer.strip())
        hostname = parts.hostname
        _ = parts.port
    except ValueError as exc:
        raise PublicVerificationError("The public-check Referer is malformed.") from exc
    if parts.scheme not in {"http", "https"} or not hostname:
        raise PublicVerificationError("The public-check Referer must be an absolute HTTP(S) URL.")
    if parts.username is not None or parts.password is not None:
        raise PublicVerificationError("The public-check Referer cannot contain user information.")
    return urlunsplit(parts)


def _trace_id(response: httpx.Response) -> str | None:
    for header in ("x-bili-trace-id", "bili-trace-id"):
        value = response.headers.get(header)
        if value:
            return _safe_preview(value)
    return None


def _safe_preview(value: str, limit: int = 300) -> str:
    collapsed = " ".join(value.replace("\x00", "").split())
    if len(collapsed) <= limit:
        return collapsed
    return f"{collapsed[: limit - 1]}…"


def _with_trace(message: str, trace_id: str | None) -> str:
    return f"{message} Trace ID: {trace_id}" if trace_id else message
