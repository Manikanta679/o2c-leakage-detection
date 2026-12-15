# Architecture

**Author:** Manikanta Engalligi

## 1. Diagram

```mermaid
flowchart TB
    subgraph SRC["Original project (read-only, never modified)"]
        CSV["data/raw CSV files<br/>OTC_Events_900k.csv (900,113 rows)<br/>OTC_Cases_92k.csv (91,746 rows)<br/>eurofxref-hist.csv (ECB history)"]
        SQLITE[("Legacy SQLite database<br/>read-only, reconciliation only")]
        PBI["Power BI dashboard<br/>unchanged, uses its own exported CSVs"]
    end

    subgraph CLOUD["Verified cloud integrations (separate from the pipeline)"]
        direction TB
        AZ[("Azure Blob Storage<br/>o2cleakagestorage26 / o2c-raw-data<br/>3 raw CSV copies, SHA-256 verified")]
        ATLAS[("MongoDB Atlas M0, Frankfurt<br/>database o2c_db<br/>collection ecb_exchange_rates")]
        ECB["ECB Data API<br/>public, no key"]
    end

    subgraph LOCAL["Local pipeline (DuckDB, run by one command)"]
        direction TB
        LDOC[("Local document store<br/>ecb_fx_api JSON documents")]
        BR["Bronze<br/>raw tables + lineage"]
        DQ["Data Quality<br/>15 rules, quarantine"]
        SI["Silver<br/>cleaned, typed"]
        GO["Gold<br/>dimensions, facts, KPI marts"]
        BR --> DQ --> SI --> GO
    end

    CSV ==>|"read by Bronze"| BR
    ECB -->|"fetched by Stage 2 ingestion"| LDOC
    LDOC ==>|"read by Bronze (fx_api)"| BR
    SQLITE -.->|"read-only comparison"| GO

    CSV -.->|"upload command: copy + verify"| AZ
    ECB -.->|"demo command: one response"| ATLAS

    GO -. "KPIs match the original marts<br/>(no automatic export)" .-> PBI
```

**How to read it**

- Thick solid arrows are the live pipeline path. Dashed arrows are separate, manually started commands.
- **Azure and Atlas have no arrow into Bronze.** Bronze reads only the local CSV files and the local document store. The cloud copies are verified archives and a verified document-store demonstration. Reading Bronze input from the cloud has not been built.
- The legacy SQLite database is used only to prove that Gold equals the original results (read-only).
- Gold does not write to Power BI. The dashboard is the original one, built earlier from exported CSVs.

## 2. Components

| Component | Code | Role |
|---|---|---|
| Settings | `config/settings.py`, `.env` | One place for all settings; paths cannot leave `extension/` |
| Business rules | `config/business_rules.yaml` | Snapshot date, cost of capital, regions, currencies, payment terms (copied from the original project) |
| DQ rules | `config/dq_rules.yaml` | The 15 data-quality rules |
| Read-only legacy access | `common/legacy_readonly.py` | The only way the extension opens the original SQLite database (`mode=ro`) |
| Blob store interface | `storage/base.py`, `local_fs.py`, `azure_blob.py` | Same behaviour for a local folder and for Azure |
| Azure commands | `storage/azure_check.py`, `azure_upload.py`, `azure_verify.py` | Connection test, raw upload, cloud verification |
| Document store interface | `docstore/base.py`, `local_json.py`, `mongo.py` | Same behaviour for local JSON files and MongoDB |
| Atlas command | `docstore/atlas_check.py` | Connection test |
| ECB integration | `ingestion/ecb_api.py`, `fx_ingest.py`, `fx_compare.py`, `ecb_atlas_demo.py` | Fetch, validate and store ECB responses |
| Pipeline stages | `bronze/`, `quality/`, `silver/`, `gold/` | Each has `run.py` (command) and verification code |
| Pipeline runner | `run_pipeline.py` | Runs the four stages in order, then checks the KPIs |

## 3. Data flows

**A. Pipeline (local, repeatable).** CSV files and the local ECB documents are loaded into DuckDB Bronze unchanged. The 15 DQ rules copy failing records to quarantine. Silver is built from the records that passed. Gold rebuilds the original star schema and KPI marts from Silver. Everything lives in `lakehouse/o2c_extension.duckdb`.

**B. Raw files to Azure (manual, verified).** The upload command reads the three CSV files, computes SHA-256, uploads them to the private container `o2c-raw-data` and downloads them again to compare. It never overwrites a different blob. A manifest records the result and a separate verification command re-checks the container.

**C. ECB to Atlas (manual demonstration).** One small ECB response (USD and GBP, last 7 days) is validated with the existing parser, stored as one document in `o2c_db.ecb_exchange_rates` and read back for comparison.

**D. ECB to the local document store (Stage 2 ingestion).** The earlier ECB ingestion stores the full-range response (6,408 observations, 8 currencies) in the local document store. That is the ECB data the pipeline's `fx_api` Bronze table reads. It matched the CSV rates exactly. Gold still uses the CSV rates by default (`FX_SOURCE=csv`).

## 4. Design choices

- **Local first.** Default settings run everything on one machine with no accounts or keys.
- **Read-only legacy.** Original files are only read, and tests compare checksums before and after.
- **Never overwrite.** Blob and document writes are insert-only; conflicts are reported.
- **Same results as the original.** The only intended difference to the original numbers is the removal of 6,279 duplicate events, which changes two event-count columns and nothing else ([08_data_quality_and_validation.md](08_data_quality_and_validation.md)).
