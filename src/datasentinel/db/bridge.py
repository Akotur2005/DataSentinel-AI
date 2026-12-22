"""Outbound WebSocket bridge registry for private local databases (datasentinel-agent)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import secrets
from threading import Event, Lock
from typing import Any
from urllib.parse import urlparse


def is_bridge_uri(uri: str) -> bool:
    return (uri or "").strip().startswith("bridge://")


def parse_bridge_uri(uri: str) -> tuple[str, str, str]:
    """Return (user_id, agent_id, source_key) from bridge://<uid_or_anon>/<agent_id>/<key>."""
    parsed = urlparse((uri or "").strip())
    if parsed.scheme != "bridge":
        raise ValueError(f"Invalid bridge URI: {uri}")
    uid_seg = parsed.netloc.strip()
    user_id = "" if uid_seg == "anon" else uid_seg
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"Malformed bridge URI: {uri}")
    return user_id, parts[0], parts[1]


@dataclass
class _BridgeSession:
    user_id: str
    agent_id: str
    agent_name: str
    ws: Any
    loop: asyncio.AbstractEventLoop
    connected_at: str
    sources: list[dict[str, Any]] = field(default_factory=list)


class BridgeRegistry:
    """Thread-safe manager linking FastAPI WebSocket agents to synchronous DB connectors."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._sessions: dict[tuple[str, str], _BridgeSession] = {}
        self._pending: dict[str, tuple[Event, dict[str, Any], tuple[str, str]]] = {}
        self._included: dict[tuple[str, str], bool] = {}

    def register_agent(
        self,
        *,
        user_id: str,
        agent_id: str,
        agent_name: str,
        ws: Any,
        loop: asyncio.AbstractEventLoop,
        sources: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        uid = (user_id or "").strip()
        uid_seg = uid or "anon"
        normalized: list[dict[str, Any]] = []
        with self._lock:
            for idx, src in enumerate(sources):
                key = str(src.get("key") or f"src_{idx + 1}").strip()
                stype = str(src.get("source_type") or "structured").strip()
                if stype not in {"structured", "semi_structured"}:
                    continue
                sid = f"bridge-{agent_id}-{key}"
                uri = f"bridge://{uid_seg}/{agent_id}/{key}"
                included = self._included.get((uid, sid), bool(src.get("included", True)))
                self._included[(uid, sid)] = included
                normalized.append(
                    {
                        "id": sid,
                        "key": key,
                        "agent_id": agent_id,
                        "agent_name": agent_name or "Local Agent",
                        "source_type": stype,
                        "name": str(src.get("name") or key).strip(),
                        "department": str(src.get("department") or "").strip(),
                        "dialect": str(src.get("dialect") or ("sqlite" if stype == "structured" else "json")).strip(),
                        "kind": str(src.get("kind") or ("json" if stype == "semi_structured" else "")).strip(),
                        "masked_uri": str(src.get("masked_uri") or f"private-agent://{agent_name or 'local'}/{key}"),
                        "uri": uri,
                        "included": included,
                    }
                )
            self._sessions[(uid, agent_id)] = _BridgeSession(
                user_id=uid,
                agent_id=agent_id,
                agent_name=agent_name or "Local Agent",
                ws=ws,
                loop=loop,
                connected_at=datetime.now(timezone.utc).isoformat(),
                sources=normalized,
            )
        return normalized

    def unregister_agent(self, user_id: str, agent_id: str, ws: Any = None) -> None:
        uid = (user_id or "").strip()
        sess_key = (uid, agent_id)
        to_wake: list[tuple[Event, dict[str, Any]]] = []
        with self._lock:
            existing = self._sessions.get(sess_key)
            if existing is None:
                return
            if ws is not None and existing.ws is not ws:
                return
            del self._sessions[sess_key]
            for req_id, (evt, holder, owner_key) in list(self._pending.items()):
                if owner_key == sess_key:
                    holder["error"] = "Local connector disconnected."
                    to_wake.append((evt, holder))
                    del self._pending[req_id]
        for evt, _holder in to_wake:
            evt.set()

    def get_sources_for_user(self, user_id: str) -> list[dict[str, Any]]:
        uid = (user_id or "").strip()
        with self._lock:
            out: list[dict[str, Any]] = []
            for (sess_uid, _agent_id), sess in self._sessions.items():
                if sess_uid == uid:
                    out.extend(dict(s) for s in sess.sources)
            return out

    def get_agents_for_user(self, user_id: str) -> list[dict[str, Any]]:
        uid = (user_id or "").strip()
        with self._lock:
            out: list[dict[str, Any]] = []
            for (sess_uid, agent_id), sess in self._sessions.items():
                if sess_uid == uid:
                    out.append(
                        {
                            "agent_id": agent_id,
                            "agent_name": sess.agent_name,
                            "connected_at": sess.connected_at,
                            "source_count": len(sess.sources),
                            "sources": [
                                {
                                    "id": s["id"],
                                    "name": s["name"],
                                    "source_type": s["source_type"],
                                    "department": s["department"],
                                }
                                for s in sess.sources
                            ],
                        }
                    )
            return out

    def get_source_meta(self, uri: str) -> dict[str, Any] | None:
        user_id, agent_id, key = parse_bridge_uri(uri)
        with self._lock:
            sess = self._sessions.get((user_id, agent_id))
            if not sess:
                return None
            for src in sess.sources:
                if src["key"] == key:
                    return dict(src)
            return None

    def set_source_included(self, user_id: str, source_id: str, included: bool) -> dict[str, Any] | None:
        uid = (user_id or "").strip()
        with self._lock:
            for (sess_uid, _agent_id), sess in self._sessions.items():
                if sess_uid != uid:
                    continue
                for src in sess.sources:
                    if src["id"] == source_id:
                        src["included"] = included
                        self._included[(uid, source_id)] = included
                        return dict(src)
        return None

    def remove_source(self, user_id: str, source_id: str) -> bool:
        uid = (user_id or "").strip()
        with self._lock:
            for (sess_uid, _agent_id), sess in self._sessions.items():
                if sess_uid != uid:
                    continue
                before = len(sess.sources)
                sess.sources = [s for s in sess.sources if s["id"] != source_id]
                if len(sess.sources) < before:
                    self._included.pop((uid, source_id), None)
                    return True
        return False

    def resolve_rpc(self, req_id: str, message: dict[str, Any]) -> None:
        with self._lock:
            entry = self._pending.pop(req_id, None)
        if not entry:
            return
        evt, holder, _owner = entry
        if message.get("ok"):
            holder["result"] = message.get("result")
        else:
            holder["error"] = str(message.get("error") or "Local bridge execution failed.")
        evt.set()

    def call(
        self,
        uri: str,
        action: str,
        payload: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> Any:
        user_id, agent_id, source_key = parse_bridge_uri(uri)
        sess_key = (user_id, agent_id)
        req_id = f"rpc-{secrets.token_hex(8)}"
        evt = Event()
        holder: dict[str, Any] = {}

        with self._lock:
            sess = self._sessions.get(sess_key)
            if not sess:
                raise RuntimeError("Private local connector (datasentinel-agent) is offline.")
            ws = sess.ws
            loop = sess.loop
            self._pending[req_id] = (evt, holder, sess_key)

        msg = {
            "type": "rpc",
            "req_id": req_id,
            "source_key": source_key,
            "action": action,
            "payload": payload or {},
        }
        try:
            fut = asyncio.run_coroutine_threadsafe(ws.send_json(msg), loop)
            fut.result(timeout=5.0)
            if not evt.wait(timeout=timeout):
                raise TimeoutError("Timed out waiting for response from local datasentinel-agent.")
            if "error" in holder:
                raise RuntimeError(holder["error"])
            return holder.get("result")
        finally:
            with self._lock:
                self._pending.pop(req_id, None)


_BRIDGE_REGISTRY = BridgeRegistry()


def get_bridge_registry() -> BridgeRegistry:
    return _BRIDGE_REGISTRY
