# O2C Leakage Detection: Data-Platform Extension, Overview

**Author:** Manikanta Engalligi
**Scope:** everything under `extension/`
**Status:** complete and verified (see [09_testing_and_limitations.md](09_testing_and_limitations.md))

## 1. The business problem in plain language

A company sells goods in a chain of steps called **Order-to-Cash (O2C)**:

1. A customer sends a purchase order.
2. The company records a sales order.
3. The goods are prepared, shipped and **issued** (they leave the warehouse).
4. The company sends an **invoice**.
5. The customer **pays** (the invoice is cleared).

Cash only arrives at step 5. Every day lost between the steps is a day the company waits for money it has already earned. That waiting time is **cash leakage**. The original project finds four kinds of leakage in a real SAP-style event log of 91,746 sales orders (EUR 652.9 million of order value):

| Leakage type | What it means | Cash effect found (EUR) |
|---|---|---|
| Billing lag | Goods shipped but the invoice is late or missing | 1.07 million |
| Dispute / rework | Orders changed, rejected or disputed, so payment is slower | 4.47 million |
| Holds | Orders blocked (credit, compliance, service ...) before delivery | 1.93 million |
| Collection lag | Customers pay later than their contract allows | 96.88 million |

"Cash effect" means: order value x extra days / 365, i.e. how much money was tied up for an extra period. A 6% cost of capital turns it into an interest cost. The four figures overlap (one order can have several problems), so they must not be added up as one total. The average invoice is paid in 44.14 days against 54.48 days allowed by contract, so the company-wide average looks healthy while individual late and blocked orders hide the leakage.

The original project (SQLite, SQL, Power BI) is documented in the top-level `docs/` folder. It is **not changed** by this extension.

## 2. What the extension adds

The original project is a one-off analysis. The extension rebuilds the same results as a small, repeatable **data platform**, using engineering practices a real data team would use:

| Addition | Purpose |
|---|---|
| Bronze / Silver / Gold layers in DuckDB | Raw data kept as received, cleaned data, then business tables and KPIs |
| Data-quality rules and quarantine | Bad or duplicate records are set aside, never silently dropped |
| Reconciliation with the original SQLite results | Proves the rebuilt numbers equal the original numbers |
| One-command pipeline | Runs all four stages and checks the KPIs |
| ECB exchange-rate API ingestion | Gets the same exchange rates from the public ECB API and compares them with the CSV |
| Azure Blob Storage | The three raw CSV files are stored in the cloud with checksum proof |
| MongoDB Atlas | A cloud document database; one real ECB JSON response is stored and verified |
| Automated tests (581) | Safety, unit and real-data reconciliation tests |

## 3. What the extension does not do

- It does not change any file outside `extension/` (the original database, CSVs, SQL, documents and the Power BI dashboard are untouched; this is checked by tests and by file checksums).
- It does not change any KPI formula. Gold is a line-by-line port of the original SQL.
- **Azure and MongoDB Atlas do not feed the pipeline.** Bronze reads the local CSV files and the local copy of the ECB documents. The cloud integrations are tested and verified separately. See [02_architecture.md](02_architecture.md).
- The Power BI dashboard still uses its own exported CSV files. The pipeline does not write to Power BI.

## 4. Glossary

| Term | Meaning |
|---|---|
| Bronze | Raw tables exactly as loaded from the sources, plus lineage columns |
| Data quality (DQ) | 15 checks that find bad records; failing records go to a quarantine table |
| Quarantine | A table that holds rejected records with the rule and reason; Bronze is never changed |
| Silver | Cleaned and typed data built from the records that passed the checks |
| Gold | Business tables: dimensions, facts and the four KPI marts |
| Mart | A ready-made summary table for reporting (for example the leakage ranking) |
| DSO | Days Sales Outstanding: days from invoice to payment |
| ECB | European Central Bank; publishes daily euro exchange rates |
| Blob | A file stored in Azure Blob Storage |
| Document | A JSON record stored in MongoDB |
| Reconciliation | Comparing two independently produced sets of numbers |

## 5. Where to read next

| Document | Topic |
|---|---|
| [02_architecture.md](02_architecture.md) | Architecture diagram and data flows |
| [03_azure_blob_storage.md](03_azure_blob_storage.md) | Azure setup, sign-in, upload and verification |
| [04_mongodb_atlas.md](04_mongodb_atlas.md) | MongoDB Atlas setup and connection test |
| [05_ecb_to_atlas_demo.md](05_ecb_to_atlas_demo.md) | ECB JSON stored in Atlas |
| [06_configuration_and_security.md](06_configuration_and_security.md) | Settings and credential safety |
| [07_running_the_pipeline.md](07_running_the_pipeline.md) | Running and rerunning the pipeline |
| [08_data_quality_and_validation.md](08_data_quality_and_validation.md) | Quality rules, reconciliation, KPI results |
| [09_testing_and_limitations.md](09_testing_and_limitations.md) | Test results and known limitations |
| [10_project_structure.md](10_project_structure.md) | Folder structure |
