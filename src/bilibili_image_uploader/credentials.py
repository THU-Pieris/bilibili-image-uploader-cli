"""Credential loading and secure OS-backed persistence."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, cast

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

from .errors import CredentialError

SERVICE_NAME = "bilibili-image-uploader"
ACCOUNT_NAME = "default"
ENV_SESSDATA = "BILIBILI_SESSDATA"
ENV_BILI_JCT = "BILIBILI_BILI_JCT"


@dataclass(frozen=True, slots=True)
class Credentials:
    sessdata: str
    bili_jct: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "sessdata", _validate_secret("SESSDATA", self.sessdata))
        object.__setattr__(self, "bili_jct", _validate_secret("bili_jct", self.bili_jct))


@dataclass(frozen=True, slots=True)
class CredentialRecord:
    credentials: Credentials
    source: str


class PasswordBackend(Protocol):
    def get_password(self, service: str, account: str) -> str | None: ...

    def set_password(self, service: str, account: str, password: str) -> None: ...

    def delete_password(self, service: str, account: str) -> None: ...


class SystemPasswordBackend:
    """Adapter around a secure native keyring backend."""

    def __init__(self) -> None:
        self._backend = keyring.get_keyring()
        backend_type = type(self._backend)
        module_name = backend_type.__module__.lower()
        class_name = backend_type.__name__.lower()
        try:
            priority = float(self._backend.priority)
        except (AttributeError, TypeError, ValueError) as exc:
            raise CredentialError("The system credential backend could not be evaluated.") from exc
        insecure_backend = (
            class_name in {"failkeyring", "nullkeyring"}
            or "plaintext" in class_name
            or module_name in {"keyring.backends.fail", "keyring.backends.null"}
            or module_name.startswith("keyrings.alt")
        )
        if priority <= 0 or insecure_backend:
            raise CredentialError(
                "No secure system credential backend is available. On Windows, install with "
                "the default 'keyring' dependency so Credential Manager can be used."
            )

    def get_password(self, service: str, account: str) -> str | None:
        try:
            return self._backend.get_password(service, account)
        except KeyringError as exc:
            raise CredentialError("Could not read Windows Credential Manager.") from exc

    def set_password(self, service: str, account: str, password: str) -> None:
        try:
            self._backend.set_password(service, account, password)
        except KeyringError as exc:
            raise CredentialError("Could not write Windows Credential Manager.") from exc

    def delete_password(self, service: str, account: str) -> None:
        try:
            self._backend.delete_password(service, account)
        except PasswordDeleteError:
            return
        except KeyringError as exc:
            raise CredentialError("Could not update Windows Credential Manager.") from exc


class CredentialStore:
    def __init__(self, backend: PasswordBackend | None = None) -> None:
        self._backend = backend if backend is not None else SystemPasswordBackend()

    def save(self, credentials: Credentials) -> None:
        payload = json.dumps(
            {
                "version": 1,
                "SESSDATA": credentials.sessdata,
                "bili_jct": credentials.bili_jct,
            },
            separators=(",", ":"),
        )
        self._backend.set_password(SERVICE_NAME, ACCOUNT_NAME, payload)

    def load(self) -> Credentials | None:
        raw = self._backend.get_password(SERVICE_NAME, ACCOUNT_NAME)
        if raw is None:
            return None
        try:
            decoded: object = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CredentialError(
                "Stored credentials are unreadable. Run 'bili-img auth clear --yes', "
                "then set them again."
            ) from exc
        if not isinstance(decoded, dict):
            raise CredentialError("Stored credentials have an invalid format.")
        payload = cast(dict[str, object], decoded)
        sessdata = payload.get("SESSDATA")
        bili_jct = payload.get("bili_jct")
        if not isinstance(sessdata, str) or not isinstance(bili_jct, str):
            raise CredentialError("Stored credentials have an invalid format.")
        return Credentials(sessdata=sessdata, bili_jct=bili_jct)

    def clear(self) -> None:
        self._backend.delete_password(SERVICE_NAME, ACCOUNT_NAME)


def resolve_credentials(
    store: CredentialStore,
    environ: Mapping[str, str] | None = None,
) -> CredentialRecord:
    env = os.environ if environ is None else environ
    sessdata = env.get(ENV_SESSDATA)
    bili_jct = env.get(ENV_BILI_JCT)
    if bool(sessdata) != bool(bili_jct):
        raise CredentialError(
            f"Set both {ENV_SESSDATA} and {ENV_BILI_JCT}, or unset both to use Credential Manager."
        )
    if sessdata and bili_jct:
        return CredentialRecord(Credentials(sessdata, bili_jct), "environment")

    stored = store.load()
    if stored is None:
        raise CredentialError(
            "Bilibili credentials are not configured. Run 'bili-img auth set' first."
        )
    return CredentialRecord(stored, "credential-manager")


def credential_source(
    store: CredentialStore,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    try:
        return resolve_credentials(store, environ).source
    except CredentialError as exc:
        if "not configured" in str(exc):
            return None
        raise


def _validate_secret(name: str, value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise CredentialError(f"{name} cannot be empty.")
    if any(character in cleaned for character in ("\r", "\n", ";")):
        raise CredentialError(f"{name} must be the cookie value only, not a full Cookie header.")
    if name == "SESSDATA" and cleaned.lower().startswith("sessdata="):
        raise CredentialError("SESSDATA must be the cookie value only.")
    if name == "bili_jct" and ("=" in cleaned or cleaned.lower().startswith("bili_jct")):
        raise CredentialError("bili_jct must be the cookie value only.")
    return cleaned
