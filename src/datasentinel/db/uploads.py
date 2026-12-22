"""Direct file upload helpers for CSV, SQLite (.db/.sqlite), and JSON/JSONL snapshots."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import secrets
import sqlite3
import tempfile
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import quote, urlparse

from datasentinel.auth import get_current_user_id
from datasentinel.db.audit import delete_uploaded_file, get_uploaded_file, save_uploaded_file

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
_SQLITE_MAGIC = b"SQLite format 3\x00"
_UPLOAD_LOCK = Lock()


def is_uploaded_uri(uri: str) -> bool:
    return (uri or "").strip().startswith("upload://")


def parse_uploaded_uri(uri: str) -> tuple[str, str]:
    parsed = urlparse((uri or "").strip())
    file_id = parsed.netloc.strip()
    filename = parsed.path.lstrip("/").strip() or "uploaded_source"
    if not file_id:
        raise ValueError(f"Invalid upload URI: {uri}")
    return file_id, filename


def mask_uploaded_uri(uri: str) -> str:
    try:
        _fid, filename = parse_uploaded_uri(uri)
        return f"uploaded: {filename}"
    except Exception:
        return uri


def _sanitize_ident(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", (raw or "").strip()).strip("_").lower()
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"c_{cleaned}"
    return cleaned[:60]


def _infer_col_type(values: list[str]) -> str:
    non_empty = [v.strip() for v in values if v is not None and v.strip() != ""]
    if not non_empty:
        return "TEXT"
    all_int = True
    all_float = True
    for val in non_empty[:200]:
        try:
            int(val)
        except ValueError:
            all_int = False
        try:
            float(val)
        except ValueError:
            all_float = False
            break
    if all_int:
        return "INTEGER"
    if all_float:
        return "REAL"
    return "TEXT"


def _coerce_value(raw: str | None, col_type: str) -> Any:
    if raw is None or raw.strip() == "":
        return None
    s = raw.strip()
    if col_type == "INTEGER":
        try:
            return int(s)
        except ValueError:
            return s
    if col_type == "REAL":
        try:
            return float(s)
        except ValueError:
            return s
    return raw


def convert_csv_to_sqlite_bytes(raw_bytes: bytes, filename: str) -> bytes:
    """Parse a CSV file into a clean read-only-ready SQLite database binary."""
    text_data = raw_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text_data))
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if len(rows) < 2:
        raise ValueError("CSV must contain a header row and at least 1 data row.")

    headers_raw = rows[0]
    data_rows = rows[1:]
    seen_cols: dict[str, int] = {}
    cols: list[str] = []
    for idx, h in enumerate(headers_raw):
        base = _sanitize_ident(h, f"col_{idx + 1}")
        count = seen_cols.get(base, 0) + 1
        seen_cols[base] = count
        cols.append(base if count == 1 else f"{base}_{count}")

    col_types: list[str] = []
    for idx in range(len(cols)):
        sample_vals = [r[idx] if idx < len(r) else "" for r in data_rows[:250]]
        col_types.append(_infer_col_type(sample_vals))

    table_name = _sanitize_ident(Path(filename).stem, "uploaded_table")
    fd, tmp_name = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        conn = sqlite3.connect(tmp_path)
        try:
            col_defs = ", ".join(f'"{c}" {t}' for c, t in zip(cols, col_types))
            conn.execute(f'CREATE TABLE "{table_name}" ({col_defs})')
            placeholders = ", ".join(["?"] * len(cols))
            quoted_cols = ", ".join(f'"{c}"' for c in cols)
            insert_sql = f'INSERT INTO "{table_name}" ({quoted_cols}) VALUES ({placeholders})'
            batch = [
                tuple(
                    _coerce_value(r[i] if i < len(r) else None, col_types[i])
                    for i in range(len(cols))
                )
                for r in data_rows
            ]
            conn.executemany(insert_sql, batch)
            conn.commit()
        finally:
            conn.close()
        return tmp_path.read_bytes()
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def prepare_and_store_upload(
    filename: str,
    raw_bytes: bytes,
    user_id: str | None = None,
) -> tuple[str, str]:
    """Validate/convert an uploaded file, store it per-user, and return (source_type, upload:// URI)."""
    clean_name = Path(filename or "upload").name
    if not raw_bytes:
        raise ValueError("Uploaded file is empty.")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"Uploaded file exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.")

    ext = Path(clean_name).suffix.lower()
    if ext == ".csv":
        payload = convert_csv_to_sqlite_bytes(raw_bytes, clean_name)
        source_type = "structured"
    elif ext in {".db", ".sqlite", ".sqlite3"}:
        if len(raw_bytes) < len(_SQLITE_MAGIC) or raw_bytes[: len(_SQLITE_MAGIC)] != _SQLITE_MAGIC:
            raise ValueError("Uploaded file is not a valid SQLite 3 database.")
        payload = raw_bytes
        source_type = "structured"
    elif ext in {".json", ".jsonl"}:
        # Validate JSON / JSONL syntax up front
        text_data = raw_bytes.decode("utf-8-sig")
        if ext == ".jsonl":
            records = [json.loads(line) for line in text_data.splitlines() if line.strip()]
            if not records:
                raise ValueError("Uploaded JSONL file has no records.")
        else:
            parsed = json.loads(text_data)
            if not isinstance(parsed, (list, dict)):
                raise ValueError("Uploaded JSON must be an array or object.")
        payload = raw_bytes
        source_type = "semi_structured"
    else:
        raise ValueError("Unsupported file type. Upload .csv, .db, .sqlite, .sqlite3, .json, or .jsonl.")

    file_id = f"f-{secrets.token_hex(6)}"
    save_uploaded_file(file_id, clean_name, source_type, payload, user_id=user_id)
    return source_type, f"upload://{file_id}/{quote(clean_name)}"


def resolve_uploaded_sqlite_uri(uri: str) -> str:
    """Materialize an uploaded SQLite/CSV-derived DB into a read-only local cache URI."""
    file_id, _filename = parse_uploaded_uri(uri)
    uid = get_current_user_id()
    uid_dir = uid or "anon"
    cache_dir = Path(tempfile.gettempdir()) / "datasentinel_uploads" / uid_dir
    cache_path = cache_dir / f"{file_id}.db"

    with _UPLOAD_LOCK:
        if not cache_path.exists() or cache_path.stat().st_size < len(_SQLITE_MAGIC):
            record = get_uploaded_file(file_id, user_id=uid)
            if not record:
                raise FileNotFoundError(f"Uploaded file '{file_id}' was not found for this account.")
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = cache_dir / f"{file_id}.tmp"
            tmp_path.write_bytes(record["raw_bytes"])
            os.replace(tmp_path, cache_path)

    return f"sqlite:///file:{quote(cache_path.resolve().as_posix())}?mode=ro&uri=true"


def load_uploaded_json_entities(uri: str) -> dict[str, list[dict[str, Any]]]:
    """Load an uploaded .json or .jsonl file into semi-structured entity dictionaries."""
    file_id, filename = parse_uploaded_uri(uri)
    uid = get_current_user_id()
    record = get_uploaded_file(file_id, user_id=uid)
    if not record:
        raise FileNotFoundError(f"Uploaded file '{file_id}' was not found for this account.")

    raw_name = record.get("filename") or filename
    ext = Path(raw_name).suffix.lower()
    stem = _sanitize_ident(Path(raw_name).stem, "records")
    text_data = record["raw_bytes"].decode("utf-8-sig")

    if ext == ".jsonl":
        docs = [json.loads(line) for line in text_data.splitlines() if line.strip()]
        return {stem: [r if isinstance(r, dict) else {"value": r} for r in docs]}

    parsed = json.loads(text_data)
    if isinstance(parsed, list):
        return {stem: [r if isinstance(r, dict) else {"value": r} for r in parsed]}
    if isinstance(parsed, dict):
        list_keys = {
            str(k): [r if isinstance(r, dict) else {"value": r} for r in v]
            for k, v in parsed.items()
            if isinstance(v, list) and v and all(isinstance(item, dict) for item in v[:5])
        }
        if list_keys:
            return list_keys
        return {stem: [parsed]}
    return {stem: [{"value": parsed}]}


def remove_uploaded_uri(uri: str) -> None:
    """Clean up DB storage and cached temp file when removing an uploaded source."""
    if not is_uploaded_uri(uri):
        return
    try:
        file_id, _ = parse_uploaded_uri(uri)
    except Exception:
        return
    uid = get_current_user_id()
    delete_uploaded_file(file_id, user_id=uid)
    cache_path = Path(tempfile.gettempdir()) / "datasentinel_uploads" / (uid or "anon") / f"{file_id}.db"
    if cache_path.exists():
        try:
            cache_path.unlink()
        except OSError:
            pass
