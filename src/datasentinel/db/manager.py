"""Runtime plug-and-play multi-source Connection Manager for Structured, Semi-Structured, and Vector DBs."""

import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from datasentinel.auth import get_current_user_id
from datasentinel.config import get_settings
from datasentinel.db.audit import (
    invalidate_semantic_cache,
    load_saved_sources,
    replace_saved_sources,
)
from datasentinel.db.bridge import get_bridge_registry, is_bridge_uri
from datasentinel.db.uploads import is_uploaded_uri, prepare_and_store_upload, remove_uploaded_uri
from datasentinel.db.semi_structured import (
    execute_readonly_semi_structured,
    get_semi_structured_schema,
    get_semi_structured_summary,
    mask_semi_uri,
    preview_semi_structured_entity,
    test_semi_structured_connection,
)
from datasentinel.db.structured import (
    clear_engine_cache,
    detect_dialect,
    execute_readonly_sql,
    get_structured_schema,
    get_structured_summary,
    mask_uri,
    preview_structured_entity,
    test_structured_connection,
)
from datasentinel.db.vector_store import (
    get_vector_summary,
    preview_vector_chunks,
    test_vector_connection,
)


@dataclass
class ActiveConnections:
    """Primary active external connection configurations for backward compatibility."""

    structured_name: str
    structured_uri: str
    semi_structured_name: str
    semi_structured_uri: str
    vector_name: str
    vector_write_uri: str
    vector_ro_uri: str
    vector_table_name: str


@dataclass
class SourceConfig:
    """Single registered external data source (multiple allowed per type)."""

    id: str
    source_type: str  # "structured" | "semi_structured" | "unstructured"
    name: str
    uri: str
    department: str = ""
    ro_uri: str = ""
    table_name: str = "datasentinel_embeddings"
    included: bool = True

    @property
    def display_name(self) -> str:
        return f"{self.name} ({self.department})" if self.department else self.name


class ConnectionManager:
    """Thread-safe multi-source registry for Structured, Semi-Structured, and Vector DBs."""

    def __init__(self, persist: bool = True, user_id: str = "") -> None:
        settings = get_settings()
        self._user_id = (user_id or "").strip()
        self._lock = Lock()
        self._schema_lock = Lock()
        self._schema_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
        self._schema_ttl_seconds = 120.0
        self._persist = persist
        self._seq = 0
        self._sources: list[SourceConfig] = []
        self._state = ActiveConnections(
            structured_name=(
                "External Structured Source"
                if self._user_id
                else (settings.structured_name.strip() or "External Structured Source")
            ),
            structured_uri="" if self._user_id else settings.structured_uri.strip(),
            semi_structured_name=(
                "External Semi-Structured Source"
                if self._user_id
                else (settings.semi_structured_name.strip() or "External Semi-Structured Source")
            ),
            semi_structured_uri="" if self._user_id else settings.semi_structured_uri.strip(),
            vector_name="",
            vector_write_uri="",
            vector_ro_uri="",
            vector_table_name="datasentinel_embeddings",
        )
        if self._persist:
            try:
                for row in load_saved_sources(user_id=self._user_id):
                    src = SourceConfig(
                        id=str(row["id"]),
                        source_type=str(row["source_type"]),
                        name=str(row["name"]),
                        uri=str(row["uri"]),
                        department=str(row.get("department") or ""),
                        ro_uri=str(row.get("ro_uri") or ""),
                        table_name=str(row.get("table_name") or "datasentinel_embeddings"),
                        included=bool(row.get("included", 1)),
                    )
                    self._sources.append(src)
                    if "-" in src.id:
                        try:
                            self._seq = max(self._seq, int(src.id.rsplit("-", 1)[-1]))
                        except ValueError:
                            pass
            except Exception:
                pass

        if self._state.structured_uri and not any(
            s.source_type == "structured" and s.uri == self._state.structured_uri
            for s in self._sources
        ):
            self._sources.append(
                SourceConfig(
                    id=self._next_id("structured"),
                    source_type="structured",
                    name=self._state.structured_name,
                    uri=self._state.structured_uri,
                )
            )
        if self._state.semi_structured_uri and not any(
            s.source_type == "semi_structured" and s.uri == self._state.semi_structured_uri
            for s in self._sources
        ):
            self._sources.append(
                SourceConfig(
                    id=self._next_id("semi_structured"),
                    source_type="semi_structured",
                    name=self._state.semi_structured_name,
                    uri=self._state.semi_structured_uri,
                )
            )
        if self._sources:
            self._sync_legacy_state_locked()

    def _next_id(self, source_type: str) -> str:
        self._seq += 1
        prefix = {
            "structured": "sql",
            "semi_structured": "semi",
            "unstructured": "vec",
        }.get(source_type, "src")
        return f"{prefix}-{self._seq}"

    def _persist_locked(self) -> None:
        if not self._persist:
            return
        replace_saved_sources(
            [
                {
                    "id": s.id,
                    "source_type": s.source_type,
                    "name": s.name,
                    "uri": s.uri,
                    "department": s.department,
                    "ro_uri": s.ro_uri,
                    "table_name": s.table_name,
                    "included": s.included,
                }
                for s in self._sources
            ],
            user_id=self._user_id,
        )

    def invalidate_schema_cache(self, source_type: str | None = None) -> None:
        """Clear cached schemas (called when sources change or TTL expires)."""
        with self._schema_lock:
            if source_type is None:
                self._schema_cache.clear()
            else:
                stale = [k for k in self._schema_cache if k[0] == source_type]
                for k in stale:
                    del self._schema_cache[k]
        if self._persist:
            try:
                invalidate_semantic_cache()
            except Exception:
                pass

    def clear_all(self) -> None:
        """Reset all registered sources (primarily used by test fixtures)."""
        with self._lock:
            self._sources.clear()
            self._seq = 0
            self._state.structured_name = "External Structured Source"
            self._state.structured_uri = ""
            self._state.semi_structured_name = "External Semi-Structured Source"
            self._state.semi_structured_uri = ""
            self._state.vector_name = ""
            self._state.vector_write_uri = ""
            self._state.vector_ro_uri = ""
            self._state.vector_table_name = "datasentinel_embeddings"
            self._persist_locked()
        self.invalidate_schema_cache()
        clear_engine_cache()
        if not self._user_id:
            with _MANAGERS_LOCK:
                _USER_MANAGERS.clear()

    def _sync_legacy_state_locked(self) -> None:
        """Keep legacy single-slot ActiveConnections synced to primary/included sources."""
        def _pick(stype: str) -> SourceConfig | None:
            typed = [s for s in self._sources if s.source_type == stype]
            for s in typed:
                if s.included:
                    return s
            return typed[0] if typed else None

        s_src = _pick("structured")
        self._state.structured_name = s_src.name if s_src else "External Structured Source"
        self._state.structured_uri = s_src.uri if s_src else ""

        m_src = _pick("semi_structured")
        self._state.semi_structured_name = m_src.name if m_src else "External Semi-Structured Source"
        self._state.semi_structured_uri = m_src.uri if m_src else ""

        v_src = _pick("unstructured")
        self._state.vector_name = v_src.name if v_src else ""
        self._state.vector_write_uri = v_src.uri if v_src else ""
        self._state.vector_ro_uri = (v_src.ro_uri or v_src.uri) if v_src else ""
        self._state.vector_table_name = v_src.table_name if v_src else "datasentinel_embeddings"

    def get_active(self) -> ActiveConnections:
        with self._lock:
            return ActiveConnections(
                structured_name=self._state.structured_name,
                structured_uri=self._state.structured_uri,
                semi_structured_name=self._state.semi_structured_name,
                semi_structured_uri=self._state.semi_structured_uri,
                vector_name=self._state.vector_name,
                vector_write_uri=self._state.vector_write_uri,
                vector_ro_uri=self._state.vector_ro_uri,
                vector_table_name=self._state.vector_table_name,
            )

    def _virtual_sources_from_active(self, active: ActiveConnections) -> list[SourceConfig]:
        """Bridge tests that monkeypatch get_active() without registering into _sources."""
        virtual: list[SourceConfig] = []
        with self._lock:
            registered_types = {s.source_type for s in self._sources}
        if "structured" not in registered_types and active.structured_uri:
            virtual.append(
                SourceConfig(
                    id="sql-active",
                    source_type="structured",
                    name=active.structured_name,
                    uri=active.structured_uri,
                )
            )
        if "semi_structured" not in registered_types and active.semi_structured_uri:
            virtual.append(
                SourceConfig(
                    id="semi-active",
                    source_type="semi_structured",
                    name=active.semi_structured_name,
                    uri=active.semi_structured_uri,
                )
            )
        if "unstructured" not in registered_types and (active.vector_ro_uri or active.vector_write_uri):
            virtual.append(
                SourceConfig(
                    id="vec-active",
                    source_type="unstructured",
                    name=active.vector_name or "PostgreSQL pgvector Store",
                    uri=active.vector_write_uri,
                    ro_uri=active.vector_ro_uri or active.vector_write_uri,
                    table_name=active.vector_table_name,
                )
            )
        return virtual

    def list_sources(
        self,
        source_type: str | None = None,
        included_only: bool = False,
    ) -> list[SourceConfig]:
        """Return copies of registered sources (including live bridge and legacy active entries)."""
        active = self.get_active()
        with self._lock:
            items = [SourceConfig(**vars(s)) for s in self._sources]
        items.extend(self._virtual_sources_from_active(active))
        for b in get_bridge_registry().get_sources_for_user(self._user_id):
            items.append(
                SourceConfig(
                    id=b["id"],
                    source_type=b["source_type"],
                    name=b["name"],
                    uri=b["uri"],
                    department=b["department"],
                    included=b["included"],
                )
            )
        if source_type:
            items = [s for s in items if s.source_type == source_type]
        if included_only:
            items = [s for s in items if s.included]
        return items

    def get_source(
        self,
        source_type: str,
        source_id: str | None = None,
    ) -> SourceConfig | None:
        """Resolve a specific source by ID, or fall back to primary included/connected source."""
        items = self.list_sources(source_type=source_type)
        if source_id:
            for item in items:
                if item.id == source_id:
                    return item
            raise ValueError(f"Source '{source_id}' not found in '{source_type}'.")
        for item in items:
            if item.included:
                return item
        return items[0] if items else None

    def set_source_included(self, source_id: str, included: bool) -> dict[str, Any]:
        """Include or exclude a registered source from Multi-Agent queries."""
        if source_id.startswith("bridge-"):
            updated = get_bridge_registry().set_source_included(self._user_id, source_id, included)
            if updated is not None:
                self.invalidate_schema_cache()
                return self._serialize_source(
                    SourceConfig(
                        id=updated["id"],
                        source_type=updated["source_type"],
                        name=updated["name"],
                        uri=updated["uri"],
                        department=updated["department"],
                        included=updated["included"],
                    )
                )
            raise ValueError(f"Source '{source_id}' not found.")
        with self._lock:
            for src in self._sources:
                if src.id == source_id:
                    src.included = included
                    self._sync_legacy_state_locked()
                    self._persist_locked()
                    self.invalidate_schema_cache()
                    return self._serialize_source(src)
        raise ValueError(f"Source '{source_id}' not found.")

    def remove_source(self, source_id: str) -> bool:
        """Disconnect and remove a specific registered source by ID."""
        if source_id.startswith("bridge-"):
            removed_bridge = get_bridge_registry().remove_source(self._user_id, source_id)
            if removed_bridge:
                self.invalidate_schema_cache()
            return removed_bridge
        removed_uris: list[str] = []
        with self._lock:
            before = len(self._sources)
            kept: list[SourceConfig] = []
            for s in self._sources:
                if s.id == source_id:
                    removed_uris.append(s.uri)
                else:
                    kept.append(s)
            self._sources = kept
            removed = len(self._sources) < before
            if removed:
                self._sync_legacy_state_locked()
                self._persist_locked()
        for u in removed_uris:
            remove_uploaded_uri(u)
        if removed:
            self.invalidate_schema_cache()
            clear_engine_cache()
        return removed

    def clear_source_type(self, source_type: str) -> int:
        """Disconnect all registered sources for a given type."""
        removed_uris: list[str] = []
        with self._lock:
            before = len(self._sources)
            kept: list[SourceConfig] = []
            for s in self._sources:
                if s.source_type == source_type:
                    removed_uris.append(s.uri)
                else:
                    kept.append(s)
            self._sources = kept
            removed = before - len(self._sources)
            if removed:
                self._sync_legacy_state_locked()
                self._persist_locked()
        for u in removed_uris:
            remove_uploaded_uri(u)
        if removed:
            self.invalidate_schema_cache(source_type)
            if source_type == "structured":
                clear_engine_cache()
        return removed

    def _serialize_source(self, src: SourceConfig) -> dict[str, Any]:
        if src.source_type == "structured":
            masked = mask_uri(src.uri)
            extra: dict[str, Any] = {"dialect": detect_dialect(src.uri)}
        elif src.source_type == "semi_structured":
            masked = mask_semi_uri(src.uri)
            if is_bridge_uri(src.uri):
                meta = get_bridge_registry().get_source_meta(src.uri) or {}
                kind = str(meta.get("kind") or "json")
            elif src.uri.startswith(("json://", "http://", "https://")) or is_uploaded_uri(src.uri):
                kind = "json"
            else:
                kind = "mongodb"
            extra = {"kind": kind}
        else:
            masked = mask_uri(src.ro_uri or src.uri)
            extra = {"table_name": src.table_name}

        return {
            "id": src.id,
            "source_type": src.source_type,
            "name": src.name,
            "department": src.department,
            "display_name": src.display_name,
            "included": src.included,
            "masked_uri": masked,
            **extra,
        }

    def add_uploaded_source(
        self,
        name: str,
        filename: str,
        raw_bytes: bytes,
        department: str = "",
        included: bool = True,
    ) -> dict[str, Any]:
        """Store an uploaded .csv/.db/.sqlite/.json/.jsonl file and register it as a live source."""
        source_type, upload_uri = prepare_and_store_upload(
            filename=filename,
            raw_bytes=raw_bytes,
            user_id=self._user_id,
        )
        clean_name = name.strip() or Path(filename).stem or "Uploaded Dataset"
        if source_type == "structured":
            result = self.set_structured(clean_name, upload_uri, department=department, included=included)
        else:
            result = self.set_semi_structured(clean_name, upload_uri, department=department, included=included)
        if not result.get("connected"):
            remove_uploaded_uri(upload_uri)
        return result

    def describe_connections(self) -> dict[str, Any]:
        struct_list = [self._serialize_source(s) for s in self.list_sources("structured")]
        semi_list = [self._serialize_source(s) for s in self.list_sources("semi_structured")]
        vec_list = [self._serialize_source(s) for s in self.list_sources("unstructured")]

        active = self.get_active()
        has_struct = bool(struct_list)
        has_semi = bool(semi_list)
        has_vec = bool(vec_list)
        all_sources = struct_list + semi_list + vec_list
        included_sources = [s for s in all_sources if s.get("included", True)]

        return {
            "structured": {
                "connected": has_struct,
                "status": "configured" if has_struct else "not_connected",
                "name": active.structured_name if has_struct else "",
                "dialect": detect_dialect(active.structured_uri) if has_struct else "",
                "masked_uri": mask_uri(active.structured_uri) if has_struct else "",
                "source_count": len(struct_list),
                "included_count": sum(1 for s in struct_list if s["included"]),
                "sources": struct_list,
            },
            "semi_structured": {
                "connected": has_semi,
                "status": "configured" if has_semi else "not_connected",
                "name": active.semi_structured_name if has_semi else "",
                "masked_uri": mask_semi_uri(active.semi_structured_uri) if has_semi else "",
                "source_count": len(semi_list),
                "included_count": sum(1 for s in semi_list if s["included"]),
                "sources": semi_list,
            },
            "unstructured": {
                "connected": has_vec,
                "status": "configured" if has_vec else "not_connected",
                "name": active.vector_name if has_vec else "",
                "table_name": active.vector_table_name if has_vec else "",
                "masked_uri": mask_uri(active.vector_ro_uri or active.vector_write_uri)
                if has_vec
                else "",
                "source_count": len(vec_list),
                "included_count": sum(1 for s in vec_list if s["included"]),
                "sources": vec_list,
            },
            "all_sources": all_sources,
            "included_sources": included_sources,
        }

    def set_structured(
        self,
        name: str,
        uri: str,
        department: str = "",
        included: bool = True,
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        check = test_structured_connection(uri)
        if not check["connected"]:
            return check
        clean_uri = uri.strip()
        clean_name = name.strip() or "External Structured Source"
        clean_dept = department.strip()
        with self._lock:
            if replace_existing:
                self._sources = [s for s in self._sources if s.source_type != "structured"]
            existing = next(
                (s for s in self._sources if s.source_type == "structured" and s.uri == clean_uri),
                None,
            )
            if existing is not None:
                existing.name = clean_name
                existing.department = clean_dept
                existing.included = included
                entry = existing
            else:
                entry = SourceConfig(
                    id=self._next_id("structured"),
                    source_type="structured",
                    name=clean_name,
                    department=clean_dept,
                    uri=clean_uri,
                    included=included,
                )
                self._sources.append(entry)
            self._sync_legacy_state_locked()
            self._persist_locked()
        self.invalidate_schema_cache("structured")
        clear_engine_cache()
        return {
            **check,
            "id": entry.id,
            "name": entry.name,
            "department": entry.department,
            "included": entry.included,
        }

    def set_semi_structured(
        self,
        name: str,
        uri: str,
        department: str = "",
        included: bool = True,
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        check = test_semi_structured_connection(uri)
        if not check["connected"]:
            return check
        clean_uri = uri.strip()
        clean_name = name.strip() or "External Semi-Structured Source"
        clean_dept = department.strip()
        with self._lock:
            if replace_existing:
                self._sources = [s for s in self._sources if s.source_type != "semi_structured"]
            existing = next(
                (
                    s
                    for s in self._sources
                    if s.source_type == "semi_structured" and s.uri == clean_uri
                ),
                None,
            )
            if existing is not None:
                existing.name = clean_name
                existing.department = clean_dept
                existing.included = included
                entry = existing
            else:
                entry = SourceConfig(
                    id=self._next_id("semi_structured"),
                    source_type="semi_structured",
                    name=clean_name,
                    department=clean_dept,
                    uri=clean_uri,
                    included=included,
                )
                self._sources.append(entry)
            self._sync_legacy_state_locked()
            self._persist_locked()
        self.invalidate_schema_cache("semi_structured")
        return {
            **check,
            "id": entry.id,
            "name": entry.name,
            "department": entry.department,
            "included": entry.included,
        }

    def set_vector(
        self,
        name: str,
        write_uri: str,
        ro_uri: str = "",
        table_name: str = "datasentinel_embeddings",
        department: str = "",
        included: bool = True,
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        clean_table = table_name.strip() or "datasentinel_embeddings"
        clean_write = write_uri.strip()
        check = test_vector_connection(clean_write, table_name=clean_table)
        if not check["connected"]:
            return check
        clean_ro = ro_uri.strip() or clean_write
        if clean_ro != clean_write:
            ro_check = test_vector_connection(clean_ro, table_name=clean_table)
            if not ro_check["connected"]:
                return {**ro_check, "error": f"Read-only vector URI check failed: {ro_check['error']}"}
        clean_name = name.strip() or "PostgreSQL pgvector Store"
        clean_dept = department.strip()
        with self._lock:
            if replace_existing:
                self._sources = [s for s in self._sources if s.source_type != "unstructured"]
            existing = next(
                (
                    s
                    for s in self._sources
                    if s.source_type == "unstructured"
                    and s.uri == clean_write
                    and s.table_name == clean_table
                ),
                None,
            )
            if existing is not None:
                existing.name = clean_name
                existing.department = clean_dept
                existing.ro_uri = clean_ro
                existing.included = included
                entry = existing
            else:
                entry = SourceConfig(
                    id=self._next_id("unstructured"),
                    source_type="unstructured",
                    name=clean_name,
                    department=clean_dept,
                    uri=clean_write,
                    ro_uri=clean_ro,
                    table_name=clean_table,
                    included=included,
                )
                self._sources.append(entry)
            self._sync_legacy_state_locked()
            self._persist_locked()
        return {
            **check,
            "id": entry.id,
            "name": entry.name,
            "department": entry.department,
            "included": entry.included,
        }

    def structured_summary(self, source_id: str | None = None) -> dict[str, Any]:
        sources = self.list_sources("structured")
        if source_id:
            src = self.get_source("structured", source_id=source_id)
            sources = [src] if src else []
        if not sources:
            return {
                "name": "",
                "connected": False,
                "status": "not_connected",
                "dialect": "",
                "masked_uri": "",
                "entities": {},
                "sources": [],
                "source_count": 0,
                "included_count": 0,
                "error": None,
            }

        per_source: list[dict[str, Any]] = []
        merged_entities: dict[str, int] = {}
        for src in sources:
            summary = get_structured_summary(src.uri)
            item = {
                "id": src.id,
                "name": src.name,
                "department": src.department,
                "display_name": src.display_name,
                "included": src.included,
                "status": "connected" if summary["connected"] else "error",
                **summary,
            }
            per_source.append(item)
            if src.included and summary["connected"]:
                for ent, cnt in summary.get("entities", {}).items():
                    merged_entities[ent] = merged_entities.get(ent, 0) + int(cnt)

        primary = next((s for s in per_source if s.get("included") and s.get("connected")), per_source[0])
        any_connected = any(s.get("connected") for s in per_source)
        return {
            "name": primary["name"],
            "connected": any_connected,
            "status": "connected" if any_connected else "error",
            "dialect": primary.get("dialect", ""),
            "masked_uri": primary.get("masked_uri", ""),
            "entities": merged_entities or primary.get("entities", {}),
            "error": primary.get("error"),
            "source_count": len(per_source),
            "included_count": sum(1 for s in per_source if s.get("included")),
            "sources": per_source,
        }

    def semi_structured_summary(self, source_id: str | None = None) -> dict[str, Any]:
        sources = self.list_sources("semi_structured")
        if source_id:
            src = self.get_source("semi_structured", source_id=source_id)
            sources = [src] if src else []
        if not sources:
            return {
                "name": "",
                "connected": False,
                "status": "not_connected",
                "kind": "",
                "masked_uri": "",
                "entities": {},
                "sources": [],
                "source_count": 0,
                "included_count": 0,
                "error": None,
            }

        per_source: list[dict[str, Any]] = []
        merged_entities: dict[str, int] = {}
        for src in sources:
            summary = get_semi_structured_summary(src.uri)
            item = {
                "id": src.id,
                "name": src.name,
                "department": src.department,
                "display_name": src.display_name,
                "included": src.included,
                "status": "connected" if summary["connected"] else "error",
                **summary,
            }
            per_source.append(item)
            if src.included and summary["connected"]:
                for ent, cnt in summary.get("entities", {}).items():
                    merged_entities[ent] = merged_entities.get(ent, 0) + int(cnt)

        primary = next((s for s in per_source if s.get("included") and s.get("connected")), per_source[0])
        any_connected = any(s.get("connected") for s in per_source)
        return {
            "name": primary["name"],
            "connected": any_connected,
            "status": "connected" if any_connected else "error",
            "kind": primary.get("kind", ""),
            "masked_uri": primary.get("masked_uri", ""),
            "entities": merged_entities or primary.get("entities", {}),
            "error": primary.get("error"),
            "source_count": len(per_source),
            "included_count": sum(1 for s in per_source if s.get("included")),
            "sources": per_source,
        }

    def vector_summary(self, source_id: str | None = None) -> dict[str, Any]:
        sources = self.list_sources("unstructured")
        if source_id:
            src = self.get_source("unstructured", source_id=source_id)
            sources = [src] if src else []
        if not sources:
            return {
                "name": "",
                "connected": False,
                "status": "not_connected",
                "pgvector_enabled": False,
                "pgvector_version": None,
                "table_exists": False,
                "table_name": "datasentinel_embeddings",
                "chunk_count": 0,
                "masked_uri": "",
                "sources": [],
                "source_count": 0,
                "included_count": 0,
                "error": None,
            }

        per_source: list[dict[str, Any]] = []
        total_chunks = 0
        for src in sources:
            target_uri = src.ro_uri or src.uri
            summary = get_vector_summary(target_uri, table_name=src.table_name)
            item = {
                "id": src.id,
                "name": src.name,
                "department": src.department,
                "display_name": src.display_name,
                "included": src.included,
                "status": "connected" if summary["connected"] else "error",
                **summary,
            }
            per_source.append(item)
            if src.included and summary["connected"]:
                total_chunks += int(summary.get("chunk_count", 0))

        primary = next((s for s in per_source if s.get("included") and s.get("connected")), per_source[0])
        any_connected = any(s.get("connected") for s in per_source)
        return {
            "name": primary["name"],
            "connected": any_connected,
            "status": "connected" if any_connected else "error",
            "pgvector_enabled": primary.get("pgvector_enabled", False),
            "pgvector_version": primary.get("pgvector_version"),
            "table_exists": primary.get("table_exists", False),
            "table_name": primary.get("table_name", "datasentinel_embeddings"),
            "chunk_count": total_chunks or primary.get("chunk_count", 0),
            "masked_uri": primary.get("masked_uri", ""),
            "error": primary.get("error"),
            "source_count": len(per_source),
            "included_count": sum(1 for s in per_source if s.get("included")),
            "sources": per_source,
        }

    def structured_schema(self, source_id: str | None = None) -> dict[str, Any]:
        src = self.get_source("structured", source_id=source_id)
        if not src:
            raise ValueError("No external Structured source is connected.")
        cache_key = ("structured", src.id, src.uri)
        now = time.monotonic()
        with self._schema_lock:
            cached = self._schema_cache.get(cache_key)
            if cached and (now - cached[0]) < self._schema_ttl_seconds:
                return dict(cached[1])
        schema_data = {
            "source_id": src.id,
            "name": src.name,
            "department": src.department,
            **get_structured_schema(src.uri),
        }
        with self._schema_lock:
            self._schema_cache[cache_key] = (time.monotonic(), schema_data)
        return dict(schema_data)

    def semi_structured_schema(self, source_id: str | None = None) -> dict[str, Any]:
        src = self.get_source("semi_structured", source_id=source_id)
        if not src:
            raise ValueError("No external Semi-Structured source is connected.")
        cache_key = ("semi_structured", src.id, src.uri)
        now = time.monotonic()
        with self._schema_lock:
            cached = self._schema_cache.get(cache_key)
            if cached and (now - cached[0]) < self._schema_ttl_seconds:
                return dict(cached[1])
        schema_data = {
            "source_id": src.id,
            "name": src.name,
            "department": src.department,
            **get_semi_structured_schema(src.uri),
        }
        with self._schema_lock:
            self._schema_cache[cache_key] = (time.monotonic(), schema_data)
        return dict(schema_data)

    def preview_structured(
        self,
        entity: str,
        limit: int = 15,
        source_id: str | None = None,
    ) -> list[dict[str, Any]]:
        src = self.get_source("structured", source_id=source_id)
        if not src:
            raise ValueError("No external Structured source is connected.")
        return preview_structured_entity(src.uri, entity=entity, limit=limit)

    def preview_semi_structured(
        self,
        entity: str,
        limit: int = 10,
        source_id: str | None = None,
    ) -> list[dict[str, Any]]:
        src = self.get_source("semi_structured", source_id=source_id)
        if not src:
            raise ValueError("No external Semi-Structured source is connected.")
        return preview_semi_structured_entity(src.uri, entity=entity, limit=limit)

    def preview_vector(
        self,
        limit: int = 15,
        source_id: str | None = None,
    ) -> list[dict[str, Any]]:
        src = self.get_source("unstructured", source_id=source_id)
        if not src:
            raise ValueError("No external Unstructured Vector DB is connected.")
        target_uri = src.ro_uri or src.uri
        return preview_vector_chunks(target_uri, table_name=src.table_name, limit=limit)

    def execute_sql(
        self,
        sql: str,
        timeout_ms: int = 5000,
        source_id: str | None = None,
    ) -> tuple[list[str], list[dict[str, Any]], float]:
        src = self.get_source("structured", source_id=source_id)
        if not src:
            raise ValueError("No external Structured source is connected.")
        return execute_readonly_sql(src.uri, sql=sql, timeout_ms=timeout_ms)

    def execute_semi_structured(
        self,
        query_spec: dict[str, Any],
        timeout_ms: int = 5000,
        source_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], float]:
        src = self.get_source("semi_structured", source_id=source_id)
        if not src:
            raise ValueError("No external Semi-Structured source is connected.")
        return execute_readonly_semi_structured(
            src.uri,
            query_spec=query_spec,
            timeout_ms=timeout_ms,
        )


_MANAGER = ConnectionManager()
_MANAGERS_LOCK = Lock()
_USER_MANAGERS: dict[str, ConnectionManager] = {}


def get_connection_manager() -> ConnectionManager:
    """Return the ConnectionManager scoped to the active authenticated user."""
    uid = get_current_user_id()
    if not uid:
        return _MANAGER
    with _MANAGERS_LOCK:
        mgr = _USER_MANAGERS.get(uid)
        if mgr is None:
            mgr = ConnectionManager(persist=True, user_id=uid)
            _USER_MANAGERS[uid] = mgr
        return mgr
