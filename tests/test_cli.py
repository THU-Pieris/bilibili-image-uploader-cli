from __future__ import annotations

import io
import json
import os
from pathlib import Path
from types import TracebackType
from typing import Any, ClassVar, cast

import pytest
from conftest import ImageFactory, MemoryBackend

import bilibili_image_uploader.cli as cli_module
from bilibili_image_uploader.cli import main
from bilibili_image_uploader.credentials import Credentials, CredentialStore
from bilibili_image_uploader.errors import (
    ApiError,
    AuthenticationError,
    ExitCode,
    NetworkError,
    OutputError,
)
from bilibili_image_uploader.models import ImageInfo, UploadResult
from bilibili_image_uploader.validation import inspect_image

_REAL_DEFAULT_OUTPUT_DIR = cli_module._default_output_dir


@pytest.fixture(autouse=True)
def isolated_output_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    output_dir = tmp_path / "saved-output"
    monkeypatch.setattr(cli_module, "_default_output_dir", lambda: output_dir)
    return output_dir


def _saved_payload(output_dir: Path) -> dict[str, Any]:
    json_files = list(output_dir.glob("bili-img-*.json"))
    assert len(json_files) == 1
    payload: object = json.loads(json_files[0].read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return cast(dict[str, Any], payload)


def _saved_urls_bytes(output_dir: Path) -> bytes:
    url_files = list(output_dir.glob("bili-img-*-urls.txt"))
    assert len(url_files) == 1
    return url_files[0].read_bytes()


def test_auth_set_status_and_clear(memory_backend: MemoryBackend) -> None:
    store = CredentialStore(memory_backend)
    answers = iter(["session-value", "csrf-value"])
    stdout = io.StringIO()

    assert (
        main(
            ["auth", "set"],
            store=store,
            environ={},
            getpass_func=lambda prompt: next(answers),
            stdout=stdout,
        )
        == 0
    )
    assert "session-value" not in stdout.getvalue()
    assert store.load() == Credentials("session-value", "csrf-value")

    stdout = io.StringIO()
    assert main(["auth", "status"], store=store, environ={}, stdout=stdout) == 0
    assert "credential-manager" in stdout.getvalue()

    stdout = io.StringIO()
    assert main(["auth", "clear", "--yes"], store=store, stdout=stdout) == 0
    assert store.load() is None


def test_auth_clear_can_be_cancelled(credential_store: CredentialStore) -> None:
    credential_store.save(Credentials("session", "csrf"))
    stdout = io.StringIO()

    code = main(
        ["auth", "clear"],
        store=credential_store,
        input_func=lambda prompt: "n",
        stdout=stdout,
    )

    assert code == 0
    assert credential_store.load() is not None
    assert "No credentials were removed" in stdout.getvalue()


def test_auth_status_missing_is_exit_3(credential_store: CredentialStore) -> None:
    stdout = io.StringIO()
    assert (
        main(["auth", "status"], store=credential_store, environ={}, stdout=stdout)
        == ExitCode.CREDENTIALS
    )


def test_upload_missing_credentials_is_exit_3(
    image_factory: ImageFactory, credential_store: CredentialStore
) -> None:
    path = image_factory("missing-creds.png", "PNG", (4, 4))
    stderr = io.StringIO()

    code = main(
        ["upload", str(path)],
        store=credential_store,
        environ={},
        stderr=stderr,
    )

    assert code == ExitCode.CREDENTIALS
    assert "not configured" in stderr.getvalue()


class FakeClient:
    results: ClassVar[list[UploadResult | Exception]] = []
    checked: ClassVar[bool] = False
    upload_paths: ClassVar[list[Path]] = []

    def __init__(self, credentials: Credentials, *, timeout_seconds: float = 60.0) -> None:
        self.credentials = credentials
        self.timeout_seconds = timeout_seconds

    def __enter__(self) -> FakeClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None

    def check_credentials(self) -> None:
        self.__class__.checked = True

    def upload(
        self,
        image: ImageInfo,
        *,
        verify_public: bool = True,
        public_referer: str,
    ) -> UploadResult:
        self.__class__.upload_paths.append(image.path)
        item = self.__class__.results.pop(0)
        if isinstance(item, Exception):
            raise item
        assert item.image.path == image.path
        return item


def _result(image: ImageInfo, *, verified: bool | None = True) -> UploadResult:
    return UploadResult(
        image=image,
        url=f"https://cdn.test/{image.path.name}",
        trace_id=None,
        publicly_verified=verified,
        verification_error=None if verified is not False else "blocked",
    )


def _configured_store() -> CredentialStore:
    store = CredentialStore(MemoryBackend())
    store.save(Credentials("session", "csrf"))
    return store


def test_upload_url_output(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    isolated_output_dir: Path,
) -> None:
    path = image_factory("cli.png", "PNG", (4, 4))
    image = inspect_image(path)
    FakeClient.results = [_result(image)]
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    stdout, stderr = io.StringIO(), io.StringIO()

    code = main(
        ["upload", str(path)],
        store=_configured_store(),
        environ={},
        stdout=stdout,
        stderr=stderr,
    )

    assert code == 0
    assert stdout.getvalue() == "https://cdn.test/cli.png\n"
    assert "saved results JSON" in stderr.getvalue()
    assert "saved raw URL list" in stderr.getvalue()
    assert _saved_urls_bytes(isolated_output_dir) == b"https://cdn.test/cli.png\n"
    payload = _saved_payload(isolated_output_dir)
    assert payload["urls"] == ["https://cdn.test/cli.png"]


def test_upload_markdown_and_alt(
    monkeypatch: pytest.MonkeyPatch, image_factory: ImageFactory
) -> None:
    path = image_factory("post [cover].png", "PNG", (4, 4))
    image = inspect_image(path)
    FakeClient.results = [_result(image)]
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    stdout = io.StringIO()

    code = main(
        ["upload", str(path), "--format", "markdown", "--alt", "A [cover]"],
        store=_configured_store(),
        environ={},
        stdout=stdout,
    )

    assert code == 0
    assert (
        stdout.getvalue() == "![A \\[cover\\]](https://cdn.test/post%20[cover].png)\n"
        or stdout.getvalue() == "![A \\[cover\\]](https://cdn.test/post [cover].png)\n"
    )


def test_json_output_for_unverified_upload(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    isolated_output_dir: Path,
) -> None:
    path = image_factory("json.png", "PNG", (4, 4))
    image = inspect_image(path)
    FakeClient.results = [_result(image, verified=False)]
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    stdout = io.StringIO()

    code = main(
        ["upload", str(path), "--format", "json"],
        store=_configured_store(),
        environ={},
        stdout=stdout,
    )

    assert stdout.getvalue() == ""
    payload = _saved_payload(isolated_output_dir)
    assert code == ExitCode.PUBLIC_VERIFICATION
    assert payload["urls"] == [f"https://cdn.test/{path.name}"]
    assert payload["failed"] == []
    assert payload["results"][0]["status"] == "uploaded_unverified"
    assert payload["results"][0]["attempts"] == 1
    assert payload["results"][0]["url"].startswith("https://")
    assert _saved_urls_bytes(isolated_output_dir) == f"https://cdn.test/{path.name}\n".encode()


def test_prevalidation_failure_prevents_upload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    isolated_output_dir: Path,
) -> None:
    class MustNotConstruct:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("HTTP client should not be created")

    monkeypatch.setattr(cli_module, "BilibiliClient", MustNotConstruct)
    missing = tmp_path / "missing.png"
    stdout, stderr = io.StringIO(), io.StringIO()

    code = main(
        ["upload", str(missing), "--format", "json"],
        store=_configured_store(),
        environ={},
        stdout=stdout,
        stderr=stderr,
    )

    assert code == ExitCode.FILE_VALIDATION
    assert stdout.getvalue() == ""
    assert _saved_payload(isolated_output_dir)["results"][0]["status"] == "failed"
    assert _saved_urls_bytes(isolated_output_dir) == b""


def test_text_prevalidation_failure_reports_no_upload(tmp_path: Path) -> None:
    stderr = io.StringIO()

    code = main(
        ["upload", str(tmp_path / "missing.png")],
        store=_configured_store(),
        environ={},
        stderr=stderr,
    )

    assert code == ExitCode.FILE_VALIDATION
    assert "No files were uploaded" in stderr.getvalue()


def test_partial_batch_exit_code(
    monkeypatch: pytest.MonkeyPatch, image_factory: ImageFactory
) -> None:
    first = image_factory("first.png", "PNG", (4, 4))
    second = image_factory("second.png", "PNG", (4, 4))
    first_info = inspect_image(first)
    FakeClient.results = [_result(first_info), AuthenticationError("expired", api_code=-101)]
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    stdout, stderr = io.StringIO(), io.StringIO()

    code = main(
        ["upload", str(first), str(second)],
        store=_configured_store(),
        environ={},
        stdout=stdout,
        stderr=stderr,
    )

    assert code == ExitCode.PARTIAL_SUCCESS
    assert "https://cdn.test/first.png" in stdout.getvalue()
    assert "expired" in stderr.getvalue()


def test_single_auth_failure_json_contains_api_metadata(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    isolated_output_dir: Path,
) -> None:
    path = image_factory("expired.png", "PNG", (4, 4))
    FakeClient.results = [AuthenticationError("expired", api_code=-101, trace_id="trace-expired")]
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    stdout = io.StringIO()

    code = main(
        ["upload", str(path), "--format", "json"],
        store=_configured_store(),
        environ={},
        stdout=stdout,
    )

    assert stdout.getvalue() == ""
    result = _saved_payload(isolated_output_dir)["results"][0]
    assert code == ExitCode.AUTHENTICATION
    assert result["api_code"] == -101
    assert result["trace_id"] == "trace-expired"


def test_auth_check_uses_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClient.checked = False
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    stdout = io.StringIO()

    code = main(
        ["auth", "check"],
        store=_configured_store(),
        environ={},
        stdout=stdout,
    )

    assert code == 0
    assert FakeClient.checked is True
    assert "are valid" in stdout.getvalue()


def test_bad_alt_usage_is_exit_2(image_factory: ImageFactory) -> None:
    path = image_factory("alt.png", "PNG", (4, 4))
    stderr = io.StringIO()

    code = main(
        ["upload", str(path), "--alt", "bad"],
        store=_configured_store(),
        environ={},
        stderr=stderr,
    )

    assert code == ExitCode.USAGE
    assert "--alt requires" in stderr.getvalue()


@pytest.mark.parametrize(
    "arguments",
    [
        ["upload", "file.png", "--timeout", "not-a-number"],
        ["upload", "file.png", "--timeout", "0"],
        ["upload", "file.png", "--timeout", "nan"],
        ["upload", "file.png", "--timeout", "inf"],
        ["upload", "file.png", "--timeout", "86400.1"],
        ["upload", "file.png", "--retries", "not-an-integer"],
        ["upload", "file.png", "--retries", "-1"],
        ["upload", "file.png", "--retries", "11"],
        ["upload", "file.png", "--retry-delay", "nan"],
        ["upload", "file.png", "--retry-delay", "-1"],
        ["upload", "file.png", "--retry-delay", "31"],
        ["upload", "file.png", "--max-size-mb", "1e-20"],
        ["upload", "file.png", "--max-size-mb", "1e308"],
        ["upload", "file.png", "--public-referer", "https://[/"],
        ["upload", "file.png", "--public-referer", "https://example.com:bad/"],
        ["upload", "file.png", "--max-pixels", "not-an-integer"],
        ["upload", "file.png", "--max-pixels", "0"],
    ],
)
def test_invalid_numeric_arguments_are_usage_errors(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as captured:
        main(arguments)
    assert captured.value.code == ExitCode.USAGE


def test_folder_upload_is_sorted_nonrecursive_and_deduplicated(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    tmp_path: Path,
    isolated_output_dir: Path,
) -> None:
    folder = tmp_path / "batch"
    nested = folder / "nested"
    nested.mkdir(parents=True)
    first = image_factory("batch/A.PNG", "PNG", (4, 4))
    second = image_factory("batch/b.jpg", "JPEG", (4, 4))
    image_factory("batch/nested/ignored.webp", "WEBP", (4, 4))
    (folder / "notes.txt").write_text("ignore me", encoding="utf-8")
    first_info = inspect_image(first)
    second_info = inspect_image(second)
    FakeClient.results = [_result(first_info), _result(second_info)]
    FakeClient.upload_paths = []
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    stdout = io.StringIO()

    code = main(
        ["upload", str(folder), str(first), "--format", "json"],
        store=_configured_store(),
        environ={},
        stdout=stdout,
    )

    assert stdout.getvalue() == ""
    payload = _saved_payload(isolated_output_dir)
    assert code == ExitCode.SUCCESS
    assert FakeClient.upload_paths == [first.resolve(), second.resolve()]
    assert payload["urls"] == [
        "https://cdn.test/A.PNG",
        "https://cdn.test/b.jpg",
    ]
    assert payload["failed"] == []
    assert payload["summary"] == {"discovered": 2, "uploaded": 2, "failed": 0}
    assert _saved_urls_bytes(isolated_output_dir) == (
        b"https://cdn.test/A.PNG\nhttps://cdn.test/b.jpg\n"
    )


def test_folder_batch_continues_after_corrupt_image(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    tmp_path: Path,
    isolated_output_dir: Path,
) -> None:
    folder = tmp_path / "mixed"
    folder.mkdir()
    corrupt = folder / "a-corrupt.png"
    corrupt.write_bytes(b"not an image")
    valid = image_factory("mixed/b-valid.png", "PNG", (4, 4))
    valid_info = inspect_image(valid)
    FakeClient.results = [_result(valid_info)]
    FakeClient.upload_paths = []
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    stdout = io.StringIO()

    code = main(
        ["upload", str(folder), "--format", "json"],
        store=_configured_store(),
        environ={},
        stdout=stdout,
    )

    assert stdout.getvalue() == ""
    payload = _saved_payload(isolated_output_dir)
    assert code == ExitCode.PARTIAL_SUCCESS
    assert payload["urls"] == ["https://cdn.test/b-valid.png"]
    assert payload["failed"][0]["path"] == str(corrupt.resolve())
    assert payload["failed"][0]["stage"] == "validation"
    assert payload["failed"][0]["attempts"] == 0
    assert FakeClient.upload_paths == [valid.resolve()]
    assert _saved_urls_bytes(isolated_output_dir) == b"https://cdn.test/b-valid.png\n"


def test_empty_folder_returns_discovery_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    isolated_output_dir: Path,
) -> None:
    class MustNotConstruct:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("HTTP client should not be created")

    folder = tmp_path / "empty"
    folder.mkdir()
    monkeypatch.setattr(cli_module, "BilibiliClient", MustNotConstruct)
    stdout = io.StringIO()

    code = main(
        ["upload", str(folder), "--format", "json"],
        store=_configured_store(),
        environ={},
        stdout=stdout,
    )

    assert stdout.getvalue() == ""
    payload = _saved_payload(isolated_output_dir)
    assert code == ExitCode.FILE_VALIDATION
    assert payload["urls"] == []
    assert payload["failed"][0]["stage"] == "discovery"
    assert payload["summary"]["discovered"] == 0
    assert _saved_urls_bytes(isolated_output_dir) == b""


def test_transient_upload_failure_retries_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    isolated_output_dir: Path,
) -> None:
    path = image_factory("retry.png", "PNG", (4, 4))
    image = inspect_image(path)
    FakeClient.results = [NetworkError("temporary", ambiguous=True), _result(image)]
    FakeClient.upload_paths = []
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    delays: list[float] = []
    stdout, stderr = io.StringIO(), io.StringIO()

    code = main(
        ["upload", str(path), "--format", "json", "--retry-delay", "0.25"],
        store=_configured_store(),
        environ={},
        sleep_func=delays.append,
        stdout=stdout,
        stderr=stderr,
    )

    assert stdout.getvalue() == ""
    payload = _saved_payload(isolated_output_dir)
    assert code == ExitCode.SUCCESS
    assert delays == [0.25]
    assert FakeClient.upload_paths == [path.resolve(), path.resolve()]
    assert payload["results"][0]["attempts"] == 2
    assert "attempt 1/3 failed" in stderr.getvalue()
    assert "duplicate remote object" in stderr.getvalue()


def test_retries_zero_makes_one_attempt(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    isolated_output_dir: Path,
) -> None:
    path = image_factory("no-retry.png", "PNG", (4, 4))
    FakeClient.results = [NetworkError("temporary"), RuntimeError("must remain unused")]
    FakeClient.upload_paths = []
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    delays: list[float] = []
    stdout, stderr = io.StringIO(), io.StringIO()

    code = main(
        ["upload", str(path), "--format", "json", "--retries", "0"],
        store=_configured_store(),
        environ={},
        sleep_func=delays.append,
        stdout=stdout,
        stderr=stderr,
    )

    assert stdout.getvalue() == ""
    payload = _saved_payload(isolated_output_dir)
    assert code == ExitCode.NETWORK
    assert len(FakeClient.results) == 1
    assert delays == []
    assert payload["failed"][0]["attempts"] == 1
    assert "retrying" not in stderr.getvalue()


def test_exhausted_retries_fail_one_image_and_continue(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    isolated_output_dir: Path,
) -> None:
    first = image_factory("fails.png", "PNG", (4, 4))
    second = image_factory("continues.png", "PNG", (4, 4))
    second_info = inspect_image(second)
    FakeClient.results = [
        NetworkError("temporary one"),
        NetworkError("temporary two"),
        NetworkError("temporary three"),
        _result(second_info),
    ]
    FakeClient.upload_paths = []
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    delays: list[float] = []
    stdout = io.StringIO()

    code = main(
        ["upload", str(first), str(second), "--format", "json"],
        store=_configured_store(),
        environ={},
        sleep_func=delays.append,
        stdout=stdout,
    )

    assert stdout.getvalue() == ""
    payload = _saved_payload(isolated_output_dir)
    assert code == ExitCode.PARTIAL_SUCCESS
    assert delays == [1.0, 2.0]
    assert payload["urls"] == ["https://cdn.test/continues.png"]
    assert payload["failed"][0]["attempts"] == 3
    assert FakeClient.upload_paths[-1] == second.resolve()


def test_permanent_api_error_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    isolated_output_dir: Path,
) -> None:
    first = image_factory("permanent.png", "PNG", (4, 4))
    second = image_factory("after-permanent.png", "PNG", (4, 4))
    second_info = inspect_image(second)
    FakeClient.results = [ApiError("permanent"), _result(second_info)]
    FakeClient.upload_paths = []
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    delays: list[float] = []
    stdout = io.StringIO()

    code = main(
        ["upload", str(first), str(second), "--format", "json"],
        store=_configured_store(),
        environ={},
        sleep_func=delays.append,
        stdout=stdout,
    )

    assert stdout.getvalue() == ""
    payload = _saved_payload(isolated_output_dir)
    assert code == ExitCode.PARTIAL_SUCCESS
    assert delays == []
    assert payload["failed"][0]["attempts"] == 1
    assert payload["urls"] == ["https://cdn.test/after-permanent.png"]


def test_authentication_failure_stops_remaining_images(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    isolated_output_dir: Path,
) -> None:
    first = image_factory("auth-fails.png", "PNG", (4, 4))
    second = image_factory("not-attempted.png", "PNG", (4, 4))
    FakeClient.results = [AuthenticationError("expired"), RuntimeError("must remain unused")]
    FakeClient.upload_paths = []
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    stdout = io.StringIO()

    code = main(
        ["upload", str(first), str(second), "--format", "json"],
        store=_configured_store(),
        environ={},
        stdout=stdout,
    )

    assert stdout.getvalue() == ""
    payload = _saved_payload(isolated_output_dir)
    assert code == ExitCode.AUTHENTICATION
    assert len(FakeClient.results) == 1
    assert FakeClient.upload_paths == [first.resolve()]
    assert [item["status"] for item in payload["failed"]] == ["failed", "not_attempted"]


def test_folder_expansion_controls_markdown_alt_cardinality(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "alts"
    folder.mkdir()
    image_factory("alts/one.png", "PNG", (4, 4))
    image_factory("alts/two.png", "PNG", (4, 4))
    monkeypatch.setattr(
        cli_module,
        "BilibiliClient",
        lambda *args, **kwargs: pytest.fail("client should not be constructed"),
    )
    stderr = io.StringIO()

    code = main(
        ["upload", str(folder), "--format", "markdown", "--alt", "same alt"],
        store=_configured_store(),
        environ={},
        stderr=stderr,
    )

    assert code == ExitCode.USAGE
    assert "exactly one image" in stderr.getvalue()


def test_custom_output_directory_writes_exact_pair(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    tmp_path: Path,
    isolated_output_dir: Path,
) -> None:
    first = image_factory("output-one.png", "PNG", (4, 4))
    second = image_factory("output-two.webp", "WEBP", (4, 4))
    FakeClient.results = [_result(inspect_image(first)), _result(inspect_image(second))]
    FakeClient.upload_paths = []
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    custom_output = tmp_path / "custom output with spaces"
    stdout, stderr = io.StringIO(), io.StringIO()

    code = main(
        [
            "upload",
            str(first),
            str(second),
            "--format",
            "json",
            "--output-dir",
            str(custom_output),
        ],
        store=_configured_store(),
        environ={},
        stdout=stdout,
        stderr=stderr,
    )

    json_files = list(custom_output.glob("bili-img-*.json"))
    url_files = list(custom_output.glob("bili-img-*-urls.txt"))
    assert code == ExitCode.SUCCESS
    assert stdout.getvalue() == ""
    assert len(json_files) == len(url_files) == 1
    assert json_files[0].name.removesuffix(".json") == url_files[0].name.removesuffix("-urls.txt")
    assert url_files[0].read_bytes() == (
        b"https://cdn.test/output-one.png\nhttps://cdn.test/output-two.webp\n"
    )
    assert json.loads(json_files[0].read_text(encoding="utf-8"))["urls"] == [
        "https://cdn.test/output-one.png",
        "https://cdn.test/output-two.webp",
    ]
    assert not list(custom_output.glob("*.tmp"))
    assert not isolated_output_dir.exists()
    assert str(json_files[0]) in stderr.getvalue()
    assert str(url_files[0]) in stderr.getvalue()


def test_two_upload_runs_create_unique_output_pairs(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    tmp_path: Path,
) -> None:
    path = image_factory("twice.png", "PNG", (4, 4))
    image = inspect_image(path)
    FakeClient.results = [_result(image), _result(image)]
    monkeypatch.setattr(cli_module, "BilibiliClient", FakeClient)
    output_dir = tmp_path / "two-runs"

    for _ in range(2):
        assert (
            main(
                ["upload", str(path), "--format", "json", "--output-dir", str(output_dir)],
                store=_configured_store(),
                environ={},
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            == ExitCode.SUCCESS
        )

    json_files = list(output_dir.glob("bili-img-*.json"))
    url_files = list(output_dir.glob("bili-img-*-urls.txt"))
    assert len(json_files) == len(url_files) == 2
    assert len({path.name for path in json_files}) == 2
    assert all(path.read_bytes() == b"https://cdn.test/twice.png\n" for path in url_files)


def test_unwritable_output_target_prevents_upload(
    monkeypatch: pytest.MonkeyPatch,
    image_factory: ImageFactory,
    tmp_path: Path,
) -> None:
    class MustNotConstruct:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("upload client should not be constructed")

    image = image_factory("preflight.png", "PNG", (4, 4))
    output_file = tmp_path / "not-a-directory"
    output_file.write_text("block directory creation", encoding="utf-8")
    monkeypatch.setattr(cli_module, "BilibiliClient", MustNotConstruct)
    stderr = io.StringIO()

    code = main(
        ["upload", str(image), "--output-dir", str(output_file)],
        store=_configured_store(),
        environ={},
        stderr=stderr,
    )

    assert code == ExitCode.OUTPUT
    assert "Could not create output directory" in stderr.getvalue()


def test_second_commit_failure_rolls_back_output_pair(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "rollback"
    reservation = cli_module._reserve_output_files(output_dir)
    real_replace = os.replace
    calls = 0

    def fail_second_replace(source: str | Path, destination: str | Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated second commit failure")
        real_replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_second_replace)

    with pytest.raises(OutputError, match="Could not write"):
        cli_module._finalize_output_files([], reservation)

    assert list(output_dir.iterdir()) == []


def test_default_output_directory_uses_local_app_data(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-data"))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)

    assert _REAL_DEFAULT_OUTPUT_DIR() == (
        tmp_path / "local-data" / "BilibiliImageUploader" / "outputs"
    )
