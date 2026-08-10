"""Command-line interface."""

from __future__ import annotations

import argparse
import getpass
import json
import math
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from time import sleep
from typing import TextIO
from uuid import uuid4

from . import __version__
from .client import (
    DEFAULT_PUBLIC_REFERER,
    MAX_TIMEOUT_SECONDS,
    BilibiliClient,
    normalize_public_referer,
)
from .credentials import (
    Credentials,
    CredentialStore,
    credential_source,
    resolve_credentials,
)
from .errors import (
    AuthenticationError,
    BiliImgError,
    ExitCode,
    FileValidationError,
    OutputError,
)
from .models import ImageInfo, UploadResult
from .validation import DEFAULT_MAX_PIXELS, SUPPORTED_EXTENSIONS, inspect_image

DEFAULT_RETRIES = 2
MAX_RETRIES = 10
DEFAULT_RETRY_DELAY_SECONDS = 1.0
MAX_RETRY_DELAY_SECONDS = 30.0


@dataclass(frozen=True, slots=True)
class OutputReservation:
    json_path: Path
    urls_path: Path
    json_temp: Path
    urls_temp: Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bili-img",
        description="Upload validated local images to Bilibili without modifying them.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    auth = commands.add_parser("auth", help="Manage Bilibili credentials")
    auth_commands = auth.add_subparsers(dest="auth_command", required=True)
    auth_commands.add_parser("set", help="Prompt for and securely save cookie values")
    auth_commands.add_parser("status", help="Show whether credentials are configured")
    clear = auth_commands.add_parser("clear", help="Remove saved credentials")
    clear.add_argument("--yes", action="store_true", help="Do not ask for confirmation")
    auth_commands.add_parser("check", help="Validate credentials with a read-only request")

    upload = commands.add_parser(
        "upload",
        help="Upload images and save JSON/raw-URL result files",
        description="Upload image files or folders and save a JSON/raw-URL result pair.",
    )
    upload.add_argument("images", nargs="+", type=Path, metavar="IMAGE_OR_FOLDER")
    upload.add_argument(
        "--format",
        choices=("url", "markdown", "json"),
        default="url",
        help=(
            "Stdout format; json suppresses stdout. Every run saves JSON and "
            "raw-URL files (default: url)"
        ),
    )
    upload.add_argument(
        "--output-dir",
        type=Path,
        metavar="DIR",
        help=("Directory for per-run JSON and raw-URL files (default: local app data)"),
    )
    upload.add_argument(
        "--alt",
        help="Markdown alt text; valid only with one image and --format markdown",
    )
    upload.add_argument(
        "--max-size-mb",
        type=_positive_mebibytes,
        default=20.0,
        metavar="MIB",
        help="Local file-size safety limit in MiB (default: 20)",
    )
    upload.add_argument(
        "--max-pixels",
        type=_positive_int,
        default=DEFAULT_MAX_PIXELS,
        metavar="COUNT",
        help=f"Decoded pixel safety limit (default: {DEFAULT_MAX_PIXELS})",
    )
    upload.add_argument(
        "--timeout",
        type=_timeout_seconds,
        default=60.0,
        metavar="SECONDS",
        help="Network read/write timeout (default: 60)",
    )
    upload.add_argument(
        "--retries",
        type=_retry_count,
        default=DEFAULT_RETRIES,
        metavar="COUNT",
        help=f"Additional upload attempts after a failure (default: {DEFAULT_RETRIES})",
    )
    upload.add_argument(
        "--retry-delay",
        type=_retry_delay,
        default=DEFAULT_RETRY_DELAY_SECONDS,
        metavar="SECONDS",
        help=(
            "Initial retry delay with exponential backoff "
            f"(default: {DEFAULT_RETRY_DELAY_SECONDS:g})"
        ),
    )
    upload.add_argument(
        "--skip-public-check",
        action="store_true",
        help="Do not verify that the returned URL is externally readable",
    )
    upload.add_argument(
        "--public-referer",
        type=_public_referer,
        default=DEFAULT_PUBLIC_REFERER,
        metavar="URL",
        help="External Referer used for the hotlink check (default: https://example.com/)",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    store: CredentialStore | None = None,
    environ: Mapping[str, str] | None = None,
    input_func: Callable[[str], str] = input,
    getpass_func: Callable[[str], str] = getpass.getpass,
    sleep_func: Callable[[float], None] = sleep,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    args = build_parser().parse_args(argv)
    try:
        credential_store = store if store is not None else CredentialStore()
        if args.command == "auth":
            return _handle_auth(
                args,
                store=credential_store,
                environ=environ,
                input_func=input_func,
                getpass_func=getpass_func,
                stdout=stdout,
            )
        if args.command == "upload":
            return _handle_upload(
                args,
                store=credential_store,
                environ=environ,
                sleep_func=sleep_func,
                stdout=stdout,
                stderr=stderr,
            )
        raise AssertionError(f"Unhandled command: {args.command}")
    except BiliImgError as exc:
        print(f"error: {exc}", file=stderr)
        return int(exc.exit_code)


def _handle_auth(
    args: argparse.Namespace,
    *,
    store: CredentialStore,
    environ: Mapping[str, str] | None,
    input_func: Callable[[str], str],
    getpass_func: Callable[[str], str],
    stdout: TextIO,
) -> int:
    if args.auth_command == "set":
        print(
            "Enter cookie values only. Input is hidden and will be stored in the OS "
            "credential store.",
            file=stdout,
        )
        credentials = Credentials(
            sessdata=getpass_func("SESSDATA: "),
            bili_jct=getpass_func("bili_jct: "),
        )
        store.save(credentials)
        print("Bilibili credentials saved securely.", file=stdout)
        return int(ExitCode.SUCCESS)

    if args.auth_command == "status":
        source = credential_source(store, environ)
        if source is None:
            print("Bilibili credentials are not configured.", file=stdout)
            return int(ExitCode.CREDENTIALS)
        print(f"Bilibili credentials are configured via {source}.", file=stdout)
        return int(ExitCode.SUCCESS)

    if args.auth_command == "clear":
        if not args.yes:
            answer = input_func("Remove saved Bilibili credentials? [y/N] ").strip().lower()
            if answer not in {"y", "yes"}:
                print("No credentials were removed.", file=stdout)
                return int(ExitCode.SUCCESS)
        store.clear()
        print("Saved Bilibili credentials removed.", file=stdout)
        return int(ExitCode.SUCCESS)

    if args.auth_command == "check":
        record = resolve_credentials(store, environ)
        with BilibiliClient(record.credentials) as client:
            client.check_credentials()
        print(f"Bilibili credentials from {record.source} are valid.", file=stdout)
        return int(ExitCode.SUCCESS)

    raise AssertionError(f"Unhandled auth command: {args.auth_command}")


def _handle_upload(
    args: argparse.Namespace,
    *,
    store: CredentialStore,
    environ: Mapping[str, str] | None,
    sleep_func: Callable[[float], None],
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    paths, results, validation_error = _expand_upload_inputs(args.images)
    if args.alt is not None and (args.format != "markdown" or len(paths) != 1):
        print("error: --alt requires --format markdown and exactly one image.", file=stderr)
        return int(ExitCode.USAGE)
    output_reservation = _reserve_output_files(args.output_dir)

    max_file_bytes = int(args.max_size_mb * 1024 * 1024)
    validated: list[ImageInfo] = []
    for path in paths:
        try:
            image = inspect_image(
                path,
                max_file_bytes=max_file_bytes,
                max_pixels=args.max_pixels,
            )
            validated.append(image)
        except BiliImgError as exc:
            if validation_error is None:
                validation_error = exc
            results.append(_failure_dict(path, exc, attempts=0, stage="validation"))

    if not validated:
        _emit_upload_output(
            args,
            reservation=output_reservation,
            successful=[],
            results=results,
            stdout=stdout,
            stderr=stderr,
        )
        if args.format != "json":
            print("No files were uploaded because no valid images were found.", file=stderr)
        return int(
            validation_error.exit_code if validation_error is not None else ExitCode.FILE_VALIDATION
        )

    try:
        record = resolve_credentials(store, environ)
    except BiliImgError as exc:
        for image in validated:
            results.append(_failure_dict(image.path, exc, attempts=0, stage="credentials"))
        _emit_upload_output(
            args,
            reservation=output_reservation,
            successful=[],
            results=results,
            stdout=stdout,
            stderr=stderr,
        )
        return int(exc.exit_code)

    successful: list[UploadResult] = []
    batch_error: BiliImgError | None = None
    max_attempts = args.retries + 1

    with BilibiliClient(record.credentials, timeout_seconds=args.timeout) as client:
        for index, image in enumerate(validated):
            authentication_failure: AuthenticationError | None = None
            for attempt in range(1, max_attempts + 1):
                try:
                    upload_result = client.upload(
                        image,
                        verify_public=not args.skip_public_check,
                        public_referer=args.public_referer,
                    )
                except BiliImgError as exc:
                    if isinstance(exc, AuthenticationError):
                        authentication_failure = exc
                        batch_error = exc
                        results.append(_failure_dict(image.path, exc, attempts=attempt))
                        break
                    if _is_retryable(exc) and attempt < max_attempts:
                        delay = min(
                            args.retry_delay * (2 ** (attempt - 1)),
                            MAX_RETRY_DELAY_SECONDS,
                        )
                        _report_retry(
                            image.path,
                            error=exc,
                            attempt=attempt,
                            max_attempts=max_attempts,
                            delay=delay,
                            stderr=stderr,
                        )
                        if delay > 0:
                            sleep_func(delay)
                        continue
                    if batch_error is None:
                        batch_error = exc
                    results.append(_failure_dict(image.path, exc, attempts=attempt))
                    break
                else:
                    upload_result = replace(upload_result, attempts=attempt)
                    successful.append(upload_result)
                    results.append(upload_result.as_dict())
                    break

            if authentication_failure is not None:
                for remaining in validated[index + 1 :]:
                    not_attempted = _failure_dict(
                        remaining.path,
                        authentication_failure,
                        attempts=0,
                        stage="batch",
                    )
                    not_attempted["status"] = "not_attempted"
                    not_attempted["error"] = (
                        "Not attempted because Bilibili rejected authentication for an "
                        "earlier image."
                    )
                    results.append(not_attempted)
                break

    _emit_upload_output(
        args,
        reservation=output_reservation,
        successful=successful,
        results=results,
        stdout=stdout,
        stderr=stderr,
    )

    has_failures = any(result.get("status") in {"failed", "not_attempted"} for result in results)
    if has_failures:
        if successful:
            return int(ExitCode.PARTIAL_SUCCESS)
        if batch_error is not None:
            return int(batch_error.exit_code)
        if validation_error is not None:
            return int(validation_error.exit_code)
        return int(ExitCode.API)
    if any(upload_result.publicly_verified is False for upload_result in successful):
        return int(ExitCode.PUBLIC_VERIFICATION)
    return int(ExitCode.SUCCESS)


def _expand_upload_inputs(
    inputs: Sequence[Path],
) -> tuple[list[Path], list[dict[str, object]], BiliImgError | None]:
    paths: list[Path] = []
    failures: list[dict[str, object]] = []
    first_error: BiliImgError | None = None
    seen_paths: set[str] = set()
    seen_folders: set[str] = set()

    def add_path(path: Path) -> None:
        key = os.path.normcase(str(path))
        if key not in seen_paths:
            seen_paths.add(key)
            paths.append(path)

    for supplied in inputs:
        candidate = supplied.expanduser()
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            add_path(candidate)
            continue

        if not resolved.is_dir():
            add_path(resolved)
            continue

        folder_key = os.path.normcase(str(resolved))
        if folder_key in seen_folders:
            continue
        seen_folders.add(folder_key)
        try:
            entries = sorted(
                resolved.iterdir(), key=lambda entry: (entry.name.casefold(), entry.name)
            )
            supported = [
                entry
                for entry in entries
                if not entry.is_symlink()
                and entry.is_file()
                and entry.suffix.lower() in SUPPORTED_EXTENSIONS
            ]
        except OSError:
            error = FileValidationError(f"Could not enumerate image folder: {resolved}")
            if first_error is None:
                first_error = error
            failures.append(_failure_dict(resolved, error, attempts=0, stage="discovery"))
            continue

        if not supported:
            allowed = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            error = FileValidationError(
                f"Folder contains no supported images ({allowed}): {resolved}"
            )
            if first_error is None:
                first_error = error
            failures.append(_failure_dict(resolved, error, attempts=0, stage="discovery"))
            continue
        for entry in supported:
            add_path(entry)

    return paths, failures, first_error


def _emit_upload_output(
    args: argparse.Namespace,
    *,
    reservation: OutputReservation,
    successful: list[UploadResult],
    results: list[dict[str, object]],
    stdout: TextIO,
    stderr: TextIO,
) -> None:
    _finalize_output_files(results, reservation)
    print(f"saved results JSON: {reservation.json_path}", file=stderr)
    print(f"saved raw URL list: {reservation.urls_path}", file=stderr)

    if args.format == "json":
        return

    for upload_result in successful:
        if args.format == "markdown":
            alt = args.alt if args.alt is not None else upload_result.image.path.stem
            print(f"![{_escape_markdown_alt(alt)}]({upload_result.url})", file=stdout)
        else:
            print(upload_result.url, file=stdout)
        if upload_result.publicly_verified is False:
            print(
                f"warning: {upload_result.image.path}: {upload_result.verification_error}",
                file=stderr,
            )

    for result in results:
        if result.get("status") in {"failed", "not_attempted"}:
            print(f"error: {result['path']}: {result['error']}", file=stderr)


def _report_retry(
    path: Path,
    *,
    error: BiliImgError,
    attempt: int,
    max_attempts: int,
    delay: float,
    stderr: TextIO,
) -> None:
    timing = f"in {delay:g}s" if delay > 0 else "immediately"
    duplicate_warning = (
        " The request outcome is ambiguous, so retrying may create a duplicate remote object."
        if getattr(error, "ambiguous", False)
        else ""
    )
    print(
        f"warning: {path}: attempt {attempt}/{max_attempts} failed: {error}; "
        f"retrying {timing}.{duplicate_warning}",
        file=stderr,
    )


def _is_retryable(error: BiliImgError) -> bool:
    return error.retryable


def _failure_dict(
    path: str | Path,
    error: BiliImgError,
    *,
    attempts: int,
    stage: str = "upload",
) -> dict[str, object]:
    result: dict[str, object] = {
        "path": str(path),
        "stage": stage,
        "status": "failed",
        "attempts": attempts,
        "error": str(error),
        "exit_code": int(error.exit_code),
    }
    api_code = getattr(error, "api_code", None)
    trace_id = getattr(error, "trace_id", None)
    if isinstance(api_code, int):
        result["api_code"] = api_code
    if isinstance(trace_id, str) and trace_id:
        result["trace_id"] = trace_id
    status_code = getattr(error, "status_code", None)
    if isinstance(status_code, int):
        result["http_status"] = status_code
    return result


def _build_output_payload(results: list[dict[str, object]]) -> dict[str, object]:
    urls = [
        result["url"]
        for result in results
        if result.get("status") in {"uploaded", "uploaded_unverified"}
        and isinstance(result.get("url"), str)
    ]
    failed = [result for result in results if result.get("status") in {"failed", "not_attempted"}]
    discovered = sum(result.get("stage") != "discovery" for result in results)
    return {
        "urls": urls,
        "failed": failed,
        "results": results,
        "summary": {
            "discovered": discovered,
            "uploaded": len(urls),
            "failed": len(failed),
        },
    }


def _reserve_output_files(requested_directory: Path | None) -> OutputReservation:
    output_directory = (
        requested_directory.expanduser()
        if requested_directory is not None
        else _default_output_dir()
    )
    try:
        output_directory = output_directory.resolve(strict=False)
        output_directory.mkdir(parents=True, exist_ok=True)
    except (OSError, RuntimeError) as exc:
        raise OutputError(f"Could not create output directory: {output_directory}") from exc

    for _ in range(10):
        run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S.%fZ}-{uuid4().hex[:8]}"
        json_path = output_directory / f"bili-img-{run_id}.json"
        urls_path = output_directory / f"bili-img-{run_id}-urls.txt"
        json_temp = output_directory / f".{json_path.name}.tmp"
        urls_temp = output_directory / f".{urls_path.name}.tmp"
        if json_path.exists() or urls_path.exists():
            continue

        json_reserved = False
        try:
            with json_temp.open("x"):
                json_reserved = True
            with urls_temp.open("x"):
                pass
        except FileExistsError:
            if json_reserved:
                json_temp.unlink(missing_ok=True)
            continue
        except OSError as exc:
            if json_reserved:
                with suppress(OSError):
                    json_temp.unlink(missing_ok=True)
            raise OutputError(
                f"Could not reserve upload output files in: {output_directory}"
            ) from exc

        return OutputReservation(
            json_path=json_path,
            urls_path=urls_path,
            json_temp=json_temp,
            urls_temp=urls_temp,
        )

    raise OutputError(f"Could not allocate unique output filenames in: {output_directory}")


def _finalize_output_files(
    results: list[dict[str, object]],
    reservation: OutputReservation,
) -> None:
    payload = _build_output_payload(results)
    urls = payload["urls"]
    if not isinstance(urls, list) or not all(isinstance(url, str) for url in urls):
        raise AssertionError("Output payload contains a non-string URL.")
    urls_text = "\n".join(urls)
    if urls_text:
        urls_text += "\n"

    json_committed = False
    urls_committed = False
    try:
        with reservation.json_temp.open("w", encoding="utf-8", newline="\n") as json_file:
            json.dump(payload, json_file, ensure_ascii=False, indent=2)
            json_file.write("\n")
            json_file.flush()
            os.fsync(json_file.fileno())
        with reservation.urls_temp.open("w", encoding="utf-8", newline="\n") as urls_file:
            urls_file.write(urls_text)
            urls_file.flush()
            os.fsync(urls_file.fileno())
        if reservation.json_path.exists() or reservation.urls_path.exists():
            raise FileExistsError("An output filename was claimed by another process.")
        os.replace(reservation.json_temp, reservation.json_path)
        json_committed = True
        os.replace(reservation.urls_temp, reservation.urls_path)
        urls_committed = True
    except OSError as exc:
        owned_artifacts = (
            (reservation.json_temp, True),
            (reservation.urls_temp, True),
            (reservation.json_path, json_committed),
            (reservation.urls_path, urls_committed),
        )
        for artifact, owned in owned_artifacts:
            if not owned:
                continue
            with suppress(OSError):
                artifact.unlink(missing_ok=True)
        raise OutputError(
            f"Could not write upload output files in: {reservation.json_path.parent}"
        ) from exc


def _default_output_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "BilibiliImageUploader" / "outputs"
    xdg_state_home = os.environ.get("XDG_STATE_HOME")
    if xdg_state_home:
        return Path(xdg_state_home) / "bilibili-image-uploader" / "outputs"
    return Path.home() / ".bilibili-image-uploader" / "outputs"


def _escape_markdown_alt(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than zero")
    return parsed


def _positive_mebibytes(value: str) -> float:
    parsed = _positive_float(value)
    byte_count = parsed * 1024 * 1024
    if not math.isfinite(byte_count) or byte_count < 1 or byte_count > sys.maxsize:
        raise argparse.ArgumentTypeError(f"must represent between 1 byte and {sys.maxsize} bytes")
    return parsed


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _timeout_seconds(value: str) -> float:
    parsed = _positive_float(value)
    if parsed > MAX_TIMEOUT_SECONDS:
        raise argparse.ArgumentTypeError(f"must be at most {MAX_TIMEOUT_SECONDS:g} seconds")
    return parsed


def _retry_count(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed < 0 or parsed > MAX_RETRIES:
        raise argparse.ArgumentTypeError(f"must be between 0 and {MAX_RETRIES}")
    return parsed


def _retry_delay(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(parsed) or parsed < 0 or parsed > MAX_RETRY_DELAY_SECONDS:
        raise argparse.ArgumentTypeError(
            f"must be a finite number between 0 and {MAX_RETRY_DELAY_SECONDS:g}"
        )
    return parsed


def _public_referer(value: str) -> str:
    try:
        return normalize_public_referer(value)
    except BiliImgError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


if __name__ == "__main__":
    raise SystemExit(main())
