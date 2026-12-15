"""Bronze loader: raw CSV / JSON sources into DuckDB, with lineage columns and a batch manifest.

Workflow for every source (one *batch*):
  1. Pre-flight (no DB writes): file exists, SHA-256, header matches, every row has the right
     number of fields, independent row count (Python csv module).
  2. Duplicate guard: a batch with the same (source_name, SHA-256) already ``loaded`` means this
     exact content is in Bronze, so the attempt is recorded as ``duplicate_skipped`` and nothing
     is inserted.
  3. One DuckDB transaction: INSERT rows with lineage columns, check loaded rows == counted source
     rows, write the manifest row. Any failure rolls the whole batch back.
  4. A ``failed`` manifest row (with error) is written for failures; a document mirror of every
     manifest entry goes to the document store (``bronze_manifest`` collection) when one is given.

Source files are opened read-only and never modified.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import duckdb

from config.settings import PROJECT_ROOT, WRITABLE_DIRS, EXTENSION_ROOT, is_inside_extension
from o2c_ext.docstore.base import DocStore
from o2c_ext.ingestion.ecb_api import EcbApiError, _dim, parse_exr_response

from . import schema
from .schema import CSV_SPECS, NULL_SENTINEL, SCHEMA, CsvSourceSpec

MANIFEST_COLLECTION = "bronze_manifest"
_CCY = re.compile(r"^[A-Z]{3}$")


class BronzeError(Exception):
    """Base class for Bronze ingestion failures."""


class SourceFileError(BronzeError):
    """Source file/document missing or unreadable."""


class SourceFormatError(BronzeError):
    """Source exists but is malformed (header, field counts, encoding, structure)."""


class EmptySourceError(BronzeError):
    """Source has a valid header but no data rows."""


class BatchIntegrityError(BronzeError):
    """Loaded row count does not equal the independently counted source row count."""


@dataclass(frozen=True)
class BatchResult:
    batch_id: str
    source_name: str
    status: str                 # loaded | duplicate_skipped
    source_rows: int
    loaded_rows: int
    source_file: str
    source_sha256: str
    supersedes_batch_id: str | None = None
    duplicate_of: str | None = None


# --------------------------------------------------------------------------- connection
def connect(path: Path | str | None = None) -> duckdb.DuckDBPyConnection:
    """Open (and initialise) the extension DuckDB file. Must live inside extension/<writable dir>/."""
    if path is None:
        from config.settings import load_settings
        path = load_settings().duckdb_path
    p = Path(path).resolve()
    if not is_inside_extension(p) or p.relative_to(EXTENSION_ROOT).parts[0] not in WRITABLE_DIRS:
        raise BronzeError(f"DuckDB file must be inside extension/{WRITABLE_DIRS}: {p}")
    p.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(p))
    for stmt in schema.ddl():
        con.execute(stmt)
    return con


# --------------------------------------------------------------------------- helpers
def _sha256(path: Path) -> tuple[str, int]:
    h, size = hashlib.sha256(), 0
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
            size += len(block)
    return h.hexdigest(), size


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path.resolve())


def _sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _preflight_csv(path: Path, delimiter: str, header: tuple[str, ...] | None = None,
                   check_header: Callable[[list[str]], None] | None = None) -> tuple[list[str], int]:
    """Validate a CSV without touching the DB. Returns (header, data_row_count)."""
    if not path.exists():
        raise SourceFileError(f"Source file not found: {path}")
    if not path.is_file():
        raise SourceFileError(f"Source path is not a file: {path}")
    if path.stat().st_size == 0:
        raise EmptySourceError(f"Source file is empty: {path.name}")
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f, delimiter=delimiter, quotechar='"', strict=True)
            try:
                hdr = next(reader)
            except StopIteration:
                raise EmptySourceError(f"Source file has no header: {path.name}") from None
            if header is not None and tuple(hdr) != header:
                raise SourceFormatError(
                    f"{path.name}: header does not match expected columns "
                    f"(got {hdr[:4]}... {len(hdr)} columns, expected {len(header)})"
                )
            if check_header is not None:
                check_header(hdr)
            n = 0
            for row in reader:
                if len(row) != len(hdr):
                    raise SourceFormatError(
                        f"{path.name}: line {reader.line_num} has {len(row)} fields, expected {len(hdr)}"
                    )
                n += 1
    except (UnicodeDecodeError, csv.Error) as e:
        raise SourceFormatError(f"{path.name}: unreadable CSV ({type(e).__name__}: {e})") from e
    except PermissionError as e:
        raise SourceFileError(f"{path.name}: not readable ({e})") from e
    if n == 0:
        raise EmptySourceError(f"{path.name}: header only, no data rows")
    return hdr, n


# --------------------------------------------------------------------------- loader
class BronzeLoader:
    def __init__(self, con: duckdb.DuckDBPyConnection, docstore: DocStore | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.con = con
        self.docstore = docstore
        self._now = now

    # ---- public loads ---------------------------------------------------------
    def load_csv_source(self, name: str, path: Path | str) -> BatchResult:
        spec: CsvSourceSpec = CSV_SPECS[name]
        path = Path(path)
        def prep():
            _, rows = _preflight_csv(path, spec.delimiter, header=spec.header)
            return rows, f"{rows} data rows x {len(spec.header)} columns"

        def insert(batch_id: str, loaded_at: datetime) -> int:
            cols = ", ".join(f'"{c}"' for c in spec.columns)
            struct = ", ".join(f"'{c}': 'VARCHAR'" for c in spec.columns)
            self.con.execute(
                f"""INSERT INTO {SCHEMA}.{spec.table} ({cols}, _batch_id, _source_file, _row_number, _loaded_at)
                    SELECT {cols}, ?, ?, row_number() OVER (), ?
                    FROM read_csv({_sql_str(str(path.resolve()))}, delim={_sql_str(spec.delimiter)},
                         quote='"', header=true, columns={{{struct}}},
                         nullstr={_sql_str(NULL_SENTINEL)}, parallel=false)""",
                [batch_id, _rel(path), loaded_at],
            )
            return self._count(spec.table, batch_id)

        return self._run(spec.name, path, prep, insert)

    def load_fx_csv(self, path: Path | str) -> BatchResult:
        """ECB eurofxref-hist.csv (wide: one column per currency) as raw long-form cells.
        Every cell is kept, including 'N/A' and empty ones, so nothing is lost."""
        path = Path(path)
        ccys: list[str] = []

        def check(hdr: list[str]) -> None:
            if not hdr or hdr[0] != "Date":
                raise SourceFormatError(f"{path.name}: first column must be 'Date', got {hdr[:1]}")
            names = [h for h in hdr[1:] if h != ""]     # the ECB file ends with a trailing comma
            bad = [h for h in names if not _CCY.match(h)]
            if bad or not names or len(set(names)) != len(names):
                raise SourceFormatError(f"{path.name}: invalid or duplicate currency columns {bad or names[:3]}")
            ccys[:] = names

        def prep():
            _, rows = _preflight_csv(path, ",", check_header=check)
            return rows * len(ccys), f"{rows} dates x {len(ccys)} currencies = {rows * len(ccys)} cells"

        def insert(batch_id: str, loaded_at: datetime) -> int:
            in_list = ", ".join(f'"{c}"' for c in ccys)
            self.con.execute("DROP TABLE IF EXISTS _fx_wide")
            self.con.execute(
                f"""CREATE TEMP TABLE _fx_wide AS
                    SELECT row_number() OVER () AS _rn, * FROM read_csv({_sql_str(str(path.resolve()))},
                    header=true, all_varchar=true, nullstr={_sql_str(NULL_SENTINEL)}, parallel=false)"""
            )
            self.con.execute(
                f"""INSERT INTO {SCHEMA}.fx_csv (rate_date, currency, raw_value, _batch_id, _source_file, _row_number, _loaded_at)
                    SELECT "Date", currency, raw_value, ?, ?, _rn, ?
                    FROM _fx_wide UNPIVOT INCLUDE NULLS (raw_value FOR currency IN ({in_list}))""",
                [batch_id, _rel(path), loaded_at],
            )
            self.con.execute("DROP TABLE IF EXISTS _fx_wide")
            return self._count("fx_csv", batch_id)

        return self._run("fx_csv", path, prep, insert)

    def load_fx_api(self, collection: str = "ecb_fx_api") -> list[BatchResult]:
        """Load the ECB API JSON documents stored by Stage 2 (latest version per request)."""
        if self.docstore is None:
            raise BronzeError("load_fx_api needs a document store")
        docs = [d for d in self.docstore.find(collection) if "response" in d and "request_key" in d]
        if not docs:
            raise SourceFileError(f"No ECB API documents in collection '{collection}'")
        latest: dict[str, dict] = {}
        for d in docs:
            cur = latest.get(d["request_key"])
            if cur is None or (d.get("fetched_at", ""), d["_id"]) > (cur.get("fetched_at", ""), cur["_id"]):
                latest[d["request_key"]] = d
        return [self._load_api_doc(collection, d) for _, d in sorted(latest.items())]

    # ---- one API document -----------------------------------------------------
    def _load_api_doc(self, collection: str, doc: dict) -> BatchResult:
        payload = doc["response"]
        req = doc.get("request", {})
        sha = doc.get("content_sha256") or doc.get("payload_sha256") or ""
        source_file = f"docstore:{collection}/{doc['_id']}"
        rows: list[tuple] = []

        def prep():
            try:
                parse_exr_response(payload, req["currencies"], req["start"], req["end"], allow_partial=True)
                dims = payload["structure"]["dimensions"]
                ccy_pos, ccy_vals = _dim(dims["series"], "CURRENCY")
                _, time_vals = _dim(dims["observation"], "TIME_PERIOD")
                rows.clear()
                for skey in sorted(payload["dataSets"][0]["series"]):
                    ccy = ccy_vals[int(skey.split(":")[ccy_pos])]["id"]
                    obs = payload["dataSets"][0]["series"][skey]["observations"]
                    for okey in sorted(obs, key=int):
                        raw = obs[okey][0]
                        val = float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) \
                            and math.isfinite(raw) else None
                        rows.append((time_vals[int(okey)]["id"], ccy, json.dumps(raw), val))
            except (EcbApiError, KeyError, TypeError, IndexError, ValueError) as e:
                raise SourceFormatError(f"{source_file}: invalid ECB document ({type(e).__name__}: {e})") from e
            return len(rows), f"{len(rows)} observations from request {doc['request_key']}"

        def insert(batch_id: str, loaded_at: datetime) -> int:
            self.con.executemany(
                f"""INSERT INTO {SCHEMA}.fx_api (rate_date, currency, raw_value, units_per_eur, _doc_id,
                        _request_key, _fetched_at, _batch_id, _source_file, _row_number, _loaded_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                [(d, c, r, v, doc["_id"], doc["request_key"], doc.get("fetched_at"),
                  batch_id, source_file, i, loaded_at) for i, (d, c, r, v) in enumerate(rows, 1)],
            )
            return self._count("fx_api", batch_id)

        return self._run("fx_api", None, prep, insert, source_file=source_file, sha=sha, size=doc.get("payload_bytes"))

    # ---- batch machinery ------------------------------------------------------
    def _count(self, table: str, batch_id: str) -> int:
        return self.con.execute(f"SELECT count(*) FROM {SCHEMA}.{table} WHERE _batch_id = ?", [batch_id]).fetchone()[0]

    def _run(self, source_name: str, path: Path | None, prep, insert, source_file: str | None = None,
             sha: str | None = None, size: int | None = None) -> BatchResult:
        started = self._now().replace(tzinfo=None)
        batch_id = f"{source_name}-{started:%Y%m%dT%H%M%S}-{(sha or 'pending')[:8]}-{uuid.uuid4().hex[:4]}"
        entry = {"batch_id": batch_id, "source_name": source_name,
                 "source_file": source_file or (_rel(path) if path else "?"),
                 "source_sha256": sha, "source_size_bytes": size, "source_rows": None,
                 "loaded_rows": 0, "status": "failed", "supersedes_batch_id": None, "notes": None,
                 "started_at": started, "finished_at": None, "error_type": None, "error_message": None}
        try:
            if path is not None:
                if not path.is_file():
                    raise SourceFileError(f"Source file not found: {path}")
                entry["source_sha256"], entry["source_size_bytes"] = _sha256(path)
                batch_id = f"{source_name}-{started:%Y%m%dT%H%M%S}-{entry['source_sha256'][:8]}-{batch_id[-4:]}"
                entry["batch_id"] = batch_id
            source_rows, notes = prep()
            entry.update(source_rows=source_rows, notes=notes)
            dup = self.con.execute(
                f"SELECT batch_id FROM {SCHEMA}.batch_manifest WHERE source_name=? AND source_sha256=? AND status='loaded'",
                [source_name, entry["source_sha256"]]).fetchone()
            if dup:
                entry.update(status="duplicate_skipped", notes=f"identical content already loaded in {dup[0]}",
                             finished_at=self._now().replace(tzinfo=None))
                self._write_manifest(entry)
                return self._result(entry, duplicate_of=dup[0])
            prev = self.con.execute(
                f"SELECT batch_id FROM {SCHEMA}.batch_manifest WHERE source_name=? AND status='loaded' "
                "ORDER BY finished_at DESC, batch_id DESC LIMIT 1", [source_name]).fetchone()
            entry["supersedes_batch_id"] = prev[0] if prev else None

            self.con.begin()
            try:
                loaded = insert(batch_id, started)
                if loaded != source_rows:
                    raise BatchIntegrityError(
                        f"{source_name}: loaded {loaded} rows but the source has {source_rows}")
                entry.update(status="loaded", loaded_rows=loaded, finished_at=self._now().replace(tzinfo=None))
                self._insert_manifest_row(entry)
                self.con.commit()
            except BaseException:
                self.con.rollback()
                raise
            self._mirror(entry)
            return self._result(entry)
        except BronzeError as e:
            self._record_failure(entry, e)
            raise
        except OSError as e:
            err = SourceFileError(f"{source_name}: cannot read source ({type(e).__name__})")
            self._record_failure(entry, err)
            raise err from e
        except duckdb.Error as e:
            self._record_failure(entry, e)
            raise BronzeError(f"{source_name}: DuckDB rejected the source ({type(e).__name__}: {str(e)[:200]})") from e

    def _result(self, e: dict, duplicate_of: str | None = None) -> BatchResult:
        return BatchResult(e["batch_id"], e["source_name"], e["status"], e["source_rows"] or 0,
                           e["loaded_rows"] or 0, e["source_file"], e["source_sha256"] or "",
                           e["supersedes_batch_id"], duplicate_of)

    def _insert_manifest_row(self, e: dict) -> None:
        self.con.execute(
            f"""INSERT INTO {SCHEMA}.batch_manifest (batch_id, source_name, source_file, source_sha256,
                source_size_bytes, source_rows, loaded_rows, status, supersedes_batch_id, notes,
                started_at, finished_at, error_type, error_message) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [e["batch_id"], e["source_name"], e["source_file"], e["source_sha256"], e["source_size_bytes"],
             e["source_rows"], e["loaded_rows"], e["status"], e["supersedes_batch_id"], e["notes"],
             e["started_at"], e["finished_at"], e["error_type"], e["error_message"]])

    def _write_manifest(self, e: dict) -> None:
        self._insert_manifest_row(e)
        self._mirror(e)

    def _record_failure(self, e: dict, exc: BaseException) -> None:
        e.update(status="failed", loaded_rows=0, finished_at=self._now().replace(tzinfo=None),
                 error_type=type(exc).__name__, error_message=str(exc)[:300])
        self._write_manifest(e)

    def _mirror(self, e: dict) -> None:
        if self.docstore is None:
            return
        doc = {k: (v.isoformat(timespec="seconds") if isinstance(v, datetime) else v) for k, v in e.items()}
        doc["_id"] = e["batch_id"]
        self.docstore.insert_one(MANIFEST_COLLECTION, doc)
