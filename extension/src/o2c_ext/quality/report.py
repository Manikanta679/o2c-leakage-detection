"""Plain markdown data-quality report built from the quality.* tables."""

from __future__ import annotations

import duckdb

from .dq import SOURCES, SourceResult


def render_report(con: duckdb.DuckDBPyConnection, results: list[SourceResult]) -> str:
    run_ids = [r.dq_run_id for r in results]
    marks = ",".join("?" * len(run_ids))
    total = sum(r.total for r in results)
    rejected = sum(r.rejected for r in results)
    lines = ["# Stage 4: Data-quality report", "",
             f"Checked {len(results)} Bronze sources, {total:,} records. "
             f"**{total - rejected:,} valid, {rejected:,} rejected (quarantined).**", "",
             "Bronze data is unchanged. Rejected records are copied to `quality.quarantine`; "
             "`quality.<source>_valid` views show what remains.", "",
             "## Totals by source", "", "| source | Bronze batch | total | valid | rejected | % rejected |",
             "|---|---|---|---|---|---|"]
    for r in results:
        pct = f"{100 * r.rejected / r.total:.3f}%" if r.total else "n/a"
        lines.append(f"| {r.source} | {r.batch_id} | {r.total:,} | {r.valid:,} | {r.rejected:,} | {pct} |")

    lines += ["", "## Rejection reasons by rule", "", "| rule | source | description | records rejected |", "|---|---|---|---|"]
    for rid, src, desc, n in con.execute(
            f"SELECT rule_id, source_name, description, failed_records FROM quality.rule_results "
            f"WHERE dq_run_id IN ({marks}) ORDER BY rule_id", run_ids).fetchall():
        lines.append(f"| {rid} | {src} | {desc} | {n:,} |")
    lines += ["", "A record that fails several rules is listed under each rule but counted once in the totals above."]

    lines += ["", "## Example rejected records (first per rule)", ""]
    examples = con.execute(
        f"""SELECT rule_id, source_name, bronze_row_number, record_id, reason, raw_record
            FROM quality.quarantine WHERE dq_run_id IN ({marks})
            QUALIFY row_number() OVER (PARTITION BY rule_id ORDER BY bronze_row_number, record_id) = 1
            ORDER BY rule_id""", run_ids).fetchall()
    if not examples:
        lines.append("None: no record failed any rule.")
    for rid, src, rown, recid, reason, raw in examples:
        shown = raw if len(raw) <= 300 else raw[:300] + "..."
        lines += [f"- **{rid}** ({src}, Bronze row {rown}, record `{recid}`): {reason}", f"  - `{shown}`"]

    lines += ["", "## Policy notes", "",
              "- Zero order values are allowed (negative or non-numeric are rejected).",
              "- `N/A` or blank exchange-rate cells mean 'not published'. They are not errors and are not quarantined.",
              "- Duplicates: the first occurrence stays valid, later copies are quarantined.",
              "- The legacy project keeps duplicate events. Quarantining them makes the event count differ from "
              "legacy; the reconciliation stage must quantify the effect on KPIs.", ""]
    return "\n".join(lines)
