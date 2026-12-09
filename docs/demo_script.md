# DataSentinel AI — 2–3 Minute Demo & Deployment Guide

## 1. 2–3 Minute Video Walkthrough Script

### 0:00–0:30 — Problem & Architecture
- Show the **DataSentinel AI** dashboard (`http://127.0.0.1:5173`).
- Explain the goal: query **Structured SQL** (PostgreSQL / MySQL / SQLite), **Semi-Structured** (MongoDB / JSON), and **Unstructured** (`pgvector` semantic docs) safely from one interface using a **6-agent LangGraph workflow** with zero hardcoded table schemas.

### 0:30–1:05 — Plug-and-Play Runtime Connection
- Open **Connect Sources** -> **`+ Add Database`**.
- Connect any SQL database (e.g., Sales SQLite or PostgreSQL), a JSON/MongoDB source, and a `pgvector` store.
- Point out dynamic schema discovery in **Data Explorer & Schema** and mention that stored URIs are encrypted at rest (`Fernet enc:v1:`) in `data/audit_logs.db`.

### 1:05–1:40 — Security Gate Live Defense
- Run a destructive probe in **Ask Multi-Agent**: `DROP TABLE orders;` or `SELECT * FROM sqlite_master;`.
- Show immediate `blocked` status from the **Security Agent**, then switch to **Cited Sources & Audit Logs** to inspect the logged block reason and audit metrics.

### 1:40–2:30 — Agentic Check-and-Loop + Deep Pattern Analysis
- Run a cross-source question (e.g., `Compare metrics overall across all sources` or an ambiguous prompt with an LLM configured).
- Show the **Agent Trace** pills (`Supervisor: plan_route`, `Database`, `Security`, `Analytics: compute_kpis_and_patterns`, `Supervisor: completeness_loop / verify_completeness`, `Visualization`).
- Open the **`Deep Analysis & Patterns`** sub-tab to highlight **Trend**, **Pareto Concentration**, **Z-score/IQR Outliers**, **Pearson Correlations**, and **Data Quality Completeness**, followed by the **`Charts`** sub-tab with interactive Plotly charts and CSV export.

---

## 2. Optional Hosted Demo Deployment

1. **Single-Host / VM (Recommended):**
   ```bash
   cp .env.example .env
   # Set LLM_PROVIDER, GEMINI_API_KEY / OPENAI_API_KEY, and DATASENTINEL_SECRET_KEY
   docker compose --profile demo up -d --build
   ```
2. **Managed Container Platforms (Render / Railway / Fly.io):**
   - Deploy `Dockerfile` as the **Backend** web service (`port 8000`, persistent disk mounted to `/app/data` for `audit_logs.db`).
   - Deploy `frontend/Dockerfile` as the **Frontend** Nginx service (update `proxy_pass` in `frontend/nginx.conf` or set `VITE_API_BASE_URL` at build time if hosting frontend and backend on separate hostnames).
