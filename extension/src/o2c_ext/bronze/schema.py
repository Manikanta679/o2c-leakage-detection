"""Bronze layer definitions: raw tables, expected source headers, manifest table.

Principles
- Bronze keeps source values exactly as delivered: every CSV column is VARCHAR, nothing is
  trimmed, typed, de-duplicated or dropped (empty strings stay empty strings, 'N/A' stays 'N/A').
- Every row carries lineage columns: _batch_id, _source_file, _row_number, _loaded_at.
- Tables are append-only. A changed source file is a NEW batch; old batches stay.
- Source CSV files are only ever read.
"""

from __future__ import annotations

from dataclasses import dataclass

SCHEMA = "bronze"
# DuckDB turns empty unquoted CSV fields into NULL by default. A sentinel that never occurs in
# the data keeps empty fields as '' so Bronze stays verbatim.
NULL_SENTINEL = "__BRONZE_NO_NULL__"
LINEAGE_COLUMNS = ("_batch_id", "_source_file", "_row_number", "_loaded_at")


@dataclass(frozen=True)
class CsvSourceSpec:
    name: str                       # logical source name used in the manifest
    table: str
    filename: str
    delimiter: str
    header: tuple[str, ...]         # exact expected header, in order
    columns: tuple[str, ...]        # Bronze column names, same order as header


EVENTS = CsvSourceSpec(
    name="events", table="events", filename="OTC_Events_900k.csv", delimiter=";",
    header=("Sales Order ID", "Activity", "Timestamp", "Automation", "CreatedBy"),
    columns=("sales_order_id", "activity", "timestamp", "automation", "created_by"),
)

CASES = CsvSourceSpec(
    name="cases", table="cases", filename="OTC_Cases_92k.csv", delimiter=";",
    header=(
        "Sales Order ID", "SO: Business Area", "SO: Value", "SO: Company Code", "SO: Customer",
        "SO: Customer Country", "SO: Customer Group", "SO: Delivery Block", "SO: Item Category",
        "SO: Material Group", "SO: Payment term", "SO: RowNumber", "SO: Sales Org", "SO: Type",
        "KPI: On Time Delivery", "KPI: Paid On Time", "KPI: Price Changed", "KPI: Material Changed",
    ),
    columns=(
        "sales_order_id", "so_business_area", "so_value", "so_company_code", "so_customer",
        "so_customer_country", "so_customer_group", "so_delivery_block", "so_item_category",
        "so_material_group", "so_payment_term", "so_rownumber", "so_sales_org", "so_type",
        "kpi_on_time_delivery", "kpi_paid_on_time", "kpi_price_changed", "kpi_material_changed",
    ),
)

CSV_SPECS = {s.name: s for s in (EVENTS, CASES)}

FX_CSV_FILENAME = "eurofxref-hist.csv"
SOURCE_NAMES = ("events", "cases", "fx_csv", "fx_api")

_LINEAGE_DDL = (
    "_batch_id VARCHAR NOT NULL, _source_file VARCHAR NOT NULL, "
    "_row_number BIGINT NOT NULL, _loaded_at TIMESTAMP NOT NULL"
)


def ddl() -> list[str]:
    stmts = [f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"]
    for spec in CSV_SPECS.values():
        cols = ", ".join(f'"{c}" VARCHAR' for c in spec.columns)   # quoted: "timestamp" is a type name
        stmts.append(f"CREATE TABLE IF NOT EXISTS {SCHEMA}.{spec.table} ({cols}, {_LINEAGE_DDL})")
    stmts.append(
        f"CREATE TABLE IF NOT EXISTS {SCHEMA}.fx_csv ("
        f"rate_date VARCHAR, currency VARCHAR, raw_value VARCHAR, {_LINEAGE_DDL})"
    )
    stmts.append(
        f"CREATE TABLE IF NOT EXISTS {SCHEMA}.fx_api ("
        f"rate_date VARCHAR, currency VARCHAR, raw_value VARCHAR, units_per_eur DOUBLE, "
        f"_doc_id VARCHAR, _request_key VARCHAR, _fetched_at VARCHAR, {_LINEAGE_DDL})"
    )
    stmts.append(
        f"CREATE TABLE IF NOT EXISTS {SCHEMA}.batch_manifest ("
        "batch_id VARCHAR PRIMARY KEY, source_name VARCHAR NOT NULL, source_file VARCHAR NOT NULL, "
        "source_sha256 VARCHAR, source_size_bytes BIGINT, source_rows BIGINT, loaded_rows BIGINT, "
        "status VARCHAR NOT NULL, supersedes_batch_id VARCHAR, notes VARCHAR, "
        "started_at TIMESTAMP NOT NULL, finished_at TIMESTAMP, "
        "error_type VARCHAR, error_message VARCHAR)"
    )
    return stmts
