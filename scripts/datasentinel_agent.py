"""DataSentinel Private Local Connector (datasentinel-agent).

Connects private local/LAN databases (SQLite, PostgreSQL, MySQL, MongoDB, JSON folders)
to your live DataSentinel AI workspace over an outbound WebSocket tunnel.
Database credentials and raw connection URIs never leave your machine.

Usage:
    pip install websockets
    python datasentinel_agent.py --url wss://datasentinel-ai-backend.onrender.com/api/v1/bridge/ws --token <TOKEN> --scan-dir ./data
    python datasentinel_agent.py --url wss://datasentinel-ai-backend.onrender.com/api/v1/bridge/ws --token <TOKEN> --db "POS Sales|Retail|sqlite:///C:/pos/sales.db"
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import date, datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import time
from typing import Any
from urllib.parse import quote, urlparse

_WRITE_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|ATTACH|DETACH|GRANT|REVOKE|COPY|VACUUM)\b",
    re.IGNORECASE,
)
_UNSAFE_MONGO_KEYS = {"$where", "$function", "$out", "$merge", "$lookup", "$accumulator"}


def _serialize(val: Any) -> Any:
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    if isinstance(val, dict):
        return {str(k): _serialize(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_serialize(v) for v in val]
    if type(val).__name__ in {"ObjectId", "UUID"}:
        return str(val)
    return val


def _assert_readonly_sql(sql: str) -> str:
    cleaned = (sql or "").strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if not cleaned or ";" in cleaned:
        raise ValueError("Blocked: empty or stacked SQL statements are not allowed.")
    if "--" in cleaned or "/*" in cleaned:
        raise ValueError("Blocked: SQL comments are not allowed.")
    upper = cleaned.upper()
    if not upper.startswith(("SELECT", "WITH", "SHOW", "DESCRIBE", "EXPLAIN")):
        raise ValueError("Blocked: only read-only SELECT queries are permitted.")
    if _WRITE_SQL_RE.search(cleaned):
        raise ValueError("Blocked: write/DDL keywords detected.")
    return cleaned


def _assert_readonly_semi(spec: Any) -> None:
    if isinstance(spec, dict):
        for k, v in spec.items():
            if str(k) in _UNSAFE_MONGO_KEYS:
                raise ValueError(f"Blocked unsafe semi-structured operator: {k}")
            _assert_readonly_semi(v)
    elif isinstance(spec, list):
        for item in spec:
            _assert_readonly_semi(item)


def _sqlite_path_from_uri(uri: str) -> Path:
    raw = uri.strip()
    if raw.startswith("sqlite:///"):
        raw = raw[len("sqlite:///") :]
    return Path(raw).expanduser().resolve()


def _detect_source(uri: str) -> tuple[str, str]:
    low = uri.strip().lower()
    if low.startswith(("json://",)) or Path(uri).suffix.lower() in {".json", ".jsonl"}:
        return "semi_structured", "json"
    if low.startswith(("mongodb://", "mongodb+srv://")):
        return "semi_structured", "mongodb"
    if low.startswith(("postgres://", "postgresql://", "postgresql+psycopg://")):
        return "structured", "postgresql"
    if low.startswith(("mysql://", "mysql+pymysql://")):
        return "structured", "mysql"
    if low.startswith("sqlite:///") or Path(uri).suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
        return "structured", "sqlite"
    if Path(uri).expanduser().is_dir():
        return "semi_structured", "json"
    raise ValueError(f"Unrecognized local source URI/path: {uri}")


def _norm_sa_uri(uri: str) -> str:
    s = uri.strip()
    if s.startswith("postgres://"):
        return "postgresql+psycopg://" + s[len("postgres://") :]
    if s.startswith("postgresql://"):
        return "postgresql+psycopg://" + s[len("postgresql://") :]
    if s.startswith("mysql://"):
        return "mysql+pymysql://" + s[len("mysql://") :]
    return s


# ---------------- Structured Local Execution ---------------- #

def _sqlite_conn(uri: str) -> sqlite3.Connection:
    path = _sqlite_path_from_uri(uri)
    if not path.exists():
        raise FileNotFoundError(f"SQLite file not found: {path}")
    conn = sqlite3.connect(f"file:{quote(path.as_posix())}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _run_structured_action(src: dict[str, Any], action: str, payload: dict[str, Any]) -> dict[str, Any]:
    uri = src["uri"]
    dialect = src["dialect"]
    if dialect == "sqlite":
        conn = _sqlite_conn(uri)
        try:
            tables = sorted(
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            )
            if action == "structured_test":
                return {"connected": True, "dialect": "sqlite", "table_count": len(tables), "tables": tables, "error": None}
            if action == "structured_summary":
                counts = {
                    t: int(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
                    for t in tables
                }
                return {"connected": True, "dialect": "sqlite", "entities": counts, "error": None}
            if action == "structured_schema":
                entities: dict[str, list[dict[str, Any]]] = {}
                relationships: list[str] = []
                lines = ["Structured Source Schema (sqlite):"]
                for t in tables:
                    cols = []
                    for row in conn.execute(f'PRAGMA table_info("{t}")').fetchall():
                        cols.append({"column": row[1], "type": row[2] or "TEXT", "nullable": not bool(row[3])})
                    entities[t] = cols
                    lines.append(f"- {t}: " + ", ".join(f"{c['column']} ({c['type']})" for c in cols))
                    for fk in conn.execute(f'PRAGMA foreign_key_list("{t}")').fetchall():
                        relationships.append(f"{t}.{fk[3]} -> {fk[2]}.{fk[4]}")
                if relationships:
                    lines.append("\nRelationships:")
                    lines.extend(f"- {r}" for r in relationships[:50])
                return {"dialect": "sqlite", "entities": entities, "relationships": relationships, "schema_text": "\n".join(lines)}
            if action == "structured_preview":
                entity = str(payload.get("entity") or "")
                if entity not in tables:
                    raise ValueError(f"Table '{entity}' not found.")
                limit = max(1, min(int(payload.get("limit", 15)), 50))
                rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{entity}" LIMIT ?', (limit,)).fetchall()]
                return {"rows": _serialize(rows)}
            if action == "structured_execute":
                sql_stmt = _assert_readonly_sql(str(payload.get("sql") or ""))
                start = time.perf_counter()
                cur = conn.execute(sql_stmt)
                cols = [d[0] for d in (cur.description or [])]
                rows = [dict(zip(cols, r)) for r in cur.fetchall()]
                return {"columns": cols, "rows": _serialize(rows), "elapsed_ms": round((time.perf_counter() - start) * 1000, 2)}
        finally:
            conn.close()

    from sqlalchemy import create_engine, inspect, text

    engine = create_engine(_norm_sa_uri(uri), pool_pre_ping=True)
    try:
        inspector = inspect(engine)
        tables = sorted(inspector.get_table_names())
        if action == "structured_test":
            return {"connected": True, "dialect": dialect, "table_count": len(tables), "tables": tables, "error": None}
        if action == "structured_summary":
            counts = {}
            with engine.connect() as conn:
                for t in tables[:30]:
                    q = engine.dialect.identifier_preparer.quote(t)
                    try:
                        counts[t] = int(conn.execute(text(f"SELECT COUNT(*) FROM {q}")).scalar_one())
                    except Exception:
                        counts[t] = 0
            return {"connected": True, "dialect": dialect, "entities": counts, "error": None}
        if action == "structured_schema":
            entities = {}
            relationships = []
            lines = [f"Structured Source Schema ({dialect}):"]
            for t in tables[:50]:
                cols = [{"column": c["name"], "type": str(c["type"]), "nullable": c.get("nullable", True)} for c in inspector.get_columns(t)]
                entities[t] = cols
                lines.append(f"- {t}: " + ", ".join(f"{c['column']} ({c['type']})" for c in cols))
                for fk in inspector.get_foreign_keys(t):
                    for sc, tc in zip(fk.get("constrained_columns") or [], fk.get("referred_columns") or []):
                        relationships.append(f"{t}.{sc} -> {fk.get('referred_table')}.{tc}")
            return {"dialect": dialect, "entities": entities, "relationships": relationships, "schema_text": "\n".join(lines)}
        if action == "structured_preview":
            entity = str(payload.get("entity") or "")
            if entity not in tables:
                raise ValueError(f"Table '{entity}' not found.")
            limit = max(1, min(int(payload.get("limit", 15)), 50))
            q = engine.dialect.identifier_preparer.quote(entity)
            with engine.connect() as conn:
                with conn.begin():
                    if dialect in {"postgresql", "mysql"}:
                        conn.execute(text("SET TRANSACTION READ ONLY"))
                    rows = [{str(k): _serialize(v) for k, v in r._mapping.items()} for r in conn.execute(text(f"SELECT * FROM {q} LIMIT :lim"), {"lim": limit})]
            return {"rows": rows}
        if action == "structured_execute":
            sql_stmt = _assert_readonly_sql(str(payload.get("sql") or ""))
            start = time.perf_counter()
            with engine.connect() as conn:
                with conn.begin():
                    if dialect == "postgresql":
                        conn.execute(text("SET TRANSACTION READ ONLY"))
                        conn.execute(text(f"SET LOCAL statement_timeout = {int(payload.get('timeout_ms', 5000))}"))
                    elif dialect == "mysql":
                        conn.execute(text("SET TRANSACTION READ ONLY"))
                    res = conn.execute(text(sql_stmt))
                    cols = [str(k) for k in res.keys()]
                    rows = [{str(k): _serialize(v) for k, v in r._mapping.items()} for r in res.fetchall()]
            return {"columns": cols, "rows": rows, "elapsed_ms": round((time.perf_counter() - start) * 1000, 2)}
    finally:
        engine.dispose()
    raise ValueError(f"Unsupported structured action: {action}")


# ---------------- Semi-Structured Local Execution ---------------- #

def _load_local_json_entities(uri: str) -> dict[str, list[dict[str, Any]]]:
    raw = uri[len("json://") :] if uri.startswith("json://") else uri
    path = Path(raw).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"JSON path not found: {path}")
    files = [path] if path.is_file() else sorted(list(path.glob("*.json")) + list(path.glob("*.jsonl")))
    entities: dict[str, list[dict[str, Any]]] = {}
    for fp in files:
        if fp.suffix.lower() == ".jsonl":
            entities[fp.stem] = [json.loads(ln) for ln in fp.read_text(encoding="utf-8").splitlines() if ln.strip()]
        else:
            parsed = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(parsed, list):
                entities[fp.stem] = parsed
            elif isinstance(parsed, dict):
                entities[fp.stem] = [parsed]
            else:
                entities[fp.stem] = [{"value": parsed}]
    return entities


def _get_nested(doc: dict[str, Any], dotted: str) -> tuple[bool, Any]:
    curr: Any = doc
    for part in dotted.split("."):
        if isinstance(curr, dict) and part in curr:
            curr = curr[part]
        else:
            return False, None
    return True, curr


def _matches(doc: dict[str, Any], flt: dict[str, Any]) -> bool:
    for key, cond in (flt or {}).items():
        if key == "$and":
            if not all(_matches(doc, c) for c in cond):
                return False
            continue
        if key == "$or":
            if not any(_matches(doc, c) for c in cond):
                return False
            continue
        exists, val = _get_nested(doc, key)
        if isinstance(cond, dict):
            for op, target in cond.items():
                if op == "$eq" and val != target:
                    return False
                elif op == "$ne" and val == target:
                    return False
                elif op == "$gt" and (not exists or val is None or val <= target):
                    return False
                elif op == "$gte" and (not exists or val is None or val < target):
                    return False
                elif op == "$lt" and (not exists or val is None or val >= target):
                    return False
                elif op == "$lte" and (not exists or val is None or val > target):
                    return False
                elif op == "$in" and (not exists or val not in target):
                    return False
                elif op == "$regex" and (not exists or not re.search(str(target), str(val), re.I)):
                    return False
        elif val != cond:
            return False
    return True


def _eval_expr(doc: dict[str, Any], expr: Any) -> Any:
    if isinstance(expr, str) and expr.startswith("$"):
        _, val = _get_nested(doc, expr[1:])
        return val
    if isinstance(expr, dict) and len(expr) == 1:
        op, args = next(iter(expr.items()))
        if op == "$multiply" and isinstance(args, list):
            p = 1.0
            for a in args:
                v = _eval_expr(doc, a)
                if not isinstance(v, (int, float)):
                    return 0.0
                p *= float(v)
            return p
    return expr


def _run_json_agg(docs: list[dict[str, Any]], pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    curr = list(docs)
    for stage in pipeline:
        op, spec = next(iter(stage.items()))
        if op == "$match":
            curr = [d for d in curr if _matches(d, spec)]
        elif op == "$unwind":
            field = spec[1:] if isinstance(spec, str) and spec.startswith("$") else str(spec)
            out = []
            for d in curr:
                ok, val = _get_nested(d, field)
                if ok and isinstance(val, list):
                    for item in val:
                        c = dict(d)
                        c[field] = item
                        out.append(c)
            curr = out
        elif op == "$group":
            id_spec = spec.get("_id")
            groups: dict[Any, list[dict[str, Any]]] = {}
            for d in curr:
                g_key = None if id_spec is None else _eval_expr(d, id_spec)
                groups.setdefault(g_key, []).append(d)
            out_rows = []
            for g_key, items in groups.items():
                row: dict[str, Any] = {"_id": g_key}
                for out_f, acc in spec.items():
                    if out_f == "_id":
                        continue
                    aop, aarg = next(iter(acc.items()))
                    if aop == "$sum":
                        row[out_f] = len(items) if aarg == 1 else sum(v for v in (_eval_expr(i, aarg) for i in items) if isinstance(v, (int, float)))
                    elif aop == "$avg":
                        vals = [v for v in (_eval_expr(i, aarg) for i in items) if isinstance(v, (int, float))]
                        row[out_f] = round(sum(vals) / len(vals), 4) if vals else None
                    elif aop == "$min":
                        vals = [v for v in (_eval_expr(i, aarg) for i in items) if v is not None]
                        row[out_f] = min(vals) if vals else None
                    elif aop == "$max":
                        vals = [v for v in (_eval_expr(i, aarg) for i in items) if v is not None]
                        row[out_f] = max(vals) if vals else None
                    elif aop == "$count":
                        row[out_f] = len(items)
                out_rows.append(row)
            curr = out_rows
        elif op == "$sort":
            for field, direction in reversed(list(spec.items())):
                curr = sorted(curr, key=lambda d: (d.get(field) is None, d.get(field)), reverse=(int(direction) < 0))
        elif op == "$limit":
            curr = curr[: int(spec)]
    return curr


def _infer_fields(docs: list[dict[str, Any]]) -> list[dict[str, str]]:
    ft: dict[str, set[str]] = {}
    for d in docs[:25]:
        if not isinstance(d, dict):
            continue
        for k, v in d.items():
            if k == "_id":
                continue
            ft.setdefault(k, set()).add(type(v).__name__ if v is not None else "null")
            if isinstance(v, dict):
                for sk, sv in v.items():
                    ft.setdefault(f"{k}.{sk}", set()).add(type(sv).__name__ if sv is not None else "null")
    return [{"field": k, "types": ", ".join(sorted(v))} for k, v in sorted(ft.items())]


def _run_semi_action(src: dict[str, Any], action: str, payload: dict[str, Any]) -> dict[str, Any]:
    uri = src["uri"]
    kind = src["kind"]
    if kind == "json":
        entities = _load_local_json_entities(uri)
        if action == "semi_test":
            return {"connected": True, "kind": "json", "entity_count": len(entities), "entities": sorted(entities.keys()), "error": None}
        if action == "semi_summary":
            return {"connected": True, "kind": "json", "entities": {k: len(v) for k, v in entities.items()}, "error": None}
        if action == "semi_schema":
            schema = {k: _infer_fields(v) for k, v in entities.items()}
            lines = ["Semi-Structured Source Schema (json):"] + [f"- {k}: " + ", ".join(f"{f['field']} ({f['types']})" for f in fs) for k, fs in schema.items()]
            return {"kind": "json", "entities": schema, "schema_text": "\n".join(lines)}
        if action == "semi_preview":
            ent = str(payload.get("entity") or "")
            lim = max(1, min(int(payload.get("limit", 10)), 50))
            return {"rows": _serialize(entities[ent][:lim])}
        if action == "semi_execute":
            spec = payload.get("query_spec") or {}
            _assert_readonly_semi(spec)
            start = time.perf_counter()
            docs = entities[spec["collection"]]
            op = spec["operation"]
            if op == "count_documents":
                rows = [{"count": sum(1 for d in docs if _matches(d, spec.get("filter", {})))}]
            elif op == "find":
                matched = [d for d in docs if _matches(d, spec.get("filter", {}))][: int(spec.get("limit", 100))]
                rows = _serialize(matched)
            elif op == "aggregate":
                rows = _serialize(_run_json_agg(docs, spec["pipeline"]))
            else:
                raise ValueError(f"Unsupported operation: {op}")
            return {"rows": rows, "elapsed_ms": round((time.perf_counter() - start) * 1000, 2)}

    from pymongo import MongoClient

    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    try:
        db_name = urlparse(uri).path.lstrip("/").split("?")[0] or "datasentinel"
        db = client[db_name]
        names = sorted(c for c in db.list_collection_names() if not c.startswith("system."))
        if action == "semi_test":
            return {"connected": True, "kind": "mongodb", "entity_count": len(names), "entities": names, "error": None}
        if action == "semi_summary":
            return {"connected": True, "kind": "mongodb", "entities": {n: db[n].count_documents({}) for n in names}, "error": None}
        if action == "semi_schema":
            schema = {n: _infer_fields(list(db[n].find().limit(25))) for n in names}
            lines = ["Semi-Structured Source Schema (mongodb):"] + [f"- {k}: " + ", ".join(f"{f['field']} ({f['types']})" for f in fs) for k, fs in schema.items()]
            return {"kind": "mongodb", "entities": schema, "schema_text": "\n".join(lines)}
        if action == "semi_preview":
            ent = str(payload.get("entity") or "")
            lim = max(1, min(int(payload.get("limit", 10)), 50))
            return {"rows": _serialize(list(db[ent].find().limit(lim)))}
        if action == "semi_execute":
            spec = payload.get("query_spec") or {}
            _assert_readonly_semi(spec)
            start = time.perf_counter()
            coll = db[spec["collection"]]
            op = spec["operation"]
            if op == "count_documents":
                rows = [{"count": coll.count_documents(spec.get("filter", {}))}]
            elif op == "find":
                cur = coll.find(spec.get("filter", {}), spec.get("projection")).limit(int(spec.get("limit", 100)))
                rows = _serialize(list(cur))
            elif op == "aggregate":
                rows = _serialize(list(coll.aggregate(spec["pipeline"])))
            else:
                raise ValueError(f"Unsupported operation: {op}")
            return {"rows": rows, "elapsed_ms": round((time.perf_counter() - start) * 1000, 2)}
    finally:
        client.close()
    raise ValueError(f"Unsupported semi-structured action: {action}")


def _dispatch_rpc(sources_by_key: dict[str, dict[str, Any]], msg: dict[str, Any]) -> dict[str, Any]:
    req_id = msg.get("req_id", "")
    try:
        src = sources_by_key.get(str(msg.get("source_key") or ""))
        if not src:
            raise ValueError("Requested local source key is not registered.")
        action = str(msg.get("action") or "")
        payload = dict(msg.get("payload") or {})
        if action.startswith("structured_"):
            result = _run_structured_action(src, action, payload)
        elif action.startswith("semi_"):
            result = _run_semi_action(src, action, payload)
        else:
            raise ValueError(f"Unknown RPC action: {action}")
        return {"type": "rpc_result", "req_id": req_id, "ok": True, "result": result}
    except Exception as exc:
        return {"type": "rpc_result", "req_id": req_id, "ok": False, "error": str(exc)}


def _build_sources_list(args: argparse.Namespace) -> list[dict[str, Any]]:
    raw_entries: list[tuple[str, str, str]] = []
    for item in args.db or []:
        parts = item.split("|", 2)
        if len(parts) == 3:
            raw_entries.append((parts[0].strip(), parts[1].strip(), parts[2].strip()))
        elif len(parts) == 2:
            raw_entries.append((parts[0].strip(), "", parts[1].strip()))
        else:
            uri = parts[0].strip()
            raw_entries.append((Path(uri).stem or "Local Source", "", uri))

    if args.scan_dir:
        scan_root = Path(args.scan_dir).expanduser().resolve()
        if scan_root.exists():
            for fp in sorted(scan_root.iterdir()):
                if fp.name == "audit_logs.db" or fp.name.startswith("."):
                    continue
                if fp.is_file() and fp.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
                    raw_entries.append((fp.stem.replace("_", " ").title(), "Local", f"sqlite:///{fp.as_posix()}"))
                elif fp.is_dir() and (list(fp.glob("*.json")) or list(fp.glob("*.jsonl"))):
                    raw_entries.append((fp.name.replace("_", " ").title(), "Local", f"json://{fp.as_posix()}"))

    cfg_path = Path(args.config)
    if not raw_entries and cfg_path.exists():
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        for entry in saved.get("sources", []):
            raw_entries.append((entry["name"], entry.get("department", ""), entry["uri"]))

    if not raw_entries:
        print("No databases specified yet. Enter a local DB URI or path (press Enter when done):")
        while True:
            uri = input("  Local DB URI/path (e.g. sqlite:///data/sales.db): ").strip()
            if not uri:
                break
            name = input("  Display name (e.g. Local Sales DB): ").strip() or Path(uri).stem or "Local DB"
            dept = input("  Department / tag (optional): ").strip()
            raw_entries.append((name, dept, uri))
        if raw_entries:
            cfg_path.write_text(
                json.dumps({"sources": [{"name": n, "department": d, "uri": u} for n, d, u in raw_entries]}, indent=2),
                encoding="utf-8",
            )
            print(f"Saved local source config to {cfg_path} (kept strictly on your machine).")

    out: list[dict[str, Any]] = []
    for idx, (name, dept, uri) in enumerate(raw_entries):
        stype, flavor = _detect_source(uri)
        key = re.sub(r"[^a-zA-Z0-9_]+", "_", name.lower()).strip("_") or f"src_{idx + 1}"
        out.append(
            {
                "key": f"{key}_{idx + 1}",
                "name": name,
                "department": dept,
                "uri": uri,
                "source_type": stype,
                "dialect": flavor if stype == "structured" else "",
                "kind": flavor if stype == "semi_structured" else "",
            }
        )
    return out


async def _run_agent(ws_url: str, token: str, agent_name: str, sources: list[dict[str, Any]]) -> None:
    try:
        import websockets
    except ImportError as exc:
        raise SystemExit("Please install websockets first: pip install websockets") from exc

    sep = "&" if "?" in ws_url else "?"
    full_url = f"{ws_url}{sep}token={token}"
    agent_id = f"ag-{secrets.token_hex(4)}"
    by_key = {s["key"]: s for s in sources}
    public_meta = [
        {
            "key": s["key"],
            "name": s["name"],
            "source_type": s["source_type"],
            "department": s["department"],
            "dialect": s["dialect"],
            "kind": s["kind"],
            "masked_uri": f"private-agent://{agent_name}/{s['key']}",
        }
        for s in sources
    ]

    backoff = 2
    while True:
        try:
            print(f"[datasentinel-agent] Connecting to {ws_url} as '{agent_name}' ({len(sources)} private source(s))...")
            async with websockets.connect(full_url, ping_interval=20, ping_timeout=20) as ws:
                backoff = 2
                await ws.send(json.dumps({
                    "type": "register",
                    "agent_id": agent_id,
                    "agent_name": agent_name,
                    "sources": public_meta,
                }))
                print("[datasentinel-agent] Connected! Your live private DBs are now queryable on DataSentinel AI.")
                async for raw_msg in ws:
                    msg = json.loads(raw_msg)
                    if msg.get("type") == "rpc":
                        resp = await asyncio.to_thread(_dispatch_rpc, by_key, msg)
                        await ws.send(json.dumps(resp))
                    elif msg.get("type") == "ping":
                        await ws.send(json.dumps({"type": "pong"}))
        except Exception as exc:
            print(f"[datasentinel-agent] Connection dropped ({exc}). Reconnecting in {backoff}s...")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 15)


def main() -> None:
    parser = argparse.ArgumentParser(description="DataSentinel AI private local DB connector.")
    parser.add_argument("--url", required=True, help="WebSocket URL, e.g. wss://datasentinel-ai-backend.onrender.com/api/v1/bridge/ws")
    parser.add_argument("--token", required=True, help="Pairing token generated in DataSentinel AI -> Data Sources.")
    parser.add_argument("--name", default=socket.gethostname(), help="Display name for this machine.")
    parser.add_argument("--db", action="append", help='Private DB spec "Name|Department|URI" (repeatable).')
    parser.add_argument("--scan-dir", default="", help="Auto-register .db/.sqlite/.json sources in a local folder.")
    parser.add_argument("--config", default=".datasentinel_agent.json", help="Local-only config file path.")
    args = parser.parse_args()

    sources = _build_sources_list(args)
    if not sources:
        raise SystemExit("No private sources configured.")
    asyncio.run(_run_agent(args.url, args.token, args.name, sources))


if __name__ == "__main__":
    main()
