# DataSentinel AI — Live Walkthrough & Deployment Guide

## 1. Interactive UI Walkthrough

1. **Connect Databases (`Connect Sources` -> `+ Add Database`)**
   - Connect any Structured SQL database (`PostgreSQL`, `MySQL`, `SQLite`), Semi-Structured source (`MongoDB` / `json://`), and `pgvector` store.
   - Verify connectivity with **Test Connection**; saved URIs are encrypted at rest (`Fernet enc:v1:`) inside `data/audit_logs.db`.
2. **Browse Live Data & Schemas (`Data Explorer` & `Schema & Logs`)**
   - Inspect auto-discovered tables, columns, relationships, and nested MongoDB/JSON fields without writing code.
3. **Security Gate Verification (`Ask Multi-Agent`)**
   - Test a destructive probe such as `DROP TABLE orders;` or `SELECT * FROM sqlite_master;` to see it blocked before execution and recorded in **Local Audit Logs**.
4. **Cross-Source Analysis & Deep Patterns (`Ask Multi-Agent`)**
   - Ask plain-English questions across all enabled databases to view the **Plain-English Answer**, KPI cards, **`Deep Analysis & Patterns`** (trends, outliers, Pareto concentration, Pearson `r` correlations, completeness), **`Charts`**, and CSV export.

---

## 2. Optional Hosted Deployment

1. **Single-Host / VM (Recommended):**
   ```bash
   cp .env.example .env
   # Set LLM_PROVIDER, GEMINI_API_KEY / OPENAI_API_KEY, and DATASENTINEL_SECRET_KEY
   docker compose --profile demo up -d --build
   ```
2. **Managed Container Platforms (Render / Railway / Fly.io):**
   - Deploy `Dockerfile` as the **Backend** web service (`port 8000`, persistent disk mounted to `/app/data` for `audit_logs.db`).
   - Deploy `frontend/Dockerfile` as the **Frontend** Nginx service (update `proxy_pass` in `frontend/nginx.conf` or set `VITE_API_BASE_URL` at build time if hosting frontend and backend on separate hostnames).
