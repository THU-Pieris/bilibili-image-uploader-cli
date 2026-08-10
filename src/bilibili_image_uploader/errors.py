"""Error types and stable process exit codes."""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    SUCCESS = 0
    USAGE = 2
    CREDENTIALS = 3
    AUTHENTICATION = 4
    FILE_VALIDATION = 5
    NETWORK = 6
    API = 7
    PARTIAL_SUCCESS = 8
    PUBLIC_VERIFICATION = 9
    OUTPUT = 10


class BiliImgError(Exception):
    """Base class for expected, user-facing errors."""

    exit_code = ExitCode.API
    retryable = False


class CredentialError(BiliImgError):
    exit_code = ExitCode.CREDENTIALS


class AuthenticationError(BiliImgError):
    exit_code = ExitCode.AUTHENTICATION

    def __init__(
        self,
        message: str,
        *,
        api_code: int | None = None,
        trace_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.api_code = api_code
        self.trace_id = trace_id


class FileValidationError(BiliImgError):
    exit_code = ExitCode.FILE_VALIDATION


class NetworkError(BiliImgError):
    exit_code = ExitCode.NETWORK

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        ambiguous: bool = False,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.ambiguous = ambiguous
        self.status_code = status_code


class ApiError(BiliImgError):
    exit_code = ExitCode.API

    def __init__(
        self,
        message: str,
        *,
        api_code: int | None = None,
        trace_id: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.api_code = api_code
        self.trace_id = trace_id
        self.retryable = retryable


class PublicVerificationError(BiliImgError):
    exit_code = ExitCode.PUBLIC_VERIFICATION


class OutputError(BiliImgError):
    exit_code = ExitCode.OUTPUT
