# Order-to-Cash (O2C) Leakage Detection

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-original%20model-003B57?logo=sqlite&logoColor=white)
![Power BI](https://img.shields.io/badge/Power%20BI-dashboard-F2C811?logo=powerbi&logoColor=black)
![DuckDB](https://img.shields.io/badge/DuckDB-extension%20pipeline-FFF000?logo=duckdb&logoColor=black)
![Pytest](https://img.shields.io/badge/Pytest-581%20passed-0A9EDC?logo=pytest&logoColor=white)
![Azure Blob Storage](https://img.shields.io/badge/Azure%20Blob%20Storage-verified%20integration-0078D4?logo=microsoftazure&logoColor=white)
![MongoDB Atlas](https://img.shields.io/badge/MongoDB%20Atlas-verified%20integration-47A248?logo=mongodb&logoColor=white)

**Author:** Manikanta Engalligi, MSc Computer Science (Big Data & Artificial Intelligence), SRH University

Where does cash get stuck between **order confirmation** and **cash collection**, who owns the fix, and how much cash is tied up?

This repository has two parts that work together:

1. **The original project** (`sql/`, `powerbi/`, `docs/`): a SQL model of a 900,113-event order-to-cash log, with a four-page Power BI dashboard and a decision brief.
2. **A data-engineering extension** (`extension/`): a tested, repeatable Bronze → Data Quality → Silver → Gold pipeline in DuckDB that rebuilds the same results, plus independently verified Azure Blob Storage and MongoDB Atlas integrations.

> **Important:** Azure Blob Storage and MongoDB Atlas are verified, *independent* integrations. They are **not** inputs to the DuckDB pipeline. The pipeline reads local files only. See [Architecture](#architecture-at-a-glance).

## Contents

- [A. Project overview](#a-project-overview)
- [B. Business problem and objectives](#b-business-problem-and-objectives)
- [C. Dataset description](#c-dataset-description)
- [D. Original project architecture](#d-original-project-architecture)
- [E. Data engineering extension](#e-data-engineering-extension)
- [F. Data quality and validation](#f-data-quality-and-validation)
- [G. Azure Blob Storage integration](#g-azure-blob-storage-integration)
- [H. MongoDB Atlas integration](#h-mongodb-atlas-integration)
- [I. Power BI dashboard](#i-power-bi-dashboard)
- [J. Business results and KPIs](#j-business-results-and-kpis)
- [K. Technology stack](#k-technology-stack)
- [L. Repository structure](#l-repository-structure)
- [M. Installation and execution](#m-installation-and-execution)
- [N. Limitations and future improvements](#n-limitations-and-future-improvements)
- [O. Author](#o-author)

---

## A. Project overview

**Order-to-Cash (O2C)** is the chain of steps from a customer order to the money arriving in the bank:

```text
Create Sales Order
        → Confirmed Delivery Date
                → Issue Goods
                        → Create Invoice
                                → Invoice Due Date
                                        → Clear Invoice (cash received)
```

The company only has the cash at the last step. Every day lost along the way is a day it waits for money it has already earned. This project calls that **cash leakage** and measures four kinds of it:

| # | Leakage category | What it means |
|---|---|---|
| 1 | **Billing lag** | Goods were issued, but the invoice is late or missing |
| 2 | **Dispute and rework** | Price or material changes and rejected orders slow payment |
| 3 | **Delivery and credit holds** | Delivery or billing blocks delay the order (most are operational, not credit failures) |
| 4 | **Collection lag** | The customer pays after the contractual payment term |

**Objective:** find where the delay sits, estimate the cash tied up, and link each problem to the business team that can fix it.

Celonis Academy supplied the *method* (case, activity, timestamp, variants); it is not a data source. The numbers come from the public QPR O2C sample logs and the European Central Bank (ECB) exchange rates, modelled in SQL and shown in Power BI.

## B. Business problem and objectives

A late invoice, a disputed price, a blocked delivery or a customer who pays after the due date all push the cash receipt later. Money that arrives later is money the company cannot use: it must borrow to cover the gap or forgo returns, and the effect compounds over tens of thousands of orders.

The project answers four practical questions:

| Question | How it is answered |
|---|---|
| Where is the delay? | Four leak flags per order from the event log |
| How much cash is tied up? | `order value × extra days / 365` per leak (estimated cash tied up) |
| What does the delay cost? | Interest at an assumed 6% annual cost of capital |
| Who owns it? | Each leak is mapped to a responsible team (AR Collections, AR Dispute Manager, Credit / Order Management, Billing) |

Full write-up and recommendations: [docs/08_executive_brief.md](docs/08_executive_brief.md) and [docs/O2C_Leakage_Brief.pdf](docs/O2C_Leakage_Brief.pdf).

## C. Dataset description

| File | Source | Purpose | Rows | Delimiter |
|---|---|---|---|---|
| `OTC_Events_900k.csv` | QPR ProcessAnalyzer sample event log | Process facts: one row per activity on a sales order | 900,113 | `;` |
| `OTC_Cases_92k.csv` | QPR ProcessAnalyzer sample case attributes | Order header: value, customer, country, sales org, payment term, delivery block | 91,746 | `;` |
| `eurofxref-hist.csv` | ECB historical reference rates (from the ECB ZIP) | Daily euro exchange rates, 43 columns (date + currencies) | 7,111 days | `,` |
| ECB historical exchange-rate API | ECB data API (`EXR` dataflow) | Used **only in the extension**, to fetch the same rates as JSON and compare them with the CSV | 6,408 observations (8 currencies) | JSON |

Important columns (full list in [docs/02_data_dictionary.md](docs/02_data_dictionary.md)):

| File | Key columns |
|---|---|
| Events | `Sales Order ID`, `Activity` (16 types), `Timestamp`, `Automation`, `CreatedBy` |
| Cases | `Sales Order ID`, `SO: Value`, `SO: Sales Org`, `SO: Customer`, `SO: Customer Country`, `SO: Customer Group`, `SO: Payment term`, `SO: Delivery Block`, `SO: Business Area`, plus KPI flags |
| ECB CSV | `Date` and one column per currency (units per EUR) |

Event date range: 2021-12-15 to 2024-10-28 (the snapshot date). 45 customer countries, 17 sales organisations.

**How the files connect**

```mermaid
flowchart LR
    E["Events<br/>OTC_Events_900k.csv"] -- "Sales Order ID<br/>(100% match, 91,746 orders)" --> C["Cases<br/>OTC_Cases_92k.csv"]
    C -- "sales org → currency,<br/>invoice or order date" --> F["ECB rates<br/>eurofxref-hist.csv<br/>(date + currency)"]
```

- **Join 1, `Sales Order ID`:** every event has a case and every case has events (91,746 of 91,746). This is the standard process-mining join of an event log to case attributes.
- **Join 2, date and currency:** the source files have **no currency column**. The sales organisation is mapped to an ISO currency; the order value is then converted to euro with the ECB rate for the invoice date (or the sales-order date when there is no invoice). Euro-area orders use a rate of 1.
- **Weekends and holidays:** the ECB publishes no rate on those days, so the **last available business-day rate on or before the date** is used. The original loader does this with a binary search over each currency's dated rates; the extension does the same with a DuckDB `ASOF` join.
- The raw source amount sums to €702.7m before conversion; the converted euro total is €652.9m.

## D. Original project architecture

```mermaid
flowchart LR
    A["Raw CSV files<br/>data/raw"] --> B["Python preparation<br/>sql/01_load_and_build.py"]
    B --> C[("SQLite<br/>data/clean/o2c_leakage.db")]
    C --> D["SQL analytical model<br/>02 star schema, 03 KPI marts,<br/>04 O2C timeline view"]
    D --> E["Power BI<br/>powerbi/O2C_Leakage.pbix"]
```

| Script | What it does |
|---|---|
| `sql/01_load_and_build.py` | Loads the three CSVs into SQLite, maps countries to regions and sales orgs to currencies, runs `02_build_star.sql`, applies the FX conversion (Python standard library only: `csv`, `sqlite3`) |
| `sql/02_build_star.sql` | Star schema and leak flags |
| `sql/03_metrics.sql` | DSO and cash marts |
| `sql/04_o2c_timeline.sql` | `vw_o2c_case_timeline`: one row per order with the O2C dates left to right |
| `sql/05_build_brief_pdf.py`, `sql/06_merge_portfolio_pdf.py` | Build the decision-brief PDF and merge the portfolio PDF (use ReportLab and PyMuPDF) |

**Model tables** (built by the SQL above):

| Type | Tables |
|---|---|
| Dimensions | `dim_activity`, `dim_calendar`, `dim_customer`, `dim_delivery_block`, `dim_fx_rate`, `dim_geography`, `dim_order_type`, `dim_payment_term`, `dim_product`, `dim_sales_org` |
| Facts | `fact_event` (one row per activity), `fact_order` (one row per order), `order_stage` |
| KPI marts | `mart_order_kpi`, `mart_leak_impact`, `mart_segment_region`, `mart_headline` |
| View | `vw_o2c_case_timeline` |

Design and formulas: [docs/03_star_schema.md](docs/03_star_schema.md), [docs/05_metrics.md](docs/05_metrics.md).

**The O2C timeline** is a view you can query directly:

```sql
SELECT
    sales_order_id,
    ts_create_sales_order,
    ts_confirmed_delivery,
    ts_issue_goods,
    ts_create_invoice,
    ts_invoice_due,
    ts_clear_invoice,
    days_goods_to_invoice,
    days_invoice_to_cash,
    days_confirm_to_cash
FROM vw_o2c_case_timeline
LIMIT 20;
```

Open `data/clean/o2c_leakage.db` in [DB Browser for SQLite](https://sqlitebrowser.org), choose **Execute SQL** and paste the query.

## E. Data engineering extension

The `extension/` folder rebuilds the same analysis as a small, repeatable data pipeline with automated checks. It sits next to the original project, reads the original files **read-only** and never changes them. Detailed documentation: [extension/docs/README.md](extension/docs/README.md).

### Architecture at a glance

```mermaid
flowchart TB
    subgraph SRC["Original project (read-only)"]
        CSV["data/raw CSV files"]
        SQLITE[("Original SQLite database<br/>comparison only")]
        PBI["Power BI dashboard"]
    end

    subgraph LOCAL["Local pipeline (DuckDB), run by one command"]
        direction LR
        LDOC[("Local ECB JSON<br/>documents")]
        BR["Bronze"] --> DQ["Data quality<br/>+ quarantine"] --> SI["Silver"] --> GO["Gold<br/>star schema + KPI marts"]
    end

    ECB["ECB data API<br/>(public, an input to the local pipeline)"]

    subgraph CLOUD["Independent, verified cloud integrations (not pipeline inputs)"]
        direction TB
        AZ[("Azure Blob Storage<br/>3 raw CSV copies")]
        ATLAS[("MongoDB Atlas<br/>1 ECB demo document")]
    end

    CSV ==>|"read by Bronze"| BR
    LDOC ==>|"read by Bronze"| BR
    ECB -->|"one-time local ingestion"| LDOC
    SQLITE -.->|"read-only reconciliation"| GO
    CSV -.->|"upload + verify command"| AZ
    ECB -.->|"demo command"| ATLAS
    GO -. "same KPIs as the original marts<br/>(no automatic export)" .-> PBI
```

Solid arrows are the pipeline path. Dashed arrows are separate, manually started commands. **There is no arrow from Azure or Atlas into Bronze, because none exists in the implementation.**

### Pipeline stages

| # | Stage | What it does | Command (`python -m ...`) |
|---|---|---|---|
| 1 | **Data ingestion** | Reads the CSV files; the ECB API responses are fetched once and stored as local JSON documents | `o2c_ext.ingestion.fx_ingest` (ECB, one time), part of Bronze (CSV) |
| 2 | **Bronze** | Loads raw data unchanged as text, with lineage columns (`_batch_id`, `_source_file`, `_row_number`, `_loaded_at`); an unchanged source is skipped on rerun | `o2c_ext.bronze.run --verify` |
| 3 | **Data quality validation** | 15 rules ([config/dq_rules.yaml](extension/config/dq_rules.yaml)) check events, cases and both FX sources | `o2c_ext.quality.run` |
| 4 | **Quarantine** | Records that fail a rule are copied to `quality.quarantine` with the rule and reason; Bronze is never altered | (part of stage 3) |
| 5 | **Silver** | Typed, conformed tables built from the records that passed | `o2c_ext.silver.run` |
| 6 | **Gold** | The original star schema and KPI marts, ported from the original SQL | `o2c_ext.gold.run` |
| 7 | **KPI validation and reconciliation** | Gold is compared column by column with the original SQLite marts; the runner then re-checks 17 KPI figures | (part of Gold) and `o2c_ext.run_pipeline` |

**Role of DuckDB:** all layers live in one local file, `extension/lakehouse/o2c_extension.duckdb`, as the schemas `bronze`, `quality`, `silver` and `gold`. This follows the Bronze / Silver / Gold (medallion) *pattern* of a lakehouse on a single machine. It is a learning and portfolio implementation, not a production lakehouse platform: there is no scheduler, no object-store table format and no multi-user serving layer.

Cloud-style storage is behind small adapter interfaces (blob store, document store), with local implementations as the default and Azure / MongoDB implementations available.

## F. Data quality and validation

Results below come from the generated reports in [`extension/reports/`](extension/reports/) and the latest test run.

| Measure | Result | Source |
|---|---|---|
| Bronze events loaded | 900,113 | `stage3_bronze_verification.md` |
| Exact duplicate events quarantined | 6,279 (all rule DQ03) | `stage4_data_quality.md` |
| Silver events | 893,834 | `stage5_silver_verification.md` |
| Cases | 91,746 | Bronze and Silver |
| Bronze checks | 20 of 20 passed | `stage3_bronze_verification.md` |
| Silver checks | 27 of 27 passed | `stage5_silver_verification.md` |
| Gold checks against the original SQLite project | 77 of 77 passed | `stage6_gold_reconciliation.md` |
| Selected KPI figures matching the original SQLite project | 17 of 17 | `stage7_final_validation.md`, pipeline final step |
| Automated tests | 581 passed, 0 failed | `pytest` |
| Pipeline | 5 of 5 steps passed end to end (Bronze, Data Quality, Silver, Gold, final KPI check) | `run_pipeline` |

**What quarantine means.** A record that fails a quality rule is *set aside*, not deleted. It is copied to a quarantine table together with the failed rule and the original values, and the raw Bronze data stays unchanged. The pipeline can therefore be audited: every record is either in Silver or in quarantine (Bronze events 900,113 = Silver 893,834 + quarantined 6,279).

**The 6,279 duplicates.** They are exact copies (same order, activity, timestamp, automation and user) of an earlier event. Removing them changes only `fact_event` (6,279 fewer rows) and two event-count columns (`invoice_event_count` by 135 across 81 orders, `rework_event_count` by 50 across 49 orders). **No KPI changes.**

**What "17 of 17" means.** It is a *reconciliation* check: 17 headline and leak figures computed by the new pipeline equal the figures from the original SQLite project. It is **not** a machine-learning accuracy score; this project trains no model.

Details: [extension/docs/08_data_quality_and_validation.md](extension/docs/08_data_quality_and_validation.md).

## G. Azure Blob Storage integration

Azure Blob Storage holds a verified cloud copy of the three raw CSV files.

| Item | Value |
|---|---|
| Storage account | `o2cleakagestorage26` (hierarchical namespace enabled) |
| Container | `o2c-raw-data` (private) |
| Files uploaded | `OTC_Events_900k.csv`, `OTC_Cases_92k.csv`, `eurofxref-hist.csv` |
| Authentication | Azure `DefaultAzureCredential` only (no account key, SAS token or connection string); role **Storage Blob Data Contributor** |
| Upload safety | Never overwrites a different blob; each upload is downloaded again and its size and SHA-256 compared |
| Verification | 14 of 14 checks passed: files present, sizes and SHA-256 match the manifest, no unexpected files; no file is downloaded |

- Upload record: [extension/reports/azure_upload_manifest.json](extension/reports/azure_upload_manifest.json)
- Verification report: [extension/reports/azure_storage_verification.md](extension/reports/azure_storage_verification.md)
- Code: `extension/src/o2c_ext/storage/` (`azure_check.py`, `azure_upload.py`, `azure_verify.py`, `azure_blob.py`)
- Guide: [extension/docs/03_azure_blob_storage.md](extension/docs/03_azure_blob_storage.md)

Azure Blob Storage was integrated and verified on its own. **It is not an input to the DuckDB pipeline**; Bronze reads the local `data/raw` files. The commands only run when `BLOB_BACKEND=azure` is set, and they need your own Azure account.

## H. MongoDB Atlas integration

MongoDB Atlas (M0 free cluster, Frankfurt) is a cloud document database used to store raw JSON.

| Item | Value |
|---|---|
| Database | `o2c_db` |
| Collection `connection_test` | Connection test: inserts one document, reads it back, deletes only that document |
| Collection `ecb_exchange_rates` | ECB demonstration: one real ECB API response (USD and GBP, last 7 days) stored with metadata |
| Verification | Insert-only with a unique id per run; the stored document is read back and compared, and the rates are re-parsed and checksummed |
| Credentials | `MONGODB_URI` in `extension/.env` only (Git-ignored); never printed or stored in reports |

- Code: `extension/src/o2c_ext/docstore/atlas_check.py`, `extension/src/o2c_ext/docstore/mongo.py`, `extension/src/o2c_ext/ingestion/ecb_atlas_demo.py`
- Guides: [extension/docs/04_mongodb_atlas.md](extension/docs/04_mongodb_atlas.md), [extension/docs/05_ecb_to_atlas_demo.md](extension/docs/05_ecb_to_atlas_demo.md)

The Atlas connection test and the ECB demonstration were run once against the real cluster; they printed their results to the console and wrote no report file. **MongoDB Atlas is not an input to the DuckDB pipeline.** The pipeline's own ECB JSON documents are stored in a local folder.

## I. Power BI dashboard

The report `O2C_Leakage.pbix` has four pages. The images below were taken from the project's own dashboard export ([docs/O2C_Leakage_Dashboard.pdf](docs/O2C_Leakage_Dashboard.pdf)); none were generated.

> The static exports for pages 2 and 3 were captured with slicers active, so their counts cover only that subset: **page 2 with the AMER region and External customer selected**, **page 3 with the APAC region selected**. Pages 1 and 4 are unfiltered. The Power BI file lets you clear or change the slicers to see the full data.

### 1. Executive Overview

![Executive Overview page](docs/powerbi/executive-overview.png)

*Headline KPIs, cash locked per leak, the owner of each leak and cash by region.*

Questions it answers: How much cash is tied up? Which leak is largest? Who owns it? Which region carries it?

### 2. O2C Process and Stage Times

![O2C Process and Stage Times page](docs/powerbi/process-analysis.png)

*Events per process stage, average days between stages, and the share of happy-path events (export with AMER and External customer selected).*

Questions it answers: Which stages create the most activity? How long do goods-to-invoice, invoice-to-cash and confirm-to-cash take? How many events are extra steps outside the happy path?

### 3. Leakage Deep Dive

![Leakage Deep Dive page](docs/powerbi/leakage-analysis.png)

*Flag counts per leak, cash locked per leak, orders by delivery-block reason and collection cash by business area (export with the APAC region selected).*

Questions it answers: How many orders carry each leak flag? Which hold reasons exist? Which business areas hold the most collection cash?

### 4. Segment and Region

![Segment and Region page](docs/powerbi/segment-region.png)

*Collection cash by region and customer group, by business area and region, and the largest customers by order value.*

Questions it answers: Where does the leakage sit: which region, customer group, business area and customer?

### Download and open the report

The report file is in the repository: [powerbi/O2C_Leakage.pbix](powerbi/O2C_Leakage.pbix) (about 23 MB). Download it and open it in **Microsoft Power BI Desktop** (Windows) to explore it interactively. There is no published Power BI Service link, so the dashboard does not open in a browser.

If Power BI asks to refresh the CSV sources, point it at `powerbi/model/` (the model CSVs are not in Git; re-export them from SQLite). PDF versions: [Dashboard PDF](docs/O2C_Leakage_Dashboard.pdf), [Brief PDF](docs/O2C_Leakage_Brief.pdf), [Portfolio PDF](docs/O2C_Leakage_Portfolio.pdf).

## J. Business results and KPIs

All figures were reproduced by the extension pipeline and equal the original SQLite results.

| KPI | Value |
|---|---|
| Total orders | 91,746 |
| Total order value | €652,887,949.61 (about €652.89 million) |
| Orders with paid invoices | 66,106 |
| Actual weighted DSO | 44.14 days |
| Best-possible weighted DSO | 54.48 days |
| Cost-of-capital assumption | 6% per year |

| Leakage category | Orders flagged | Estimated cash tied up | Interest at 6% | Owner |
|---|---|---|---|---|
| Collection lag after terms | 56,046 | €96.88 million | €5.81 million | AR Collections Lead |
| Dispute / rework loops | 22,474 | €4.47 million | €0.27 million | AR Dispute Manager (Sales contributing) |
| Holds (delivery / credit-style) | 6,482 | €1.93 million | €0.12 million | Credit Manager / Order Management |
| Billing lag | 18,915 | €1.07 million | €0.06 million | Billing / Order-to-Invoice Lead |

**Combined figure.** Adding the four rows gives about **€104.35 million**, which is also the total the dashboard table shows. Treat it as an upper-bound sum of *flagged* amounts: one order can carry several flags, so the categories overlap and the sum is **not** unique cash. The scale is clear either way: collection lag is about 93% of it.

**Reading the figures**

- **DSO (Days Sales Outstanding)** is how many days it takes to get paid. Here it is measured from invoice date to the date the invoice is cleared, weighted by order value, for the 66,106 invoiced and cleared orders. Classic accounting DSO (receivables ÷ credit sales) is not used.
- **Best-possible DSO (54.48 days)** is the value-weighted *contractual payment term*: how many days customers are allowed to pay. It is a policy baseline, not a faster target and not a leak in itself. Actual DSO (44.14) is below it, so paid invoices are on average collected *earlier* than the contract allows. That average hides the leakage in the late, blocked and disputed orders, which is why cash is measured on those orders rather than on the company average.
- **Cost of capital (6%)** is an assumed yearly cost of tying money up. The interest column is `estimated cash tied up × 6%`.
- **Estimated cash tied up is not a permanent loss and not guaranteed recovery.** It is `order value × extra days / 365`, an estimate of how much money was delayed. Cutting collection lag to zero would release about €97 million of cash (about €5.8 million interest a year at 6%). That is a scenario, not a forecast.

Where it sits: EMEA, external customers and the Power Tools business area carry most of the collection cash (see page 4 of the dashboard and [docs/08_executive_brief.md](docs/08_executive_brief.md)).

## K. Technology stack

| Area | Technology | Responsibility |
|---|---|---|
| **Original project** | Python 3 (standard library `csv`, `sqlite3`) | Load CSVs, build the database, apply FX |
| | SQLite and SQL | Star schema, leak flags, KPI marts, O2C timeline view |
| | Power BI Desktop | Four-page dashboard |
| | ReportLab, PyMuPDF | Build the brief and dashboard PDFs |
| **Extension** | Python 3.12 | Pipeline code and command-line tools |
| | DuckDB | Bronze, quality, Silver and Gold layers |
| | PyYAML, python-dotenv, requests | Rule files, settings, ECB API client |
| | Pytest | 581 automated tests |
| **Cloud integrations** | Azure Blob Storage (`azure-storage-blob`, `azure-identity`) | Verified raw-file archive |
| | MongoDB Atlas (`pymongo`, `dnspython`) | Verified document store demonstration |
| | ECB data API | Euro exchange rates as JSON |

The extension's pinned dependencies are in [extension/requirements.txt](extension/requirements.txt).

## L. Repository structure

```text
O2C Leakage/
├── README.md                    this file
├── .gitignore
├── data/
│   ├── raw/                     CSVs you download (not in Git); _inspected_not_used/ holds rejected samples
│   └── clean/                   o2c_leakage.db, created by the SQL step (not in Git)
├── sql/
│   ├── 01_load_and_build.py     load CSVs, build SQLite, apply FX
│   ├── 02_build_star.sql        star schema and leak flags
│   ├── 03_metrics.sql           DSO and cash marts
│   ├── 04_o2c_timeline.sql      vw_o2c_case_timeline
│   ├── 05_build_brief_pdf.py    brief PDF
│   └── 06_merge_portfolio_pdf.py  portfolio PDF
├── powerbi/
│   ├── O2C_Leakage.pbix         the four-page report
│   └── model/                   model CSVs (not in Git)
├── docs/
│   ├── 01_data_lock.md … 08_executive_brief.md   method, dictionary, schema, metrics, brief
│   ├── O2C_Leakage_Brief.pdf, O2C_Leakage_Dashboard.pdf, O2C_Leakage_Portfolio.pdf
│   ├── dashboard_pages/         full-page screenshot used for PDF framing
│   └── powerbi/                 dashboard images used in this README
└── extension/                   data-engineering extension
    ├── README.md, requirements.txt, pytest.ini, .env.example
    ├── config/                  settings, business rules, data-quality rules
    ├── src/o2c_ext/             bronze, quality, silver, gold, storage, docstore, ingestion, run_pipeline.py
    ├── tests/                   581 tests (safety, unit, real-data integration)
    ├── reports/                 generated verification and reconciliation reports
    ├── docs/                    ten documents, 01 to 10, plus an index
    ├── lakehouse/               DuckDB file (not in Git)
    └── local_cloud/             local stand-ins for cloud storage (not in Git)
```

Full extension tree: [extension/docs/10_project_structure.md](extension/docs/10_project_structure.md).

| Document | Why it exists |
|---|---|
| [docs/01_data_lock.md](docs/01_data_lock.md) | Sources, size, merge keys |
| [docs/02_data_dictionary.md](docs/02_data_dictionary.md) | Every column |
| [docs/03_star_schema.md](docs/03_star_schema.md) | Facts and dimensions |
| [docs/05_metrics.md](docs/05_metrics.md) | DSO and cash formulas |
| [docs/08_executive_brief.md](docs/08_executive_brief.md) | Top leaks, owners, cash case |
| [extension/docs/README.md](extension/docs/README.md) | Index of the extension documentation |

## M. Installation and execution

### Prerequisites

- Python 3 (the extension was developed and tested with 3.12)
- [Power BI Desktop](https://apps.microsoft.com/detail/9ntxr16hnw1t) (Windows), to open the dashboard
- Optional: [DB Browser for SQLite](https://sqlitebrowser.org)
- PowerShell commands are shown; the code itself is plain Python

### 1. Clone

```powershell
git clone https://github.com/Manikanta679/o2c-leakage-detection.git
cd o2c-leakage-detection
```

### 2. Download the data into `data/raw/` (not in Git, too large)

| File | From |
|---|---|
| `OTC_Events_900k.csv` | [QPR sample event logs](https://files.qpr.com/releases/PASampleFiles/csv/OTC_Events_900k.csv) |
| `OTC_Cases_92k.csv` | [QPR case attributes](https://files.qpr.com/releases/PASampleFiles/csv/OTC_Cases_92k.csv) |
| `eurofxref-hist.csv` | Unzip [ECB eurofxref-hist.zip](https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip) |

The QPR files are listed on the [Sample Eventlog Files](https://wiki.onqpr.com/pa/index.php/Sample_Eventlog_Files) page.

### 3. Run the original project

`sql/01_load_and_build.py` contains a fixed folder path in its `ROOT` setting (line 17). **Change it to the folder of your clone before running.**

```powershell
python sql/01_load_and_build.py
```

Then open `data/clean/o2c_leakage.db` in DB Browser and run `sql/03_metrics.sql` and `sql/04_o2c_timeline.sql`. If you re-run the loader, run those two files again. Finally open `powerbi/O2C_Leakage.pbix` in Power BI Desktop.

### 4. Run the extension pipeline (local, no cloud account needed)

The extension compares its results with the database from step 3 and reads the same CSVs, so complete steps 2 and 3 first.

```powershell
cd extension
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env
$env:PYTHONPATH = "src;."
```

The pipeline's Bronze step also reads ECB API documents from a local folder. Create them once (this calls the public ECB API and writes only inside `extension/`):

```powershell
.\.venv\Scripts\python -m o2c_ext.ingestion.fx_ingest --no-blob
```

Then run everything with one command:

```powershell
.\.venv\Scripts\python -m o2c_ext.run_pipeline
```

It prints `PIPELINE COMPLETE` when all five steps pass, and stops at the first failing step. It is safe to rerun: unchanged sources are skipped and no duplicates are created. Keep `BLOB_BACKEND=local_fs` and `DOCSTORE_BACKEND=local_json` in `.env` (the defaults in `.env.example`).

### 5. Run the tests

```powershell
.\.venv\Scripts\python -m pytest -q
```

The real-data integration tests are skipped automatically when the CSVs or the original database are missing.

### 6. Where the reports are

| Output | Location |
|---|---|
| Stage verification and reconciliation reports | `extension/reports/stage*.md` |
| Azure upload record and verification | `extension/reports/azure_upload_manifest.json`, `extension/reports/azure_storage_verification.md` |
| DuckDB database | `extension/lakehouse/o2c_extension.duckdb` (generated, not in Git) |

### What needs cloud credentials

| Component | Runs locally | Needs your own account |
|---|---|---|
| Original SQL model and Power BI | Yes | No |
| Extension pipeline and tests | Yes | No (the one-time ECB fetch needs internet only) |
| Azure commands (`azure_check`, `azure_upload`, `azure_verify`) | No | Azure storage account and sign-in |
| Atlas commands (`atlas_check`, `ecb_atlas_demo`) | No | MongoDB Atlas cluster and `MONGODB_URI` in `.env` |

Setup, commands and safety notes for the cloud parts: [Azure guide](extension/docs/03_azure_blob_storage.md), [Atlas guide](extension/docs/04_mongodb_atlas.md), [configuration and credential safety](extension/docs/06_configuration_and_security.md). `.env` holds secrets and is Git-ignored; only `.env.example` (placeholders) is in the repository.

### How to read the result (one minute)

1. Company-average DSO (**44 days**) is better than the contractual terms (**54 days**). Do not stop there.
2. The cash is stuck in orders paid late or still open after terms (about €97 million).
3. Owners: AR Collections first, then disputes (Sales and AR), then operational holds.
4. Cut: EMEA, external customers, Power Tools.

## N. Limitations and future improvements

**Limitations**

- The main pipeline runs **locally** in DuckDB on one machine, with no scheduler.
- **Azure and MongoDB integrations are independent demonstrations**, not pipeline inputs. Bronze reads local files, and the Atlas and Azure runs were single interactive verifications.
- Cash impact is an **estimate** (`value × extra days / 365`); the four leak figures overlap and the 6% cost of capital is an assumption.
- The project is **historical analysis and business intelligence**. It does not predict future payments.
- The data is a public sample O2C log, not a live SAP extract. `SO: Value` has no currency in the source, so the sales org is mapped to a currency before ECB conversion.
- The pipeline's duplicate removal makes `fact_event` and two count columns differ from the original and from the existing Power BI file (no KPI differs).
- The Power BI dashboard still uses its own exported CSVs; the pipeline does not write to it.
- The Azure verification trusts the checksum stored with each blob; the content was proven once, at upload.

Full list: [extension/docs/09_testing_and_limitations.md](extension/docs/09_testing_and_limitations.md).

**Possible future work**

- Read Bronze input directly from Azure Blob Storage and Atlas.
- Scheduled, automated data refresh.
- Predictive late-payment modelling on top of the Gold tables.
- Better monitoring, alerting and reporting.
- Publish the report to the Power BI Service for browser access.

## O. Author

**Manikanta Engalligi**
MSc Computer Science – Big Data & Artificial Intelligence
SRH University
GitHub: [https://github.com/Manikanta679](https://github.com/Manikanta679)

---

Analysis and documentation: Manikanta Engalligi. Raw logs: QPR ProcessAnalyzer samples. FX: European Central Bank.
