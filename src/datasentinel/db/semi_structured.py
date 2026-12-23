"""Plug-and-play connector for semi-structured (document / JSON) data sources.

Supports both:
- Document database URIs (e.g., mongodb://...)
- Local JSON / JSONL files or folders (e.g., json://./sample_data/semi_structured)
"""

import json
import re
import time
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from pymongo import MongoClient

from datasentinel.config import resolve_container_uri
from datasentinel.db.bridge import get_bridge_registry, is_bridge_uri
from datasentinel.db.net_security import validate_public_https_url
from datasentinel.db.uploads import is_uploaded_uri, load_uploaded_json_entities, mask_uploaded_uri


def _serialize_doc(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _serialize_doc(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_serialize_doc(v) for v in value]
    if hasattr(value, "to_decimal"):
        return float(value.to_decimal())
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if type(value).__name__ in {"ObjectId", "UUID"}:
        return str(value)
    return value


def mask_semi_uri(uri: str) -> str:
    """Mask credentials in a document database URI for display."""
    if is_uploaded_uri(uri):
        return mask_uploaded_uri(uri)
    if is_bridge_uri(uri):
        meta = get_bridge_registry().get_source_meta(uri)
        return str(meta.get("masked_uri") or uri) if meta else uri
    if uri.startswith("json://"):
        return uri
    parsed = urlparse(uri)
    if parsed.scheme in {"http", "https"}:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    if parsed.password:
        netloc = parsed.netloc.replace(f":{parsed.password}@", ":****@")
        return parsed._replace(netloc=netloc).geturl()
    return uri


def _is_json_source(uri: str) -> bool:
    return uri.startswith(("json://", "http://", "https://")) or is_uploaded_uri(uri)


def _resolve_json_path(uri: str) -> Path:
    raw = uri[len("json://") :]
    return Path(raw).expanduser().resolve()


_HTTP_JSON_LOCK = Lock()
_HTTP_JSON_CACHE: dict[str, tuple[float, dict[str, list[dict[str, Any]]]]] = {}
_HTTP_JSON_TTL_SECONDS = 120.0
_HTTP_JSON_MAX_BYTES = 5 * 1024 * 1024


def _load_http_json_entities(uri: str) -> dict[str, list[dict[str, Any]]]:
    """Fetch an HTTPS JSON endpoint safely (SSRF-checked, bounded size) into semi-structured entities."""
    safe_url = validate_public_https_url(uri)
    now = time.monotonic()
    with _HTTP_JSON_LOCK:
        cached = _HTTP_JSON_CACHE.get(safe_url)
        if cached and (now - cached[0]) < _HTTP_JSON_TTL_SECONDS:
            return cached[1]

    resp = None
    current_url = safe_url
    for hop in range(4):
        validate_public_https_url(current_url)
        resp = httpx.get(current_url, follow_redirects=False, timeout=10.0)
        status = getattr(resp, "status_code", 200)
        if status in {301, 302, 303, 307, 308}:
            loc = getattr(resp, "headers", {}).get("location") or ""
            if not loc or hop >= 3:
                raise ValueError("Remote JSON URL exceeded maximum allowed redirects.")
            current_url = validate_public_https_url(urljoin(current_url, loc))
            continue
        break

    assert resp is not None
    resp.raise_for_status()
    raw_content = getattr(resp, "content", None)
    if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) > _HTTP_JSON_MAX_BYTES:
        raise ValueError(f"Remote JSON response exceeds {_HTTP_JSON_MAX_BYTES // (1024 * 1024)} MB limit.")
    parsed = resp.json()

    stem = Path(urlparse(safe_url).path.rstrip("/") or "records").stem or "records"
    entities: dict[str, list[dict[str, Any]]] = {}
    if isinstance(parsed, list):
        entities[stem] = [r if isinstance(r, dict) else {"value": r} for r in parsed]
    elif isinstance(parsed, dict):
        list_keys = {
            str(k): [r if isinstance(r, dict) else {"value": r} for r in v]
            for k, v in parsed.items()
            if isinstance(v, list) and v and all(isinstance(item, dict) for item in v[:5])
        }
        if list_keys:
            entities = list_keys
        else:
            entities[stem] = [parsed]
    else:
        entities[stem] = [{"value": parsed}]

    with _HTTP_JSON_LOCK:
        _HTTP_JSON_CACHE[safe_url] = (time.monotonic(), entities)
    return entities


def _load_semi_json_entities(uri: str) -> dict[str, list[dict[str, Any]]]:
    """Load JSON/JSONL entities from upload://, local json:// path, or HTTPS/HTTP JSON URL."""
    if is_uploaded_uri(uri):
        return load_uploaded_json_entities(uri)
    if uri.startswith(("http://", "https://")):
        return _load_http_json_entities(uri)
    return _load_json_entities(_resolve_json_path(uri))


def _load_json_entities(path: Path) -> dict[str, list[dict[str, Any]]]:
    """Load JSON / JSONL files from a directory or single file into named collections."""
    entities: dict[str, list[dict[str, Any]]] = {}
    if not path.exists():
        raise FileNotFoundError(f"Semi-structured path not found: {path}")

    files = [path] if path.is_file() else sorted(
        list(path.glob("*.json")) + list(path.glob("*.jsonl"))
    )
    for file_path in files:
        name = file_path.stem
        if file_path.suffix.lower() == ".jsonl":
            records = []
            for line in file_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    records.append(json.loads(line))
            entities[name] = records
        else:
            parsed = json.loads(file_path.read_text(encoding="utf-8"))
            if isinstance(parsed, list):
                entities[name] = parsed
            elif isinstance(parsed, dict):
                entities[name] = [parsed]
            else:
                entities[name] = [{"value": parsed}]
    return entities


def _extract_mongo_db_name(uri: str, fallback: str = "datasentinel") -> str:
    parsed = urlparse(uri)
    db_name = parsed.path.lstrip("/").split("?")[0]
    return db_name or fallback


def _create_mongo_client(uri: str, timeout_ms: int = 5000) -> MongoClient:
    """Create a MongoClient after rejecting unreplaced template placeholders."""
    if "<" in uri or ">" in uri:
        raise ValueError(
            "URI contains placeholder brackets (<...>). Replace them with your real credentials and host, or use json://C:/path/to/folder."
        )
    return MongoClient(resolve_container_uri(uri), serverSelectionTimeoutMS=timeout_ms)


def _infer_fields(docs: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Infer top-level and 1-level nested field names/types from sample records."""
    field_types: dict[str, set[str]] = {}
    for doc in docs[:25]:
        if not isinstance(doc, dict):
            continue
        for key, val in doc.items():
            if key == "_id":
                continue
            tname = type(val).__name__ if val is not None else "null"
            field_types.setdefault(key, set()).add(tname)
            if isinstance(val, dict):
                for sub_key, sub_val in val.items():
                    sub_type = type(sub_val).__name__ if sub_val is not None else "null"
                    field_types.setdefault(f"{key}.{sub_key}", set()).add(sub_type)
    return [
        {"field": k, "types": ", ".join(sorted(v))}
        for k, v in sorted(field_types.items())
    ]


def test_semi_structured_connection(uri: str) -> dict[str, Any]:
    """Verify connectivity to a semi-structured source (MongoDB, JSON/JSONL, or bridge)."""
    if is_bridge_uri(uri):
        try:
            res = get_bridge_registry().call(uri, "semi_test")
            return {
                "connected": bool(res.get("connected", True)),
                "kind": str(res.get("kind") or "json"),
                "masked_uri": mask_semi_uri(uri),
                "entity_count": int(res.get("entity_count", len(res.get("entities") or []))),
                "entities": list(res.get("entities") or []),
                "error": res.get("error"),
            }
        except Exception as exc:
            return {
                "connected": False,
                "kind": "json",
                "masked_uri": mask_semi_uri(uri),
                "entity_count": 0,
                "entities": [],
                "error": str(exc),
            }
    if _is_json_source(uri):
        try:
            entities = _load_semi_json_entities(uri)
            return {
                "connected": True,
                "kind": "json",
                "masked_uri": mask_semi_uri(uri),
                "entity_count": len(entities),
                "entities": sorted(entities.keys()),
                "error": None,
            }
        except Exception as exc:
            return {
                "connected": False,
                "kind": "json",
                "masked_uri": mask_semi_uri(uri),
                "entity_count": 0,
                "entities": [],
                "error": str(exc),
            }

    client: MongoClient | None = None
    try:
        client = _create_mongo_client(uri, timeout_ms=5000)
        db = client[_extract_mongo_db_name(uri)]
        db.command("ping")
        names = sorted(c for c in db.list_collection_names() if not c.startswith("system."))
        return {
            "connected": True,
            "kind": "mongodb",
            "masked_uri": mask_semi_uri(uri),
            "entity_count": len(names),
            "entities": names,
            "error": None,
        }
    except Exception as exc:
        return {
            "connected": False,
            "kind": "mongodb",
            "masked_uri": mask_semi_uri(uri),
            "entity_count": 0,
            "entities": [],
            "error": str(exc),
        }
    finally:
        if client is not None:
            client.close()


def get_semi_structured_summary(uri: str) -> dict[str, Any]:
    """Discover all collections/files and record counts dynamically."""
    if is_bridge_uri(uri):
        try:
            res = get_bridge_registry().call(uri, "semi_summary")
            return {
                "connected": bool(res.get("connected", True)),
                "kind": str(res.get("kind") or "json"),
                "masked_uri": mask_semi_uri(uri),
                "entities": dict(res.get("entities") or {}),
                "error": res.get("error"),
            }
        except Exception as exc:
            return {
                "connected": False,
                "kind": "json",
                "masked_uri": mask_semi_uri(uri),
                "entities": {},
                "error": str(exc),
            }
    if _is_json_source(uri):
        try:
            entities = _load_semi_json_entities(uri)
            counts = {k: len(v) for k, v in entities.items()}
            return {
                "connected": True,
                "kind": "json",
                "masked_uri": mask_semi_uri(uri),
                "entities": counts,
                "error": None,
            }
        except Exception as exc:
            return {
                "connected": False,
                "kind": "json",
                "masked_uri": mask_semi_uri(uri),
                "entities": {},
                "error": str(exc),
            }

    client: MongoClient | None = None
    try:
        client = _create_mongo_client(uri, timeout_ms=5000)
        db = client[_extract_mongo_db_name(uri)]
        db.command("ping")
        names = sorted(c for c in db.list_collection_names() if not c.startswith("system."))
        counts = {name: db[name].count_documents({}) for name in names}
        return {
            "connected": True,
            "kind": "mongodb",
            "masked_uri": mask_semi_uri(uri),
            "entities": counts,
            "error": None,
        }
    except Exception as exc:
        return {
            "connected": False,
            "kind": "mongodb",
            "masked_uri": mask_semi_uri(uri),
            "entities": {},
            "error": str(exc),
        }
    finally:
        if client is not None:
            client.close()


def get_semi_structured_schema(uri: str) -> dict[str, Any]:
    """Infer dynamic field schemas from sample documents of every discovered entity."""
    if is_bridge_uri(uri):
        res = get_bridge_registry().call(uri, "semi_schema")
        return {
            "kind": str(res.get("kind") or "json"),
            "entities": dict(res.get("entities") or {}),
            "schema_text": str(res.get("schema_text") or ""),
        }
    if _is_json_source(uri):
        entities = _load_semi_json_entities(uri)
        schema = {name: _infer_fields(docs) for name, docs in entities.items()}
        kind = "json"
    else:
        client: MongoClient | None = None
        try:
            client = _create_mongo_client(uri, timeout_ms=5000)
            db = client[_extract_mongo_db_name(uri)]
            names = sorted(c for c in db.list_collection_names() if not c.startswith("system."))
            schema = {}
            for name in names:
                sample = list(db[name].find().limit(25))
                schema[name] = _infer_fields(sample)
        finally:
            if client is not None:
                client.close()
        kind = "mongodb"

    lines = [f"Semi-Structured Source Schema ({kind}):"]
    for entity_name, fields in schema.items():
        field_str = ", ".join(f"{f['field']} ({f['types']})" for f in fields)
        lines.append(f"- {entity_name}: {field_str}")

    return {
        "kind": kind,
        "entities": schema,
        "schema_text": "\n".join(lines),
    }


def preview_semi_structured_entity(
    uri: str,
    entity: str,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Preview sample records from any discovered semi-structured entity."""
    safe_limit = max(1, min(limit, 50))
    if is_bridge_uri(uri):
        res = get_bridge_registry().call(
            uri,
            "semi_preview",
            {"entity": entity, "limit": safe_limit},
        )
        return list(res.get("rows") or [])
    if _is_json_source(uri):
        entities = _load_semi_json_entities(uri)
        if entity not in entities:
            raise ValueError(f"Entity '{entity}' was not found. Available: {sorted(entities.keys())}")
        return [_serialize_doc(doc) for doc in entities[entity][:safe_limit]]

    client: MongoClient | None = None
    try:
        client = _create_mongo_client(uri, timeout_ms=5000)
        db = client[_extract_mongo_db_name(uri)]
        names = sorted(c for c in db.list_collection_names() if not c.startswith("system."))
        if entity not in names:
            raise ValueError(f"Entity '{entity}' was not found. Available: {names}")
        docs = db[entity].find().limit(safe_limit)
        return [_serialize_doc(doc) for doc in docs]
    finally:
        if client is not None:
            client.close()


def _get_nested(doc: dict[str, Any], path: str) -> tuple[bool, Any]:
    """Retrieve a dotted-path value from a nested dictionary."""
    curr: Any = doc
    for part in path.split("."):
        if isinstance(curr, dict) and part in curr:
            curr = curr[part]
        else:
            return False, None
    return True, curr


def _eval_expr(doc: dict[str, Any], expr: Any) -> Any:
    """Resolve '$field' references or return literal value."""
    if isinstance(expr, str) and expr.startswith("$"):
        _, val = _get_nested(doc, expr[1:])
        return val
    return expr


def _matches_condition(exists: bool, value: Any, cond: Any) -> bool:
    if not isinstance(cond, dict):
        if isinstance(value, list):
            return cond in value
        return exists and value == cond

    for op, expected in cond.items():
        if op == "$eq":
            if value != expected:
                return False
        elif op == "$ne":
            if value == expected:
                return False
        elif op == "$gt":
            if not (exists and value is not None and value > expected):
                return False
        elif op == "$gte":
            if not (exists and value is not None and value >= expected):
                return False
        elif op == "$lt":
            if not (exists and value is not None and value < expected):
                return False
        elif op == "$lte":
            if not (exists and value is not None and value <= expected):
                return False
        elif op == "$in":
            if isinstance(value, list):
                if not any(v in expected for v in value):
                    return False
            elif value not in expected:
                return False
        elif op == "$nin":
            if isinstance(value, list):
                if any(v in expected for v in value):
                    return False
            elif value in expected:
                return False
        elif op == "$exists":
            if exists != bool(expected):
                return False
        elif op == "$regex":
            flags = re.IGNORECASE if cond.get("$options", "") == "i" else 0
            text_val = str(value) if value is not None else ""
            if not re.search(str(expected), text_val, flags=flags):
                return False
        elif op == "$options":
            continue
        else:
            raise ValueError(f"Unsupported filter operator '{op}'")
    return True


def _matches_filter(doc: dict[str, Any], flt: dict[str, Any]) -> bool:
    if not flt:
        return True
    for key, expected in flt.items():
        if key == "$and":
            if not all(_matches_filter(doc, sub) for sub in expected):
                return False
        elif key == "$or":
            if not any(_matches_filter(doc, sub) for sub in expected):
                return False
        else:
            exists, val = _get_nested(doc, key)
            if not _matches_condition(exists, val, expected):
                return False
    return True


def _apply_projection(doc: dict[str, Any], projection: dict[str, Any]) -> dict[str, Any]:
    if not projection:
        return doc
    include_keys = [k for k, v in projection.items() if v]
    exclude_keys = [k for k, v in projection.items() if not v]
    if include_keys:
        out: dict[str, Any] = {}
        for k in include_keys:
            exists, val = _get_nested(doc, k)
            if exists:
                out[k] = val
        return out
    return {k: v for k, v in doc.items() if k not in exclude_keys}


def _apply_sort(docs: list[dict[str, Any]], sort_spec: Any) -> list[dict[str, Any]]:
    result = list(docs)
    pairs = list(sort_spec.items()) if isinstance(sort_spec, dict) else list(sort_spec)
    for field, direction in reversed(pairs):
        reverse = int(direction) < 0
        result.sort(
            key=lambda d: (
                _get_nested(d, field)[1] is None,
                _get_nested(d, field)[1] if _get_nested(d, field)[1] is not None else "",
            ),
            reverse=reverse,
        )
    return result


def _run_json_aggregation(docs: list[dict[str, Any]], pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    current = list(docs)
    for stage in pipeline:
        stage_name, spec = next(iter(stage.items()))
        if stage_name == "$match":
            current = [d for d in current if _matches_filter(d, spec)]
        elif stage_name == "$project":
            current = [_apply_projection(d, spec) for d in current]
        elif stage_name == "$addFields":
            updated = []
            for d in current:
                copy_d = dict(d)
                for k, expr in spec.items():
                    copy_d[k] = _eval_expr(copy_d, expr)
                updated.append(copy_d)
            current = updated
        elif stage_name == "$unwind":
            field = spec[1:] if isinstance(spec, str) and spec.startswith("$") else str(spec)
            unwound = []
            for d in current:
                exists, val = _get_nested(d, field)
                if exists and isinstance(val, list):
                    for item in val:
                        copy_d = dict(d)
                        copy_d[field] = item
                        unwound.append(copy_d)
            current = unwound
        elif stage_name == "$group":
            id_spec = spec.get("_id")
            groups: dict[Any, list[dict[str, Any]]] = {}
            for d in current:
                if id_spec is None:
                    g_key = None
                elif isinstance(id_spec, dict):
                    g_key = tuple((k, _eval_expr(d, v)) for k, v in sorted(id_spec.items()))
                else:
                    g_key = _eval_expr(d, id_spec)
                groups.setdefault(g_key, []).append(d)

            out_rows: list[dict[str, Any]] = []
            for g_key, items in groups.items():
                row: dict[str, Any] = {}
                if isinstance(id_spec, dict):
                    row["_id"] = dict(g_key)
                else:
                    row["_id"] = g_key
                for out_field, acc_spec in spec.items():
                    if out_field == "_id":
                        continue
                    acc_op, acc_arg = next(iter(acc_spec.items()))
                    if acc_op == "$sum":
                        if acc_arg == 1:
                            row[out_field] = len(items)
                        else:
                            vals = [_eval_expr(it, acc_arg) for it in items]
                            row[out_field] = sum(v for v in vals if isinstance(v, (int, float)))
                    elif acc_op == "$avg":
                        vals = [v for v in (_eval_expr(it, acc_arg) for it in items) if isinstance(v, (int, float))]
                        row[out_field] = round(sum(vals) / len(vals), 4) if vals else None
                    elif acc_op == "$min":
                        vals = [v for v in (_eval_expr(it, acc_arg) for it in items) if v is not None]
                        row[out_field] = min(vals) if vals else None
                    elif acc_op == "$max":
                        vals = [v for v in (_eval_expr(it, acc_arg) for it in items) if v is not None]
                        row[out_field] = max(vals) if vals else None
                    elif acc_op == "$count":
                        row[out_field] = len(items)
                out_rows.append(row)
            current = out_rows
        elif stage_name == "$sort":
            current = _apply_sort(current, spec)
        elif stage_name == "$limit":
            current = current[: int(spec)]
        elif stage_name == "$count":
            current = [{str(spec): len(current)}]
    return current


def execute_readonly_semi_structured(
    uri: str,
    query_spec: dict[str, Any],
    timeout_ms: int = 5000,
) -> tuple[list[dict[str, Any]], float]:
    """Execute a pre-validated read-only query against MongoDB, JSON/JSONL, or bridge source."""
    if is_bridge_uri(uri):
        res = get_bridge_registry().call(
            uri,
            "semi_execute",
            {"query_spec": query_spec, "timeout_ms": timeout_ms},
        )
        return list(res.get("rows") or []), float(res.get("elapsed_ms") or 0.0)
    collection = query_spec["collection"]
    operation = query_spec["operation"]
    start = time.perf_counter()

    if _is_json_source(uri):
        entities = _load_semi_json_entities(uri)
        if collection not in entities:
            raise ValueError(f"Collection '{collection}' not found.")
        docs = entities[collection]
        if operation == "count_documents":
            flt = query_spec.get("filter", {})
            count = sum(1 for d in docs if _matches_filter(d, flt))
            rows = [{"count": count}]
        elif operation == "find":
            flt = query_spec.get("filter", {})
            matched = [d for d in docs if _matches_filter(d, flt)]
            if query_spec.get("sort"):
                matched = _apply_sort(matched, query_spec["sort"])
            matched = matched[: int(query_spec.get("limit", 100))]
            if query_spec.get("projection"):
                matched = [_apply_projection(d, query_spec["projection"]) for d in matched]
            rows = [_serialize_doc(d) for d in matched]
        elif operation == "aggregate":
            rows = [_serialize_doc(d) for d in _run_json_aggregation(docs, query_spec["pipeline"])]
        else:
            raise ValueError(f"Unsupported operation '{operation}'")
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return rows, elapsed_ms

    client: MongoClient | None = None
    try:
        client = _create_mongo_client(uri, timeout_ms=timeout_ms)
        db = client[_extract_mongo_db_name(uri)]
        coll = db[collection]
        if operation == "count_documents":
            count = coll.count_documents(query_spec.get("filter", {}), maxTimeMS=timeout_ms)
            rows = [{"count": count}]
        elif operation == "find":
            cursor = coll.find(
                query_spec.get("filter", {}),
                query_spec.get("projection"),
                max_time_ms=timeout_ms,
            )
            if query_spec.get("sort"):
                cursor = cursor.sort([(f, int(d)) for f, d in query_spec["sort"]])
            cursor = cursor.limit(int(query_spec.get("limit", 100)))
            rows = [_serialize_doc(doc) for doc in cursor]
        elif operation == "aggregate":
            cursor = coll.aggregate(query_spec["pipeline"], maxTimeMS=timeout_ms)
            rows = [_serialize_doc(doc) for doc in cursor]
        else:
            raise ValueError(f"Unsupported operation '{operation}'")
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return rows, elapsed_ms
    finally:
        if client is not None:
            client.close()
