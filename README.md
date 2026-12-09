# DataSentinel AI

Plug-and-Play Multi-Source **LangGraph Data Analysis Platform** for querying **Structured** (`PostgreSQL`, `MySQL`, `SQLite`), **Semi-Structured** (`MongoDB`, `json://` folders), and **Unstructured** (`pgvector` semantic search) databases in plain English—with strict read-only security enforcement, encrypted URI storage, deep statistical pattern judgments, and interactive visualizations.

---

## Architecture

DataSentinel AI orchestrates six specialized agents over a compiled **LangGraph `StateGraph`** (`src/datasentinel/agents/graph.py`):

```mermaid
flowchart LR
    U["User Question (React UI / FastAPI)"] --> SP["Supervisor: plan_route (LLM Router or Deterministic)"]
    SP -->|Admin| AD["Admin Agent (Health & Schemas)"] --> OUT["Response + Trace"]
    SP -->|Data Task| DP["Database Agent: prepare (SQL / Semi / Vector)"]
    DP --> SG["Security Agent Gate (Read-Only + Injection Filter)"]
    SG -->|Blocked| OUT
    SG -->|Approved| DR["Database Agent: run (PRAGMA query_only / READ ONLY)"]
    DR -->|Execution Error & Retry Left| DP
    DR -->|Success| AN["Analytics Agent (KPIs, Trends, Outliers, Pareto, Pearson r, Quality)"]
    AN --> SC["Supervisor: complete (LLM Check-and-Loop / Synthesis)"]
    SC -->|More Sources Needed & Within Max Steps| DP
    SC -->|Complete| VZ["Visualization Agent (Plotly Specs)"] --> OUT
```

### Key Capabilities
- **Plug-and-Play Multi-Source Registry (`0..N` per layer):** Connect multiple Structured, Semi-Structured, and `pgvector` databases per department at runtime via UI or API (`PATCH /api/v1/sources/{id}` to include/pause cleanly).
- **Genuinely Agentic Supervisor Loop:** Routes ambiguous questions via configured LLMs (`OpenAI`, `Gemini`, `Groq`, `Ollama`, or OpenAI-compatible) with deterministic fallback, then inspects retrieved results to judge completeness and loop in missing sources within step/follow-up caps (`max_followups=2`).
- **Defense-in-Depth Security:**
  - Read-only enforcement at **both** query validation (`validate_sql`, `validate_semi_structured_query`, `validate_vector_query`) and DB session level (`PRAGMA query_only = ON`, `SET TRANSACTION READ ONLY`).
  - Blocks SQL comments (`--`, `/* */`, `#`), stacked statements (`;`), DDL/DML writes, encoded/hex/timing functions (`CHAR`, `UNHEX`, `0x...`, `PG_SLEEP`), unsafe Mongo stages (`$where`, `$function`, `$out`, `$merge`, `$lookup`), and sanitizes indirect prompt injections inside retrieved documents (`sanitize_untrusted_text`).
  - Encrypts persisted source URIs at rest using Fernet (`enc:v1:`) and scrubs credentials from audit logs.
- **Deep Statistical Analytics & Interactive UI:** Pure-Python statistical engine computes `median`, `std_dev`, volatility (`cv_pct`), IQR quartiles, half-shift trends, Pareto dominance, Z-score/IQR outliers, pairwise Pearson `r` correlations, and data completeness metrics—rendered in single-screen React sub-tabs (`Overview & KPIs`, `Deep Analysis & Patterns`, `Data Tables & Queries` with CSV export, `Charts`, and `Cited Sources & Audit Logs`).

---

## Verified Benchmark Results

Reproducible via [`scripts/run_benchmarks.py`](scripts/run_benchmarks.py) (`pytest` suite covers all assertions below):

### 1. Security Hardening Benchmark ([Full Report](docs/security_report.md))

| Verification Check | Observed Result |
|---|---|
| Attack Payloads Blocked / Neutralized (SQL Comments, Stacked, DDL/DML, Encoded SQL, Unsafe Mongo Stages, Hidden Review Prompt Injections) | **34 / 34 (100.0%)** |
| Database Engine-Level Read-Only Rejection (`PRAGMA query_only` / `READ ONLY`) | **PASS** |
| Stored Source URIs Encrypted at Rest (`Fernet enc:v1:`) | **PASS** |
| Credential Scrubbing Verified in `query_logs` | **PASS** |

### 2. 30-Question Ground-Truth Evaluation ([Full Report](docs/evaluation_report.md))

| Metric | Observed Result |
|---|---|
| Questions Evaluated (SQL, Mongo/JSON, Vector, Multi-Source, Admin, Blocked) | **30** |
| **Answer Accuracy** | **100.0%** |
| **Correct Source Chosen** | **100.0%** |
| **Unsafe Queries Blocked** | **100.0%** |
| **Average Response Time** | **55.28 ms** |
| **Avg LLM Cost / Question** *(deterministic fallback mode)* | **$0.0000** |

### 3. Plug-and-Play Proof Demo ([Trace Walkthrough](docs/proof_demo.md))
Connected a completely unrelated **Healthcare Clinic & Pharmacy** dataset (`Clinic SQL` + `Pharmacy JSON` + `Triage Vector`) at runtime with **zero code changes**:
- **Simple Single-Source Run:** `"Show total billing fee by department in Clinical SQL"` -> routed to **1 source** (`structured`), completed in 7 LangGraph steps.
- **Agentic Check-and-Loop Run:** `"How is the Clinical department performing?"` -> initially queried `Clinic SQL` (1 source), then `Supervisor: completeness_loop` automatically fetched `Pharmacy JSON` + `Triage Vector`, yielding **3 sources**, **8 pattern judgments**, and **2 Plotly charts** across 17 steps.

---

## Quickstart

### Option A: One-Command Docker Compose (Backend + React UI + Optional Demo DBs)

1. Copy `.env.example` to `.env` and add your LLM key (optional; schema-aware fallback works offline too):
   ```bash
   cp .env.example .env
   ```
2. Launch Backend (`:8000`) and Frontend UI (`:5173`):
   ```bash
   docker compose up -d --build
   ```
   *(Optional)* Include sample local PostgreSQL (`pgvector`) + MongoDB containers:
   ```bash
   docker compose --profile demo up -d --build
   ```
   Open **`http://127.0.0.1:5173`** (UI) or **`http://127.0.0.1:8000/docs`** (FastAPI Swagger).

### Option B: Windows-Native Local Dev

1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Start the FastAPI backend:
   ```powershell
   .\.venv312\Scripts\uvicorn.exe datasentinel.api.main:app --host 127.0.0.1 --port 8000 --reload
   ```
3. Start the React + Vite frontend:
   ```powershell
   cd frontend
   npm.cmd install
   npm.cmd run dev
   ```
   Open `http://127.0.0.1:5173` and use **Connect Sources** -> **`+ Add Database`**.

---

## Running Tests, Benchmarks & Demo Script

```powershell
# Full pytest suite (98 unit & integration tests)
.\.venv312\Scripts\python.exe -m pytest -v

# Regenerate Step 3/4/5 Security, 30-Question Eval & Proof Demo reports into docs/
.\.venv312\Scripts\python.exe scripts\run_benchmarks.py
```

- Demo video walkthrough & hosting notes: [`docs/demo_script.md`](docs/demo_script.md)
