"""Seed 7 interconnected local databases across Finance, HR, Operations, and Support.

Produces:
- 4 Structured SQLite DBs in data/
- 2 Semi-Structured JSON document folders in data/
- 1 Unstructured pgvector table ('enterprise_incidents_embeddings') when Postgres is configured
"""

import json
import os
import sqlite3
from pathlib import Path


def _write_sqlite(db_path: Path, ddl: str, batches: list[tuple[str, list[tuple]]]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    with sqlite3.connect(db_path) as conn:
        conn.executescript(ddl)
        for sql_stmt, rows in batches:
            conn.executemany(sql_stmt, rows)
        conn.commit()


def seed_finance_db(path: Path) -> None:
    ddl = """
    CREATE TABLE budgets (
        project_id TEXT PRIMARY KEY,
        project_name TEXT NOT NULL,
        owner_dept TEXT NOT NULL,
        allocated_usd REAL NOT NULL
    );
    CREATE TABLE expenses (
        expense_id INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES budgets(project_id),
        month TEXT NOT NULL,
        category TEXT NOT NULL,
        spend_usd REAL NOT NULL,
        sla_penalty_usd REAL NOT NULL DEFAULT 0.0
    );
    """
    budgets = [
        ("PRJ-101", "Core Billing API", "Finance", 45000.0),
        ("PRJ-102", "Cloud Infra Migration", "Operations", 80000.0),
        ("PRJ-103", "Helpdesk AI Rollout", "Support", 38000.0),
        ("PRJ-104", "Holiday Freight Hub", "Operations", 62000.0),
        ("PRJ-105", "Payroll Automation", "HR", 32000.0),
    ]
    expenses = [
        (1, "PRJ-101", "2025-10", "Infrastructure", 12400.0, 0.0),
        (2, "PRJ-102", "2025-10", "Cloud Compute", 26800.0, 1200.0),
        (3, "PRJ-104", "2025-10", "Freight Logistics", 18500.0, 500.0),
        (4, "PRJ-103", "2025-11", "Support Tooling", 13900.0, 400.0),
        (5, "PRJ-102", "2025-11", "Cloud Compute", 34200.0, 2800.0),
        (6, "PRJ-104", "2025-11", "Freight Logistics", 29400.0, 3100.0),
        (7, "PRJ-105", "2025-11", "HR Systems", 10200.0, 0.0),
        (8, "PRJ-102", "2025-12", "Cloud Compute", 39800.0, 4500.0),
        (9, "PRJ-104", "2025-12", "Freight Logistics", 36100.0, 5200.0),
        (10, "PRJ-103", "2025-12", "Escalation Reserve", 17400.0, 1600.0),
    ]
    _write_sqlite(
        path,
        ddl,
        [
            ("INSERT INTO budgets VALUES (?, ?, ?, ?)", budgets),
            ("INSERT INTO expenses VALUES (?, ?, ?, ?, ?, ?)", expenses),
        ],
    )


def seed_hr_db(path: Path) -> None:
    ddl = """
    CREATE TABLE teams (
        team_id TEXT PRIMARY KEY,
        department TEXT NOT NULL,
        project_id TEXT NOT NULL,
        headcount INTEGER NOT NULL
    );
    CREATE TABLE overtime_logs (
        log_id INTEGER PRIMARY KEY,
        team_id TEXT NOT NULL REFERENCES teams(team_id),
        project_id TEXT NOT NULL,
        month TEXT NOT NULL,
        overtime_hours REAL NOT NULL,
        overtime_cost_usd REAL NOT NULL
    );
    """
    teams = [
        ("TM-FIN", "Finance", "PRJ-101", 9),
        ("TM-OPS1", "Operations", "PRJ-102", 14),
        ("TM-SUP", "Support", "PRJ-103", 18),
        ("TM-OPS2", "Operations", "PRJ-104", 16),
        ("TM-HR", "HR", "PRJ-105", 7),
    ]
    overtime = [
        (1, "TM-FIN", "PRJ-101", "2025-10", 32.0, 1920.0),
        (2, "TM-OPS1", "PRJ-102", "2025-10", 88.0, 5720.0),
        (3, "TM-SUP", "PRJ-103", "2025-11", 112.0, 5600.0),
        (4, "TM-OPS1", "PRJ-102", "2025-11", 134.0, 8710.0),
        (5, "TM-OPS2", "PRJ-104", "2025-11", 146.0, 9490.0),
        (6, "TM-HR", "PRJ-105", "2025-11", 24.0, 1320.0),
        (7, "TM-OPS1", "PRJ-102", "2025-12", 178.0, 11570.0),
        (8, "TM-OPS2", "PRJ-104", "2025-12", 195.0, 12675.0),
        (9, "TM-SUP", "PRJ-103", "2025-12", 164.0, 8200.0),
    ]
    _write_sqlite(
        path,
        ddl,
        [
            ("INSERT INTO teams VALUES (?, ?, ?, ?)", teams),
            ("INSERT INTO overtime_logs VALUES (?, ?, ?, ?, ?, ?)", overtime),
        ],
    )


def seed_operations_db(path: Path) -> None:
    ddl = """
    CREATE TABLE warehouses (
        warehouse_id TEXT PRIMARY KEY,
        city TEXT NOT NULL,
        region TEXT NOT NULL
    );
    CREATE TABLE shipments (
        shipment_id INTEGER PRIMARY KEY,
        warehouse_id TEXT NOT NULL REFERENCES warehouses(warehouse_id),
        project_id TEXT NOT NULL,
        month TEXT NOT NULL,
        carrier TEXT NOT NULL,
        units INTEGER NOT NULL,
        delay_hours REAL NOT NULL,
        freight_cost_usd REAL NOT NULL
    );
    """
    warehouses = [
        ("WH-LON", "London", "EMEA"),
        ("WH-NYC", "New York", "NA-East"),
        ("WH-SEA", "Seattle", "NA-West"),
        ("WH-SDG", "San Diego", "NA-West"),
    ]
    shipments = [
        (1, "WH-NYC", "PRJ-101", "2025-10", "FastAir", 420, 1.5, 4800.0),
        (2, "WH-LON", "PRJ-102", "2025-10", "EuroRail", 650, 9.0, 8400.0),
        (3, "WH-SEA", "PRJ-104", "2025-10", "PacificCargo", 780, 6.5, 9600.0),
        (4, "WH-LON", "PRJ-102", "2025-11", "EuroRail", 910, 18.5, 13200.0),
        (5, "WH-SEA", "PRJ-104", "2025-11", "PacificCargo", 1120, 24.0, 15900.0),
        (6, "WH-SDG", "PRJ-103", "2025-11", "FastAir", 510, 4.0, 6100.0),
        (7, "WH-LON", "PRJ-102", "2025-12", "EuroRail", 1040, 29.0, 16800.0),
        (8, "WH-SEA", "PRJ-104", "2025-12", "PacificCargo", 1380, 34.5, 21400.0),
        (9, "WH-NYC", "PRJ-105", "2025-12", "FastAir", 390, 2.0, 4400.0),
    ]
    _write_sqlite(
        path,
        ddl,
        [
            ("INSERT INTO warehouses VALUES (?, ?, ?)", warehouses),
            ("INSERT INTO shipments VALUES (?, ?, ?, ?, ?, ?, ?, ?)", shipments),
        ],
    )


def seed_support_db(path: Path) -> None:
    ddl = """
    CREATE TABLE agents (
        agent_id INTEGER PRIMARY KEY,
        agent_name TEXT NOT NULL,
        tier TEXT NOT NULL
    );
    CREATE TABLE tickets (
        ticket_id INTEGER PRIMARY KEY,
        agent_id INTEGER NOT NULL REFERENCES agents(agent_id),
        project_id TEXT NOT NULL,
        month TEXT NOT NULL,
        issue_type TEXT NOT NULL,
        ticket_count INTEGER NOT NULL,
        sla_breaches INTEGER NOT NULL,
        avg_resolution_hrs REAL NOT NULL
    );
    """
    agents = [
        (1, "Priya Nair", "Tier-2"),
        (2, "Marcus Reed", "Tier-1"),
        (3, "Elena Vance", "Tier-3"),
        (4, "Daniel Cho", "Tier-2"),
    ]
    tickets = [
        (1, 2, "PRJ-101", "2025-10", "Billing Sync", 48, 2, 3.4),
        (2, 1, "PRJ-102", "2025-10", "Cloud Latency", 94, 11, 7.8),
        (3, 4, "PRJ-104", "2025-10", "Late Delivery", 86, 9, 6.9),
        (4, 3, "PRJ-102", "2025-11", "Cloud Outage", 142, 24, 11.4),
        (5, 1, "PRJ-104", "2025-11", "Freight Delay", 168, 31, 13.2),
        (6, 2, "PRJ-103", "2025-11", "Bot Routing", 72, 6, 5.1),
        (7, 3, "PRJ-102", "2025-12", "Cloud Outage", 198, 39, 15.6),
        (8, 1, "PRJ-104", "2025-12", "Freight Delay", 224, 46, 17.8),
        (9, 4, "PRJ-105", "2025-12", "Payroll Export", 34, 1, 2.6),
    ]
    _write_sqlite(
        path,
        ddl,
        [
            ("INSERT INTO agents VALUES (?, ?, ?)", agents),
            ("INSERT INTO tickets VALUES (?, ?, ?, ?, ?, ?, ?, ?)", tickets),
        ],
    )


def seed_semi_structured_folders(data_dir: Path) -> None:
    ops_dir = data_dir / "ops_telemetry"
    ops_dir.mkdir(parents=True, exist_ok=True)
    ops_events = [
        {"event_id": "IOT-901", "project_id": "PRJ-102", "month": "2025-10", "carrier": "EuroRail", "city": "London", "delay_hrs": 9.0, "severity": "medium", "root_cause": "Customs port inspection"},
        {"event_id": "IOT-902", "project_id": "PRJ-104", "month": "2025-11", "carrier": "PacificCargo", "city": "Seattle", "delay_hrs": 24.0, "severity": "critical", "root_cause": "Container backlog at Seattle terminal"},
        {"event_id": "IOT-903", "project_id": "PRJ-102", "month": "2025-11", "carrier": "EuroRail", "city": "London", "delay_hrs": 18.5, "severity": "high", "root_cause": "Warehouse rack scanner outage"},
        {"event_id": "IOT-904", "project_id": "PRJ-104", "month": "2025-12", "carrier": "PacificCargo", "city": "Seattle", "delay_hrs": 34.5, "severity": "critical", "root_cause": "Holiday freight capacity bottleneck"},
        {"event_id": "IOT-905", "project_id": "PRJ-102", "month": "2025-12", "carrier": "EuroRail", "city": "London", "delay_hrs": 29.0, "severity": "critical", "root_cause": "EU cloud failover + dispatch stall"},
        {"event_id": "IOT-906", "project_id": "PRJ-101", "month": "2025-12", "carrier": "FastAir", "city": "New York", "delay_hrs": 1.5, "severity": "low", "root_cause": "Routine weather hold"},
    ]
    (ops_dir / "carrier_events.json").write_text(json.dumps(ops_events, indent=2), encoding="utf-8")

    sup_dir = data_dir / "support_feedback"
    sup_dir.mkdir(parents=True, exist_ok=True)
    escalations = [
        {"case_id": "ESC-501", "project_id": "PRJ-102", "month": "2025-10", "tier": "Enterprise", "csat_score": 2.9, "escalated_tickets": 11, "refund_requested_usd": 1200.0},
        {"case_id": "ESC-502", "project_id": "PRJ-104", "month": "2025-11", "tier": "Enterprise", "csat_score": 2.4, "escalated_tickets": 31, "refund_requested_usd": 3100.0},
        {"case_id": "ESC-503", "project_id": "PRJ-102", "month": "2025-11", "tier": "Enterprise", "csat_score": 2.6, "escalated_tickets": 24, "refund_requested_usd": 2800.0},
        {"case_id": "ESC-504", "project_id": "PRJ-104", "month": "2025-12", "tier": "VIP", "csat_score": 1.9, "escalated_tickets": 46, "refund_requested_usd": 5200.0},
        {"case_id": "ESC-505", "project_id": "PRJ-102", "month": "2025-12", "tier": "VIP", "csat_score": 2.1, "escalated_tickets": 39, "refund_requested_usd": 4500.0},
        {"case_id": "ESC-506", "project_id": "PRJ-105", "month": "2025-12", "tier": "Internal", "csat_score": 4.7, "escalated_tickets": 1, "refund_requested_usd": 0.0},
    ]
    (sup_dir / "escalations.json").write_text(json.dumps(escalations, indent=2), encoding="utf-8")


def seed_vector_table(explicit_uri: str = "") -> str:
    """Seed a dedicated 'enterprise_incidents_embeddings' pgvector table if Postgres is configured."""
    from datasentinel.db.audit import load_saved_sources
    from datasentinel.embeddings.ingest import chunk_documents, embed_texts, store_chunks_in_pgvector

    target_uri = (explicit_uri or os.environ.get("SEED_VECTOR_URI", "")).strip()
    if not target_uri:
        vec_src = next((s for s in load_saved_sources() if s.get("source_type") == "unstructured"), None)
        target_uri = str(vec_src["uri"]) if vec_src else ""
    if not target_uri:
        return "Skipped pgvector table seeding (no PostgreSQL pgvector URI configured)."

    docs = [
        {
            "id": "INC-2025-101",
            "title": "PRJ-104 Holiday Freight Hub Postmortem",
            "text": "PRJ-104 PacificCargo delays at Seattle terminal rose from 6.5 hrs in Oct to 34.5 hrs in Dec, triggering 224 Support tickets, 46 SLA breaches, 195 HR overtime hours, and $5,200 Finance SLA penalties.",
            "project_id": "PRJ-104",
            "department": "Operations",
        },
        {
            "id": "INC-2025-102",
            "title": "PRJ-102 Cloud Infra Migration Overrun",
            "text": "PRJ-102 London cloud failover stalls pushed Finance compute spend to $39,800 with $4,500 penalties in December, causing 198 Support cloud outage tickets and 178 HR engineering overtime hours.",
            "project_id": "PRJ-102",
            "department": "Finance",
        },
        {
            "id": "INC-2025-103",
            "title": "PRJ-103 Helpdesk AI Rollout Review",
            "text": "PRJ-103 bot routing incidents peaked at 72 tickets in November; Tier-2 Support overtime stabilized after Escalation Reserve funding.",
            "project_id": "PRJ-103",
            "department": "Support",
        },
        {
            "id": "INC-2025-104",
            "title": "PRJ-101 Core Billing & PRJ-105 Payroll Stability",
            "text": "PRJ-101 Core Billing API and PRJ-105 Payroll Automation maintained low delay (<2 hrs), zero SLA penalties, and 4.7 CSAT across Q4 2025.",
            "project_id": "PRJ-105",
            "department": "HR",
        },
    ]
    chunks = chunk_documents(records=docs, source_entity="enterprise_postmortems")
    vectors, _ = embed_texts([c.page_content for c in chunks])
    store_chunks_in_pgvector(
        write_uri=target_uri,
        table_name="enterprise_incidents_embeddings",
        docs=chunks,
        vectors=vectors,
    )
    return f"Seeded pgvector table 'enterprise_incidents_embeddings' ({len(chunks)} chunks)."


def main() -> None:
    data_dir = Path("data")
    seed_finance_db(data_dir / "finance_budgets.db")
    seed_hr_db(data_dir / "hr_workforce.db")
    seed_operations_db(data_dir / "ops_logistics.db")
    seed_support_db(data_dir / "support_tickets.db")
    seed_semi_structured_folders(data_dir)
    vec_msg = seed_vector_table()
    print("Seeded 4 SQLite DBs + 2 JSON Semi-Structured sources.", vec_msg)


if __name__ == "__main__":
    main()
