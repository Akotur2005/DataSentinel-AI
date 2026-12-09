"""Phase 2 tests: cross-dialect SQL validation, schema-agnostic NL-to-SQL, and local audit logs."""

import sqlite3
from pathlib import Path

import pytest

from datasentinel.agents.security import validate_sql
from datasentinel.db.audit import get_recent_query_logs
from datasentinel.db.manager import get_connection_manager
from datasentinel.sql.pipeline import answer_sql_question, generate_sql_schema_aware


class TestSqlSecurityValidator:
    def test_allows_simple_select_and_adds_limit(self) -> None:
        res = validate_sql("SELECT item_name FROM catalog;")
        assert res.approved is True
        assert "LIMIT 100" in res.sanitized_sql

    def test_allows_cte_with_select(self) -> None:
        res = validate_sql("WITH cte AS (SELECT * FROM orders) SELECT * FROM cte LIMIT 10")
        assert res.approved is True
        assert "LIMIT 10" in res.sanitized_sql

    def test_allows_parenthesized_union_all_select(self) -> None:
        sql = (
            "(SELECT 'Product' AS kind, name, SUM(total) AS val FROM products GROUP BY name ORDER BY val DESC LIMIT 3)\n"
            "UNION ALL\n"
            "(SELECT 'Customer' AS kind, name, SUM(total) AS val FROM customers GROUP BY name ORDER BY val DESC LIMIT 3)"
        )
        res = validate_sql(sql)
        assert res.approved is True
        assert "UNION ALL" in res.sanitized_sql

        unsafe_union = "(SELECT * FROM orders LIMIT 3) UNION ALL (SELECT * FROM orders LIMIT 5000)"
        assert validate_sql(unsafe_union).approved is False

    @pytest.mark.parametrize(
        "unsafe_sql",
        [
            "DROP TABLE orders;",
            "DELETE FROM customers WHERE id = 1;",
            "UPDATE orders SET total = 0;",
            "INSERT INTO logs VALUES ('x');",
            "ALTER TABLE orders ADD COLUMN hack TEXT;",
            "TRUNCATE TABLE orders;",
            "PRAGMA table_info(orders);",
            "ATTACH DATABASE 'evil.db' AS evil;",
            "SELECT * FROM orders; DROP TABLE users;",
            "SELECT * FROM orders -- comment",
            "SELECT * FROM orders /* block comment */",
            "SELECT * INTO new_table FROM orders;",
            "SELECT * FROM pg_shadow;",
            "SELECT * FROM sqlite_master;",
            "SELECT * FROM orders LIMIT 5000;",
        ],
    )
    def test_blocks_unsafe_sql(self, unsafe_sql: str) -> None:
        res = validate_sql(unsafe_sql)
        assert res.approved is False
        assert res.reason


class TestSchemaAwareFallbackSql:
    def test_generates_query_from_any_discovered_schema(self) -> None:
        fake_schema = {
            "dialect": "sqlite",
            "entities": {
                "shipments": [
                    {"column": "shipment_id", "type": "INTEGER"},
                    {"column": "carrier", "type": "TEXT"},
                    {"column": "freight_cost", "type": "REAL"},
                ]
            },
        }
        sql = generate_sql_schema_aware("What is the total freight_cost by carrier?", fake_schema)
        assert "shipments" in sql
        assert "SUM(freight_cost)" in sql
        assert validate_sql(sql).approved is True


def test_phase2_end_to_end_plug_and_play_sql(tmp_path: Path) -> None:
    db_path = tmp_path / "analytics.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, region TEXT, amount REAL)")
    conn.executemany(
        "INSERT INTO orders (region, amount) VALUES (?, ?)",
        [("North", 500.0), ("South", 120.0), ("North", 300.0)],
    )
    conn.commit()
    conn.close()

    manager = get_connection_manager()
    conn_res = manager.set_structured("Temp Analytics DB", f"sqlite:///{db_path.as_posix()}")
    assert conn_res["connected"] is True

    ok_res = answer_sql_question("Show total amount by region")
    assert ok_res["status"] == "executed"
    assert ok_res["validation"]["approved"] is True
    assert len(ok_res["rows"]) == 2

    blocked_res = answer_sql_question("DROP TABLE orders;")
    assert blocked_res["status"] == "blocked"
    assert blocked_res["validation"]["approved"] is False
    assert blocked_res["rows"] == []

    logs = get_recent_query_logs(limit=5)
    assert any(entry["status"] == "blocked" for entry in logs)
    assert any(entry["status"] == "executed" for entry in logs)
