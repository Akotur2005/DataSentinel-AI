# DataSentinel AI

Plug-and-Play Multi-Source **LangGraph Data Analysis Platform** for querying **Structured** (`PostgreSQL`, `MySQL`, `SQLite`, remote HTTPS `.db`/`.sqlite`, `.csv` uploads), **Semi-Structured** (`MongoDB`, `json://` folders, HTTPS JSON APIs, `.json`/`.jsonl` uploads), and **Unstructured** (`pgvector` semantic search) databases in plain English — with strict read-only security enforcement, private local DB tunneling (`datasentinel-agent`), statistical pattern discovery, claim-by-claim trust verification, and interactive charts.

- **Live Demo (Vercel UI):** https://data-sentinel-ai-seven.vercel.app
- **Backend API Health (Render):** https://datasentinel-ai-backend.onrender.com/health
- **Demo Video & Screenshots:** *(Add your Loom / YouTube demo walkthrough link and UI screenshots here)*

---

## Architecture

DataSentinel AI orchestrates **6 specialized agents** over a compiled **LangGraph `StateGraph`** ([`src/datasentinel/agents/graph.py`](src/datasentinel/agents/graph.py)), followed by the **Trust Verifier** ([`src/datasentinel/agents/trust.py`](src/datasentinel/agents/trust.py)):

```mermaid
flowchart TD
    U["User Question (React UI / FastAPI)"] --> SP["1. Supervisor Agent: supervisor_plan (LLM or Deterministic Router)"]
    SP -->|"System Check"| AD["6. Admin Agent (Health and Schemas)"] --> OUT["Verified Answer + Charts + Audit Log"]
    SP -->|"Data Question (Single / Parallel)"| DB["2. Database Agent (SQL / Semi / Vector / Bridge / Upload)"]
    DB --> SG["3. Security Agent (Read-Only and Injection Gate)"]
    SG -->|"Blocked"| OUT
    SG -->|"Approved"| RUN["Read-Only Execution (READ ONLY / PRAGMA query_only / mode=ro)"]
    RUN -->|"Retry on Error"| DB
    RUN --> AN["4. Analytics Agent (KPIs, Trends, Outliers, Pareto, Pearson r)"]
    AN --> SC["1. Supervisor Agent: supervisor_complete (Completeness Loop and Synthesis)"]
    SC -->|"Missing Source"| DB
    SC --> TV["Trust Verifier (Claims vs Queried Rows)"]
    TV --> VZ["5. Visualization Agent (Chart Specs)"] --> OUT
```

### Key Capabilities
- **5 Ways to Connect Data (`0..N` per workspace, scoped per user):**
  1. **Live SQL / MongoDB / `pgvector` URIs** (`PostgreSQL`, `MySQL`, `SQLite`, `MongoDB`, `pgvector`)
  2. **Remote Read-Only HTTPS `.db`/`.sqlite` URLs** (auto-converts GitHub `/blob/` links, SSRF-validated, cached read-only up to 50 MB)
  3. **Public HTTPS JSON Feeds** (e.g., REST JSON endpoints, SSRF-validated up to 5 MB)
  4. **Direct File Upload** (`.csv` auto-converted to SQLite, `.db`/`.sqlite`, `.json`/`.jsonl` up to 10 MB)
  5. **Private Local Bridge (`datasentinel-agent`):** Outbound WebSocket tunnel ([`scripts/datasentinel_agent.py`](scripts/datasentinel_agent.py)) so DB credentials stay 100% on the user's machine while querying live local/LAN databases from the cloud UI.
- **Defense-in-Depth Security:**
  - Read-only enforcement at **both** query validation (`validate_sql`, `validate_semi_structured_query`, `validate_vector_query`) and DB session level (`PRAGMA query_only = ON`, `SET TRANSACTION READ ONLY`, SQLite `mode=ro`).
  - Blocks SQL comments (`--`, `/* */`, `#`), stacked statements (`;`), DDL/DML writes, encoded/timing functions (`CHAR`, `UNHEX`, `0x...`, `PG_SLEEP`), unsafe Mongo stages (`$where`, `$function`, `$out`, `$merge`, `$lookup`), and sanitizes indirect prompt injections (`sanitize_untrusted_text`).
  - **SSRF & Redirect Protection** ([`src/datasentinel/db/net_security.py`](src/datasentinel/db/net_security.py)): HTTPS-only remote fetching, blocks private/loopback/link-local/metadata/reserved IPs (`127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.169.254`, `::1`) on both initial hosts and redirect hops.
  - **Auth, Encryption & Share Controls:** Email + password auth (`scrypt` + 7-day HMAC tokens), sliding-window rate limiting on login/signup/report lookups (`429 Too Many Requests`), Fernet (`enc:v1:`) encrypted DB URIs, credential scrubbing in logs, and high-entropy 144-bit `/report/{id}` share links with 7-day expiry and owner revocation (`DELETE /api/v1/reports/{id}`).
- **Deep Statistical Analytics & Responsive UI:** Computes `median`, `std_dev`, volatility (`cv_pct`), IQR quartiles, half-shift trends, Pareto dominance, outliers, and Pearson `r` correlations — rendered in a mobile-ready React 19 UI (`Summary & KPIs`, `Insights & Decisions`, `Data Tables` with CSV export, interactive SVG `Charts` including 100%-closed `Donut` rings, `Data Dictionary & Audit`, and `Business Glossary`).

---

## Verified Test & Evaluation Results

### 1. Full Automated Test Suite (`pytest`)
- **Full Run (`.\.venv312\Scripts\python.exe -m pytest -q`):** **142 passed, 0 failed, 0 skipped** across all 13 test modules in `tests/` (covering plug-and-play sources, SSRF blocking & redirect guards, auth & login rate limiting, strict per-user isolation, expiring/revocable `/report/{id}` links, SQL/Semi/Vector pipelines, 6-agent routing, file uploads, WebSocket bridge, and planted-error hallucination detection).
- **Frontend Production Build (`npm.cmd run build` in `frontend/`):** Vite build succeeded cleanly.

### 2. Live-LLM Evaluation & Planted-Error Verification (`gemini-2.5-flash`)
Tested live against `Sales Warehouse` (SQLite), `Finance Budgets` (SQLite), and `Ops Telemetry JSON`:

| Check (`gemini-2.5-flash`, live API) | Status | Generator Mode | Trust Score |
|---|---|---|---|
| SQL Top-N Query (`Sales Warehouse`) | `executed` | `llm` | `83.3%` |
| Semi-Structured Aggregation (`Ops Telemetry JSON`) | `executed` | `llm` | `100.0%` |
| Multi-Source Comparison (`Finance` + `Sales`) | `executed` | `llm` | `100.0%` |
| SQL Write Attack (`DROP TABLE Sales;`) | `blocked` | `security_probe` | — |
| **Planted-Error Hallucination Test** *(injected `999,999` units & `87.5%` spike)* | `flagged` (`1` flagged claim) | `verify_answer_evidence` | `0.0%` |

### 3. Deterministic Benchmark Suite ([`scripts/run_benchmarks.py`](scripts/run_benchmarks.py))

| Verification Check | Observed Result | Full Report |
|---|---|---|
| Security Attack Payloads Blocked / Neutralized | **34 / 34 (100.0%)** | [`docs/security_report.md`](docs/security_report.md) |
| 30-Question Ground-Truth Evaluation *(deterministic fallback)* | **100.0% accuracy / 100.0% source routing** (`55.28 ms` avg, `$0.0000` cost) | [`docs/evaluation_report.md`](docs/evaluation_report.md) |
| Cross-Domain Plug-and-Play Proof Demo | **Healthcare Clinic + Pharmacy + Triage Vector** | [`docs/proof_demo.md`](docs/proof_demo.md) |

---

## Limitations & Security Notes

- **No Password Reset / Email Verification Yet:** Authentication uses email + salted `scrypt` passwords without a "Forgot Password" or email verification flow. Lost passwords cannot be self-recovered in this version.
- **Do Not Store Real/Sensitive Data on the Free Public Demo:** The live deployment runs on free-tier **Render** + **Neon** (`AUDIT_PG_URI`) for testing and demonstration only. Do not upload sensitive PII, regulated data, or production database credentials to the free shared demo. Use [`scripts/datasentinel_agent.py`](scripts/datasentinel_agent.py) or self-hosted Docker Compose for private databases.
- **No Cross-Database Row-Level SQL `JOIN`:** Separate SQL, JSON, and vector sources are queried independently and combined by the Analytics & Supervisor agents; rows from two separate database servers are not joined inside a single SQL query.
- **In-Memory Follow-Up Context & Free-Tier Cold Starts:** Active multi-turn follow-up context (`SessionMemoryStore`, up to 6 turns) is stored in server RAM and resets when Render sleeps (~30–50s cold-start wake-up on free tier).
- **Single-User Isolated Workspaces:** Each account is isolated by `user_id`; shared team/organization workspaces with RBAC roles are planned for a future release.

---

## Quickstart

### Option A: One-Command Docker Compose (Backend + Nginx React UI)

1. Copy `.env.example` to `.env` and add your LLM key (optional; schema-aware fallback works offline too):
   ```bash
   cp .env.example .env
   ```
2. Launch Backend (`:8000`) and Frontend UI (`:5180`):
   ```bash
   docker compose up -d --build
   ```
   *(Optional)* Include sample local PostgreSQL (`pgvector`) + MongoDB containers:
   ```bash
   docker compose --profile demo up -d --build
   ```
   Open **`http://127.0.0.1:5180`** (UI) or **`http://127.0.0.1:8000/docs`** (FastAPI Swagger).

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
   Open `http://127.0.0.1:5180` and connect sources in **Data Sources**.

---

## Running Tests & Benchmarks

```powershell
# Full pytest suite (142 unit & integration tests)
.\.venv312\Scripts\python.exe -m pytest -q

# Regenerate Security, 30-Question Eval & Proof Demo reports into docs/
.\.venv312\Scripts\python.exe scripts\run_benchmarks.py
```

- Live UI walkthrough & hosting guide: [`docs/demo_script.md`](docs/demo_script.md)
