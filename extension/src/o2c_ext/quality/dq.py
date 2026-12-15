"""Data-quality rules and quarantine for the Bronze layer (Stage 4).

How it works
- Rules are plain SQL conditions over the latest loaded Bronze batch of each source.
- A record that fails a rule is COPIED into ``quality.quarantine`` with the rule id, a reason and
  the full original row as JSON. Bronze itself is never changed.
- ``quality.<source>_valid`` views show the Bronze rows of the latest batch that are not
  quarantined. They are filters, not a Silver layer: no typing, cleaning or joining.
- Re-running for the same Bronze batch replaces that batch's quarantine rows (no doubling).
- A record failing several rules gets one quarantine row per rule; "rejected records" counts
  each record once.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import duckdb

from config.settings import load_business_rules, load_dq_rules
from o2c_ext.bronze.verify import latest_batch

SOURCES = ("events", "cases", "fx_csv", "fx_api")
TABLE = {s: s for s in SOURCES}
# Value that uniquely identifies one record of a source inside a batch.
RECORD_ID = {
    "events": "CAST(t._row_number AS VARCHAR)",
    "cases": "CAST(t._row_number AS VARCHAR)",
    "fx_api": "CAST(t._row_number AS VARCHAR)",
    # one source row holds many currency cells; row number + currency is unique even when a
    # (date, currency) pair is duplicated in the file
    "fx_csv": "CAST(t._row_number AS VARCHAR) || '|' || t.currency",
}
_TS_FORMAT = "%Y-%m-%d %H:%M:%S.%f"

DDL = [
    "CREATE SCHEMA IF NOT EXISTS quality",
    """CREATE TABLE IF NOT EXISTS quality.quarantine (
        dq_run_id VARCHAR NOT NULL, source_name VARCHAR NOT NULL, bronze_batch_id VARCHAR NOT NULL,
        bronze_row_number BIGINT NOT NULL, record_id VARCHAR NOT NULL, rule_id VARCHAR NOT NULL,
        reason VARCHAR NOT NULL, raw_record VARCHAR, quarantined_at TIMESTAMP NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS quality.dq_run (
        dq_run_id VARCHAR PRIMARY KEY, source_name VARCHAR NOT NULL, bronze_batch_id VARCHAR NOT NULL,
        total_records BIGINT, rejected_records BIGINT, valid_records BIGINT,
        started_at TIMESTAMP, finished_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS quality.rule_results (
        dq_run_id VARCHAR NOT NULL, source_name VARCHAR NOT NULL, rule_id VARCHAR NOT NULL,
        description VARCHAR, failed_records BIGINT)""",
]


class DataQualityError(Exception):
    pass


@dataclass(frozen=True)
class Rule:
    id: str
    source: str
    where: str            # SQL condition on alias t (true = record fails)
    reason: str           # SQL expression (alias t) giving the rejection reason
    qualify: str | None = None   # optional window condition (used by duplicate rules)


@dataclass(frozen=True)
class SourceResult:
    dq_run_id: str
    source: str
    batch_id: str
    total: int
    rejected: int
    valid: int
    by_rule: dict[str, int]


def _lit(values) -> str:
    return "[" + ", ".join("'" + str(v).replace("'", "''") + "'" for v in values) + "]"


def _blank(col: str) -> str:
    return f"({col} IS NULL OR trim({col}) = '')"


def _positive_number(col: str) -> str:
    n = f"try_cast({col} AS DOUBLE)"
    return f"coalesce({n} > 0 AND isfinite({n}), false)"


def build_rules(cases_batch: str | None = None, events_batch: str | None = None) -> list[Rule]:
    """The 15 rules. Relationship rules need the batch id of the other source."""
    br = load_business_rules()
    orgs, terms = _lit(br["sales_org_currency"]), _lit(br["payment_terms"])
    val = "try_cast(t.so_value AS DOUBLE)"
    return [
        Rule("DQ01", "events", f"{_blank('t.sales_order_id')} OR {_blank('t.activity')}",
             f"CASE WHEN {_blank('t.sales_order_id')} THEN 'Missing sales_order_id' ELSE 'Missing activity' END"),
        Rule("DQ02", "events", f"try_strptime(trim(t.\"timestamp\"), '{_TS_FORMAT}') IS NULL",
             "'Invalid or missing timestamp: ' || coalesce(t.\"timestamp\", 'NULL')"),
        Rule("DQ03", "events", "true", "'Duplicate of an earlier event row'",
             qualify="row_number() OVER (PARTITION BY t.sales_order_id, t.activity, t.\"timestamp\", "
                     "t.automation, t.created_by ORDER BY t._row_number) > 1"),
        Rule("DQ04", "events",
             f"NOT {_blank('t.sales_order_id')} AND NOT EXISTS (SELECT 1 FROM bronze.cases c "
             f"WHERE c._batch_id = '{cases_batch}' AND trim(c.sales_order_id) = trim(t.sales_order_id))",
             "'Order ' || t.sales_order_id || ' has no case record'"),
        Rule("DQ05", "cases", f"{_blank('t.sales_order_id')} OR {_blank('t.so_customer')}",
             f"CASE WHEN {_blank('t.sales_order_id')} THEN 'Missing sales_order_id' ELSE 'Missing customer' END"),
        Rule("DQ06", "cases", f"{val} IS NULL OR {val} < 0 OR NOT isfinite({val})",
             "'Invalid order value: ' || coalesce(t.so_value, 'NULL')"),
        Rule("DQ07", "cases", "true", "'Duplicate sales_order_id ' || t.sales_order_id",
             qualify="row_number() OVER (PARTITION BY trim(t.sales_order_id) ORDER BY t._row_number) > 1"),
        Rule("DQ08", "cases",
             f"NOT list_contains({orgs}, trim(t.so_sales_org)) OR NOT list_contains({terms}, trim(t.so_payment_term))",
             f"CASE WHEN NOT list_contains({orgs}, trim(t.so_sales_org)) "
             "THEN 'Unmapped sales org: ' || coalesce(t.so_sales_org, 'NULL') "
             "ELSE 'Unmapped payment term: ' || coalesce(t.so_payment_term, 'NULL') END"),
        Rule("DQ09", "cases",
             f"NOT {_blank('t.sales_order_id')} AND NOT EXISTS (SELECT 1 FROM bronze.events e "
             f"WHERE e._batch_id = '{events_batch}' AND trim(e.sales_order_id) = trim(t.sales_order_id))",
             "'Order ' || t.sales_order_id || ' has no events'"),
        Rule("DQ10", "fx_csv", f"t.raw_value NOT IN ('N/A', '') AND NOT {_positive_number('t.raw_value')}",
             "'Invalid exchange rate: ' || t.raw_value"),
        Rule("DQ11", "fx_csv", "try_strptime(trim(t.rate_date), '%Y-%m-%d') IS NULL",
             "'Invalid or missing rate date: ' || coalesce(t.rate_date, 'NULL')"),
        Rule("DQ12", "fx_csv", "true", "'Duplicate rate for ' || t.rate_date || ' ' || t.currency",
             qualify="row_number() OVER (PARTITION BY t.rate_date, t.currency ORDER BY t._row_number) > 1"),
        Rule("DQ13", "fx_api",
             "t.units_per_eur IS NULL OR NOT (t.units_per_eur > 0 AND isfinite(t.units_per_eur))",
             "'Invalid API exchange rate: ' || coalesce(t.raw_value, 'NULL')"),
        Rule("DQ14", "fx_api", "try_strptime(trim(t.rate_date), '%Y-%m-%d') IS NULL",
             "'Invalid or missing rate date: ' || coalesce(t.rate_date, 'NULL')"),
        Rule("DQ15", "fx_api", "true", "'Duplicate API rate for ' || t.rate_date || ' ' || t.currency",
             qualify="row_number() OVER (PARTITION BY t.rate_date, t.currency ORDER BY t._row_number) > 1"),
    ]


def init_quality(con: duckdb.DuckDBPyConnection) -> None:
    for stmt in DDL:
        con.execute(stmt)


def _create_views(con: duckdb.DuckDBPyConnection) -> None:
    for s in SOURCES:
        con.execute(f"""
            CREATE OR REPLACE VIEW quality.{s}_valid AS
            SELECT t.* FROM bronze.{TABLE[s]} t
            WHERE t._batch_id = (SELECT batch_id FROM bronze.batch_manifest
                                 WHERE source_name = '{s}' AND status = 'loaded'
                                 ORDER BY finished_at DESC, batch_id DESC LIMIT 1)
              AND NOT EXISTS (SELECT 1 FROM quality.quarantine q
                              WHERE q.source_name = '{s}' AND q.bronze_batch_id = t._batch_id
                                AND q.record_id = {RECORD_ID[s]})""")


def run_quality(con: duckdb.DuckDBPyConnection, sources: tuple[str, ...] = SOURCES,
                now=lambda: datetime.now(timezone.utc)) -> list[SourceResult]:
    """Check the latest loaded Bronze batch of each source. Bronze is only read."""
    init_quality(con)
    batches = {s: latest_batch(con, s) for s in SOURCES}
    for s in sources:
        if batches[s] is None:
            raise DataQualityError(f"No loaded Bronze batch for '{s}'. Run the Bronze build first.")
    if ("events" in sources and batches["cases"] is None) or ("cases" in sources and batches["events"] is None):
        raise DataQualityError("Relationship rules need both the events and the cases batches")
    descriptions = {r["id"]: r["description"] for r in load_dq_rules()}
    rules = build_rules(cases_batch=batches["cases"], events_batch=batches["events"])
    missing = {r.id for r in rules} - set(descriptions)
    if missing:
        raise DataQualityError(f"Rules missing from config/dq_rules.yaml: {sorted(missing)}")

    results = []
    for s in sources:
        batch = batches[s]
        run_id = f"dq-{s}-{now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:4]}"
        started = now().replace(tzinfo=None)
        con.begin()
        try:
            con.execute("DELETE FROM quality.quarantine WHERE source_name = ? AND bronze_batch_id = ?", [s, batch])
            for r in (x for x in rules if x.source == s):
                qual = f"QUALIFY {r.qualify}" if r.qualify else ""
                con.execute(
                    f"""INSERT INTO quality.quarantine
                        SELECT ?, ?, t._batch_id, t._row_number, {RECORD_ID[s]}, ?, {r.reason}, to_json(t), ?
                        FROM bronze.{TABLE[s]} t WHERE t._batch_id = ? AND ({r.where}) {qual}""",
                    [run_id, s, r.id, started, batch])
            total = con.execute(f"SELECT count(*) FROM bronze.{TABLE[s]} WHERE _batch_id = ?", [batch]).fetchone()[0]
            rejected = con.execute(
                "SELECT count(DISTINCT record_id) FROM quality.quarantine WHERE source_name=? AND bronze_batch_id=?",
                [s, batch]).fetchone()[0]
            by_rule = {r.id: con.execute(
                "SELECT count(*) FROM quality.quarantine WHERE source_name=? AND bronze_batch_id=? AND rule_id=?",
                [s, batch, r.id]).fetchone()[0] for r in rules if r.source == s}
            con.execute("INSERT INTO quality.dq_run VALUES (?,?,?,?,?,?,?,?)",
                        [run_id, s, batch, total, rejected, total - rejected, started, now().replace(tzinfo=None)])
            for rid, n in by_rule.items():
                con.execute("INSERT INTO quality.rule_results VALUES (?,?,?,?,?)", [run_id, s, rid, descriptions[rid], n])
            con.commit()
        except BaseException:
            con.rollback()
            raise
        results.append(SourceResult(run_id, s, batch, total, rejected, total - rejected, by_rule))
    _create_views(con)
    return results
