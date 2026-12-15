"""Central configuration loader for the extension.

- Reads extension/.env (never the legacy project) via python-dotenv.
- Resolves every path relative to extension/, never to a hard-coded drive path.
- Exposes the only sanctioned way to build an output path: ``output_path()``,
  which refuses anything that resolves outside extension/.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

EXTENSION_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = EXTENSION_ROOT.parent          # the existing O2C Leakage project (read-only)
CONFIG_DIR = EXTENSION_ROOT / "config"

BLOB_BACKENDS = ("local_fs", "azure")
DOCSTORE_BACKENDS = ("local_json", "local_mongo", "atlas")
FX_SOURCES = ("csv", "api")

# Directories inside extension/ where generated data may be written.
WRITABLE_DIRS = ("lakehouse", "local_cloud", "quarantine_out", "reports")

# Legacy inputs. READ-ONLY: used for reading raw CSVs and (via legacy_readonly) the SQLite DB.
LEGACY_RAW_DIR = PROJECT_ROOT / "data" / "raw"
LEGACY_DB_PATH = PROJECT_ROOT / "data" / "clean" / "o2c_leakage.db"


class ConfigError(ValueError):
    """Invalid or unsafe configuration."""


def is_inside_extension(path: Path | str) -> bool:
    resolved = Path(path).resolve()
    try:
        resolved.relative_to(EXTENSION_ROOT)
        return True
    except ValueError:
        return False


def output_path(*parts: str) -> Path:
    """Build a path for generated output. Must resolve inside a writable dir of extension/."""
    p = EXTENSION_ROOT.joinpath(*parts).resolve()
    if not is_inside_extension(p):
        raise ConfigError(f"Refusing output path outside extension/: {p}")
    rel = p.relative_to(EXTENSION_ROOT)
    if not rel.parts or rel.parts[0] not in WRITABLE_DIRS:
        raise ConfigError(
            f"Output must be under one of {WRITABLE_DIRS} inside extension/, got: {rel}"
        )
    return p


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = os.getenv(name, default).split("#", 1)[0].strip()
    if value not in allowed:
        raise ConfigError(f"{name}={value!r} is not one of {allowed}")
    return value


def _flag(name: str) -> bool:
    value = os.getenv(name, "false").split("#", 1)[0].strip().lower()
    if value not in ("true", "false"):
        raise ConfigError(f"{name}={value!r} must be true or false")
    return value == "true"


def _account_url(url: str | None) -> str | None:
    """A plain https account URL only. Keys, SAS tokens and connection strings are refused."""
    if url is None:
        return None
    url = url.rstrip("/")
    bad = ("?", "@", ";", " ", "AccountKey", "SharedAccessSignature", "sig=")
    if not url.startswith("https://") or len(url) <= len("https://") or any(b in url for b in bad):
        raise ConfigError("AZURE_STORAGE_ACCOUNT_URL must be a plain https URL such as "
                          "https://<account>.blob.core.windows.net (no keys, SAS tokens or connection strings)")
    return url


def validate_mongo_uri(uri: str) -> str:
    """Scheme check only. The value is never echoed in the error (it contains credentials)."""
    if not (uri.startswith("mongodb://") or uri.startswith("mongodb+srv://")) or any(c.isspace() for c in uri):
        raise ConfigError("MONGODB_URI must start with mongodb:// or mongodb+srv:// and contain no spaces (value hidden)")
    return uri


@dataclass(frozen=True)
class Settings:
    blob_backend: str
    docstore_backend: str
    fx_source: str
    azure_account_url: str | None
    azure_interactive_browser_login: bool
    azure_raw_container: str
    mongodb_uri: str | None = field(repr=False)        # holds credentials: never shown in repr/logs
    mongodb_database: str
    mongodb_fx_collection: str
    ecb_api_base_url: str
    duckdb_path: Path
    local_blob_root: Path
    local_docstore_root: Path
    quarantine_dir: Path
    reports_dir: Path


def _opt(name: str) -> str | None:
    value = os.getenv(name, "").split("#", 1)[0].strip()
    # .env.example placeholders look like <...>; treat them as unset.
    if not value or (value.startswith("<") and value.endswith(">")):
        return None
    return value


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from extension/.env (if present) and the process environment."""
    load_dotenv(env_file or (EXTENSION_ROOT / ".env"), override=False)
    s = Settings(
        blob_backend=_choice("BLOB_BACKEND", "local_fs", BLOB_BACKENDS),
        docstore_backend=_choice("DOCSTORE_BACKEND", "local_json", DOCSTORE_BACKENDS),
        fx_source=_choice("FX_SOURCE", "csv", FX_SOURCES),
        azure_account_url=_account_url(_opt("AZURE_STORAGE_ACCOUNT_URL")),
        azure_interactive_browser_login=_flag("AZURE_INTERACTIVE_BROWSER_LOGIN"),
        azure_raw_container=_opt("AZURE_RAW_CONTAINER") or "o2c-raw-data",
        mongodb_uri=_opt("MONGODB_URI"),
        mongodb_database=_opt("MONGODB_DATABASE") or "o2c_db",
        mongodb_fx_collection=_opt("MONGODB_FX_COLLECTION") or "ecb_fx_api",
        ecb_api_base_url=_opt("ECB_API_BASE_URL")
        or "https://data-api.ecb.europa.eu/service/data",
        duckdb_path=output_path("lakehouse", "o2c_extension.duckdb"),
        local_blob_root=output_path("local_cloud", "blob"),
        local_docstore_root=output_path("local_cloud", "docstore"),
        quarantine_dir=output_path("quarantine_out"),
        reports_dir=output_path("reports"),
    )
    # Fail early (without connecting) if a cloud backend is chosen but not configured.
    if s.blob_backend == "azure" and not s.azure_account_url:
        raise ConfigError("BLOB_BACKEND=azure needs AZURE_STORAGE_ACCOUNT_URL (sign-in uses DefaultAzureCredential)")
    if s.docstore_backend in ("local_mongo", "atlas"):
        if not s.mongodb_uri:
            raise ConfigError(f"DOCSTORE_BACKEND={s.docstore_backend} needs MONGODB_URI")
        validate_mongo_uri(s.mongodb_uri)
    return s


def load_business_rules() -> dict:
    rules = _load_yaml(CONFIG_DIR / "business_rules.yaml")
    required = (
        "metrics", "calendar", "happy_path_activities", "rework_activities",
        "credit_hold_blocks", "activities", "payment_terms", "delivery_blocks",
        "region_overrides", "default_region", "sales_org_currency",
    )
    missing = [k for k in required if k not in rules]
    if missing:
        raise ConfigError(f"business_rules.yaml missing keys: {missing}")
    return rules


def load_dq_rules() -> list[dict]:
    rules = _load_yaml(CONFIG_DIR / "dq_rules.yaml")["rules"]
    ids = [r["id"] for r in rules]
    if len(ids) != len(set(ids)):
        raise ConfigError("dq_rules.yaml contains duplicate rule ids")
    for r in rules:
        if r["action"] not in ("quarantine", "warn"):
            raise ConfigError(f"{r['id']}: invalid action {r['action']!r}")
        if r["severity"] not in ("error", "warn", "info"):
            raise ConfigError(f"{r['id']}: invalid severity {r['severity']!r}")
    return rules


def _load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)
