"""Shared fixtures. Test output goes under extension/local_cloud/_test_runs/ (git-ignored) and is
removed afterwards, so tests never write outside extension/."""

from __future__ import annotations

import os
import shutil
import uuid

import pytest

import config.settings as _settings
from config.settings import output_path

# Hermetic settings: tests never read the real extension/.env (it holds the Atlas URI and the Azure account)
# and never inherit cloud settings from the shell. Tests that need a setting set it with monkeypatch.
_settings.load_dotenv = lambda *args, **kwargs: False
for _name in ("BLOB_BACKEND", "DOCSTORE_BACKEND", "FX_SOURCE", "AZURE_STORAGE_ACCOUNT_URL", "AZURE_STORAGE_CONNECTION_STRING",
              "AZURE_RAW_CONTAINER", "AZURE_INTERACTIVE_BROWSER_LOGIN", "MONGODB_URI", "MONGODB_DATABASE",
              "MONGODB_FX_COLLECTION", "ECB_API_BASE_URL"):
    os.environ.pop(_name, None)


@pytest.fixture
def sandbox():
    base = output_path("local_cloud", "_test_runs", uuid.uuid4().hex)
    base.mkdir(parents=True)
    yield base
    shutil.rmtree(base, ignore_errors=True)
    try:
        base.parent.rmdir()          # remove _test_runs/ if now empty
    except OSError:
        pass
