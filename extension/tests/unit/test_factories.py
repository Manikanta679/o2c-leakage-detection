"""Backend selection through the existing settings (BLOB_BACKEND / DOCSTORE_BACKEND)."""

from __future__ import annotations

from pathlib import Path
import tempfile

import pytest

from config.settings import ConfigError, load_settings
from o2c_ext.docstore.factory import get_docstore
from o2c_ext.docstore.local_json import LocalJsonDocStore
from o2c_ext.docstore.mongo import MongoDocStore
from o2c_ext.storage.azure_blob import AzureBlobStore
from o2c_ext.storage.factory import get_blob_store
from o2c_ext.storage.local_fs import LocalFsBlobStore

NO_ENV_FILE = Path(tempfile.gettempdir()) / "no_such.env"
VARS = ("BLOB_BACKEND", "DOCSTORE_BACKEND", "AZURE_STORAGE_ACCOUNT_URL", "AZURE_STORAGE_CONNECTION_STRING",
        "AZURE_INTERACTIVE_BROWSER_LOGIN", "MONGODB_URI",
        "AZURE_RAW_CONTAINER", "MONGODB_DATABASE")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for v in VARS:
        monkeypatch.delenv(v, raising=False)


def test_defaults_select_local_backends():
    s = load_settings(NO_ENV_FILE)
    assert isinstance(get_blob_store(s), LocalFsBlobStore)
    assert isinstance(get_docstore(s), LocalJsonDocStore)


def test_azure_backend_selected_without_connecting(monkeypatch):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_URL", "https://acct.blob.core.windows.net/")
    monkeypatch.setenv("AZURE_RAW_CONTAINER", "o2c-raw-data")
    store = get_blob_store(load_settings(NO_ENV_FILE))
    assert isinstance(store, AzureBlobStore) and store.backend == "azure"
    assert store.container == "o2c-raw-data"
    assert store._account_url == "https://acct.blob.core.windows.net"      # trailing slash dropped
    assert store._cc is None and store._credential is None                # no sign-in, no connection
    assert store._interactive_browser is False


def test_browser_login_flag_reaches_the_store(monkeypatch):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_URL", "https://acct.blob.core.windows.net")
    monkeypatch.setenv("AZURE_INTERACTIVE_BROWSER_LOGIN", "true")
    assert get_blob_store(load_settings(NO_ENV_FILE))._interactive_browser is True
    monkeypatch.setenv("AZURE_INTERACTIVE_BROWSER_LOGIN", "maybe")
    with pytest.raises(ConfigError):
        load_settings(NO_ENV_FILE)


def test_azurite_backend_is_gone(monkeypatch):
    monkeypatch.setenv("BLOB_BACKEND", "azurite")
    with pytest.raises(ConfigError):
        load_settings(NO_ENV_FILE)


@pytest.mark.parametrize("url", [
    "http://acct.blob.core.windows.net", "acct.blob.core.windows.net", "https://acct.blob.core.windows.net?sv=1&sig=abc",
    "https://user@acct.blob.core.windows.net", "UseDevelopmentStorage=true",
    "DefaultEndpointsProtocol=https;AccountName=a;AccountKey=k", "https://",
])
def test_account_url_must_be_a_plain_https_url(monkeypatch, url):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_URL", url)
    with pytest.raises(ConfigError):
        load_settings(NO_ENV_FILE)


def test_connection_string_setting_is_ignored(monkeypatch):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    monkeypatch.setenv("AZURE_STORAGE_CONNECTION_STRING", "UseDevelopmentStorage=true")
    with pytest.raises(ConfigError):                       # no account URL: a connection string is not a fallback
        load_settings(NO_ENV_FILE)


@pytest.mark.parametrize("backend", ["local_mongo", "atlas"])
def test_mongo_backends_selected_without_connecting(monkeypatch, backend):
    monkeypatch.setenv("DOCSTORE_BACKEND", backend)
    monkeypatch.setenv("MONGODB_URI", "mongodb://localhost:27017")
    monkeypatch.setenv("MONGODB_DATABASE", "custom_db")
    store = get_docstore(load_settings(NO_ENV_FILE))
    assert isinstance(store, MongoDocStore)
    assert store.backend == backend
    assert store._client is None and store._db is None
    assert store._database_name == "custom_db"


def test_cloud_backend_without_credentials_fails_clearly(monkeypatch):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    with pytest.raises(ConfigError):
        load_settings(NO_ENV_FILE)
    monkeypatch.delenv("BLOB_BACKEND")
    monkeypatch.setenv("DOCSTORE_BACKEND", "atlas")
    with pytest.raises(ConfigError):
        load_settings(NO_ENV_FILE)


def test_env_example_placeholders_count_as_unset(monkeypatch):
    monkeypatch.setenv("BLOB_BACKEND", "azure")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_URL", "<your-account-url>")
    with pytest.raises(ConfigError):
        load_settings(NO_ENV_FILE)


def test_invalid_backend_name_rejected(monkeypatch):
    monkeypatch.setenv("BLOB_BACKEND", "s3")
    with pytest.raises(ConfigError):
        load_settings(NO_ENV_FILE)


def test_local_store_default_paths_are_inside_extension_and_container_named():
    s = load_settings(NO_ENV_FILE)
    store = get_blob_store(s)
    assert store.container == "o2c-raw-data"                # same default as .env.example
    assert s.mongodb_database == "o2c_db"


def test_tests_do_not_read_the_real_dot_env():
    """conftest disables .env loading: the real file (Atlas URI, Azure account) never reaches a test."""
    import os
    s = load_settings()                                   # default env file = extension/.env, ignored by the tests
    assert s.blob_backend == "local_fs" and s.docstore_backend == "local_json" and s.mongodb_uri is None
    assert "MONGODB_URI" not in os.environ and "AZURE_STORAGE_ACCOUNT_URL" not in os.environ
