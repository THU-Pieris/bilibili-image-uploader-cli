from __future__ import annotations

import json

import keyring
import pytest
from conftest import MemoryBackend
from keyring.errors import KeyringError, PasswordDeleteError

from bilibili_image_uploader.credentials import (
    ACCOUNT_NAME,
    ENV_BILI_JCT,
    ENV_SESSDATA,
    SERVICE_NAME,
    Credentials,
    CredentialStore,
    SystemPasswordBackend,
    credential_source,
    resolve_credentials,
)
from bilibili_image_uploader.errors import CredentialError


def test_store_round_trip_and_clear(
    credential_store: CredentialStore, memory_backend: MemoryBackend
) -> None:
    expected = Credentials("session-value", "csrf-value")

    credential_store.save(expected)

    assert credential_store.load() == expected
    raw = memory_backend.values[(SERVICE_NAME, ACCOUNT_NAME)]
    assert json.loads(raw)["version"] == 1

    credential_store.clear()
    assert credential_store.load() is None


def test_environment_overrides_store(credential_store: CredentialStore) -> None:
    credential_store.save(Credentials("stored-session", "stored-csrf"))
    record = resolve_credentials(
        credential_store,
        {ENV_SESSDATA: "env-session", ENV_BILI_JCT: "env-csrf"},
    )

    assert record.source == "environment"
    assert record.credentials == Credentials("env-session", "env-csrf")


def test_resolves_stored_credentials(credential_store: CredentialStore) -> None:
    credential_store.save(Credentials("stored-session", "stored-csrf"))

    record = resolve_credentials(credential_store, {})

    assert record.source == "credential-manager"


@pytest.mark.parametrize(
    "environment",
    [{ENV_SESSDATA: "only-one"}, {ENV_BILI_JCT: "only-one"}],
)
def test_rejects_partial_environment(
    credential_store: CredentialStore, environment: dict[str, str]
) -> None:
    with pytest.raises(CredentialError, match="Set both"):
        resolve_credentials(credential_store, environment)


def test_reports_missing_credentials(credential_store: CredentialStore) -> None:
    with pytest.raises(CredentialError, match="not configured"):
        resolve_credentials(credential_store, {})
    assert credential_source(credential_store, {}) is None


@pytest.mark.parametrize(
    ("sessdata", "bili_jct", "message"),
    [
        ("", "csrf", "SESSDATA cannot be empty"),
        ("session", "", "bili_jct cannot be empty"),
        ("SESSDATA=x; bili_jct=y", "csrf", "cookie value only"),
        ("SESSDATA=only-a-value", "csrf", "cookie value only"),
        ("session", "bili_jct=value", "cookie value only"),
    ],
)
def test_rejects_bad_secret_input(sessdata: str, bili_jct: str, message: str) -> None:
    with pytest.raises(CredentialError, match=message):
        Credentials(sessdata, bili_jct)


def test_rejects_corrupt_stored_json(memory_backend: MemoryBackend) -> None:
    memory_backend.values[(SERVICE_NAME, ACCOUNT_NAME)] = "not-json"

    with pytest.raises(CredentialError, match="unreadable"):
        CredentialStore(memory_backend).load()


@pytest.mark.parametrize("raw", ["[]", "{}", '{"SESSDATA": "only"}'])
def test_rejects_invalid_stored_shape(memory_backend: MemoryBackend, raw: str) -> None:
    memory_backend.values[(SERVICE_NAME, ACCOUNT_NAME)] = raw

    with pytest.raises(CredentialError, match="invalid format"):
        CredentialStore(memory_backend).load()


def test_rejects_insecure_keyring_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    class InsecureBackend:
        priority = 0

    monkeypatch.setattr(keyring, "get_keyring", InsecureBackend)

    with pytest.raises(CredentialError, match="No secure"):
        SystemPasswordBackend()


def test_rejects_keyring_with_invalid_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    class InvalidPriorityBackend:
        priority = object()

    monkeypatch.setattr(keyring, "get_keyring", InvalidPriorityBackend)

    with pytest.raises(CredentialError, match="could not be evaluated"):
        SystemPasswordBackend()


def test_translates_system_keyring_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenBackend:
        priority = 1

        def get_password(self, service: str, account: str) -> str | None:
            raise KeyringError("secret backend detail")

        def set_password(self, service: str, account: str, password: str) -> None:
            raise KeyringError("secret backend detail")

        def delete_password(self, service: str, account: str) -> None:
            raise KeyringError("secret backend detail")

    monkeypatch.setattr(keyring, "get_keyring", BrokenBackend)
    backend = SystemPasswordBackend()

    with pytest.raises(CredentialError, match="read Windows"):
        backend.get_password("service", "account")
    with pytest.raises(CredentialError, match="write Windows"):
        backend.set_password("service", "account", "value")
    with pytest.raises(CredentialError, match="update Windows"):
        backend.delete_password("service", "account")


def test_missing_system_keyring_password_delete_is_harmless(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MissingBackend:
        priority = 1

        def delete_password(self, service: str, account: str) -> None:
            raise PasswordDeleteError("missing")

    monkeypatch.setattr(keyring, "get_keyring", MissingBackend)
    SystemPasswordBackend().delete_password("service", "account")


def test_secret_value_is_not_in_validation_error() -> None:
    secret = "secret-value;full-cookie"
    with pytest.raises(CredentialError) as captured:
        Credentials(secret, "csrf")
    assert secret not in str(captured.value)


def test_credential_source_reraises_partial_environment(credential_store: CredentialStore) -> None:
    with pytest.raises(CredentialError, match="Set both"):
        credential_source(credential_store, {ENV_SESSDATA: "only"})
