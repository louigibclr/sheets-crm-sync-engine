# Sheets CRM Sync Engine

High-throughput Python ETL & CRM synchronization engine built for **large spreadsheet portfolios (1,000+ rows)**—combining pre-batch integrity auditing, a **100% Python stdlib** concurrent Keep-Alive API worker, deterministic precedence classification, and formula-driven Excel/Google Sheets output.

---

## Pipeline Architecture

```mermaid
flowchart LR
    A[Raw Portfolio Rows] --> B[Pre-Batch Auditor: Mod-97, Duplicates & Shield]
    B -->|Terminal Statuses Protected| C[Keep Unchanged in CRM]
    B -->|Eligible Queue| D[Stdlib ThreadPool + HTTPS Keep-Alive]
    D -->|Atomic .tmp Checkpoint| E[Precedence Classifier & Quality Gate]
    E -->|Strict Vocabulary Check| F[CRM_Synced_Portfolio.xlsx + Dashboard]
```

## Engineering Decisions for High-Volume Batches

* **Pre-Batch Integrity & Terminal Shielding:** Validates 20-digit identifiers via ISO 7064 Mod 97-10, flags duplicate IDs and date anomalies before querying APIs, and locks terminal statuses (`SETTLED`, `CANCELLED_OR_DECEASED`) while keeping `ACTIVE_AGREEMENT` rows monitored.
* **Stdlib Concurrent Worker (`concurrent_worker.py`):** Uses `ThreadPoolExecutor`, `threading.local()` `HTTPSConnection` Keep-Alive reuse, exponential backoff for transient errors (`429, 502, 503, 504`), JSON + SOAP MTOM `multipart/related` parsing, and atomic `.tmp` + `os.replace` checkpoints.
* **Deterministic Quality Gate:** Enforces `0` sync errors, 100% compliance with the strict status dropdown vocabulary, and explicit precedence rules that prevent false positives (such as separating address lookup filings from actual asset freeze orders).

---

## Quick Start (3 Commands)

```bash
# 1. Install the single Excel dependency (sync engine itself is pure stdlib)
pip install -r requirements.txt

# 2. Run the 120-record synthetic demo with 4 concurrent workers
python -m sheets_sync demo --records 120 --workers 4 --out ./demo_output

# 3. Run the unit & integration test suite
python -m unittest discover -s tests -v
```
