"""FastAPI backend for DataSentinel AI (Phases 1-5: Plug-and-Play Sources + Vector DB + 6-Agent LangGraph)."""

import base64
from collections import deque
from contextlib import asynccontextmanager
import os
from pathlib import Path
from threading import Lock
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from datasentinel import __version__
from datasentinel.agents.graph import _scoped_session_id, run_multi_agent_workflow
from datasentinel.agents.memory import get_session_memory
from datasentinel.auth import (
    create_access_token,
    create_bridge_token,
    get_current_user_id,
    hash_password,
    reset_current_user_id,
    set_current_user_id,
    verify_access_token,
    verify_bridge_token,
    verify_password,
)
from datasentinel.config import get_settings
from datasentinel.db.audit import (
    add_glossary_term,
    create_user,
    delete_glossary_term,
    get_audit_metrics,
    get_eval_history,
    get_recent_query_logs,
    get_shared_report,
    get_user_by_email,
    get_user_by_id,
    list_glossary_terms,
    list_shared_reports,
    revoke_shared_report,
    save_shared_report,
)
from datasentinel.db.bridge import get_bridge_registry
from datasentinel.db.manager import get_connection_manager
from datasentinel.evaluation import run_full_self_evaluation
from datasentinel.db.semi_structured import test_semi_structured_connection
from datasentinel.db.structured import test_structured_connection
from datasentinel.db.vector_store import test_vector_connection
from datasentinel.embeddings.ingest import (
    ingest_documents_to_vector_store,
    ingest_from_semi_structured,
)
from datasentinel.embeddings.search import answer_unstructured_question
from datasentinel.llm.client import get_llm_manager

def _auto_seed_demo_if_empty() -> None:
    """Seed and register demo enterprise sources on fresh cloud boots when AUTO_SEED_DEMO=true."""
    settings = get_settings()
    if not settings.auto_seed_demo:
        return
    manager = get_connection_manager()
    if manager.list_sources():
        return
    seed_script = Path(__file__).resolve().parents[3] / "scripts" / "seed_7_department_dbs.py"
    if not seed_script.exists():
        return
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("seed_7_department_dbs", seed_script)
        if spec is None or spec.loader is None:
            return
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        data_dir = Path("data")
        data_dir.mkdir(parents=True, exist_ok=True)
        mod.seed_finance_db(data_dir / "finance_budgets.db")
        mod.seed_hr_db(data_dir / "hr_workforce.db")
        mod.seed_operations_db(data_dir / "ops_logistics.db")
        mod.seed_support_db(data_dir / "support_tickets.db")
        mod.seed_semi_structured_folders(data_dir)

        dept = "Enterprise"
        manager.set_structured("Finance Budgets", "sqlite:///data/finance_budgets.db", department=dept)
        manager.set_structured("HR Workforce", "sqlite:///data/hr_workforce.db", department=dept)
        manager.set_structured("Ops Logistics", "sqlite:///data/ops_logistics.db", department=dept)
        manager.set_structured("Support Desk", "sqlite:///data/support_tickets.db", department=dept)
        manager.set_semi_structured("Ops Telemetry JSON", "json://data/ops_telemetry", department=dept)
        manager.set_semi_structured("Support Escalations JSON", "json://data/support_feedback", department=dept)

        vec_uri = os.environ.get("SEED_VECTOR_URI", "").strip()
        if vec_uri:
            mod.seed_vector_table(explicit_uri=vec_uri)
            manager.set_vector(
                "Enterprise Incident Vector",
                write_uri=vec_uri,
                table_name="enterprise_incidents_embeddings",
                department=dept,
            )
    except Exception:
        pass


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _auto_seed_demo_if_empty()
    yield


app = FastAPI(
    title="DataSentinel AI API",
    version=__version__,
    description="Plug-and-Play 6-Agent Data Analysis Platform (Structured, Semi-Structured & Unstructured)",
    lifespan=_lifespan,
)

_default_origins = [
    "http://localhost:5180",
    "http://127.0.0.1:5180",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
    "http://localhost:3000",
]
_extra_origins = [o.strip() for o in get_settings().cors_origins.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_default_origins + _extra_origins,
    allow_origin_regex=r"https://.*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _auth_user_context_middleware(request: Request, call_next):
    """Bind authenticated user_id via ContextVar for strict per-user workspace isolation."""
    path = request.url.path
    if request.method == "OPTIONS":
        return await call_next(request)

    is_public = (
        path == "/health"
        or path.startswith("/api/v1/auth/")
        or path == "/api/v1/bridge/agent.py"
        or (request.method == "GET" and path.startswith("/api/v1/reports/") and path != "/api/v1/reports")
    )

    auth_header = request.headers.get("authorization", "").strip()
    token_str = ""
    if auth_header.lower().startswith("bearer "):
        token_str = auth_header[7:].strip()

    user_id = ""
    if token_str:
        claims = verify_access_token(token_str)
        if not claims:
            return JSONResponse(status_code=401, content={"detail": "Invalid or expired session token."})
        user_id = claims["user_id"]
    elif not is_public and path.startswith("/api/v1/") and get_settings().require_auth:
        return JSONResponse(status_code=401, content={"detail": "Authentication required."})

    ctx_tok = set_current_user_id(user_id)
    try:
        return await call_next(request)
    finally:
        reset_current_user_id(ctx_tok)


class SignUpPayload(BaseModel):
    """Account registration payload."""

    name: str = Field(default="", max_length=120)
    email: str = Field(..., min_length=3, max_length=200)
    password: str = Field(..., min_length=6, max_length=200)


class LoginPayload(BaseModel):
    """Account sign-in payload."""

    email: str = Field(..., min_length=3, max_length=200)
    password: str = Field(..., min_length=1, max_length=200)


class ConnectionPayload(BaseModel):
    """Plug-and-play Structured or Semi-Structured connection payload."""

    name: str = Field(default="Custom Source", max_length=120)
    uri: str = Field(..., min_length=3, max_length=1000)
    department: str = Field(default="", max_length=80)
    included: bool = True
    replace_existing: bool = False


class UploadConnectionPayload(BaseModel):
    """Direct file upload (.csv, .db, .sqlite, .json, .jsonl) payload."""

    name: str = Field(default="", max_length=120)
    department: str = Field(default="", max_length=80)
    filename: str = Field(..., min_length=3, max_length=260)
    content_base64: str = Field(..., min_length=1)
    included: bool = True


class VectorConnectionPayload(BaseModel):
    """Plug-and-play PostgreSQL pgvector connection payload."""

    name: str = Field(default="PostgreSQL pgvector Store", max_length=120)
    write_uri: str = Field(..., min_length=10, max_length=1000)
    ro_uri: str = Field(default="", max_length=1000)
    table_name: str = Field(default="datasentinel_embeddings", min_length=1, max_length=100)
    department: str = Field(default="", max_length=80)
    included: bool = True
    replace_existing: bool = False


class SourceTogglePayload(BaseModel):
    """Toggle whether a connected source is included in Multi-Agent queries."""

    included: bool


class TestConnectionPayload(BaseModel):
    """Payload to test any Structured, Semi-Structured, or Vector URI before connecting."""

    source_type: str = Field(..., pattern="^(structured|semi_structured|vector)$")
    uri: str = Field(..., min_length=3, max_length=1000)
    table_name: str = Field(default="datasentinel_embeddings", max_length=100)


class VectorIngestPayload(BaseModel):
    """Ingest unstructured text from a connected Semi-Structured entity or direct records."""

    source_entity: str = Field(default="custom_text", min_length=1, max_length=100)
    text_fields: list[str] | None = None
    records: list[dict[str, Any]] | None = None
    semi_source_id: str | None = None
    vector_source_id: str | None = None


class VectorSearchPayload(BaseModel):
    """Direct Phase 4 semantic vector search payload."""

    query: str = Field(..., min_length=2, max_length=1000)
    k: int = Field(default=5, ge=1, le=20)
    source_entity: str | None = None
    source_id: str | None = None


class AskRequest(BaseModel):
    """Natural-language question payload."""

    question: str = Field(..., min_length=3, max_length=1000)
    target: str = Field(
        default="auto",
        pattern="^(auto|agents|structured|semi_structured|unstructured|admin)$",
    )
    session_id: str = Field(default="", max_length=120)
    department: str = Field(default="", max_length=120)


class GlossaryTermPayload(BaseModel):
    """Company business glossary rule payload."""

    term: str = Field(..., min_length=1, max_length=100)
    definition: str = Field(..., min_length=2, max_length=500)
    department: str = Field(default="", max_length=80)


class ShareReportPayload(BaseModel):
    """Read-only shared snapshot creation payload."""

    question: str = Field(..., min_length=1, max_length=1000)
    payload: dict[str, Any]
    ttl_days: int = Field(default=7, ge=1, le=30)


class LLMConfigurePayload(BaseModel):
    """Runtime LLM provider & failover configuration payload."""

    provider: str = Field(..., pattern="^(openai|gemini|groq|ollama|openai_compatible)$")
    model: str = Field(default="", max_length=120)
    api_key: str = Field(default="", max_length=400)
    base_url: str = Field(default="", max_length=400)
    auto_failover: bool | None = None


class LLMTestPayload(BaseModel):
    """Optional override parameters when probing LLM connectivity."""

    provider: str | None = Field(default=None, pattern="^(openai|gemini|groq|ollama|openai_compatible)$")
    model: str = Field(default="", max_length=120)
    api_key: str = Field(default="", max_length=400)
    base_url: str = Field(default="", max_length=400)


class AskResponse(BaseModel):
    """Unified multi-agent analysis response."""

    phase: str
    status: str
    target: str = ""
    source_name: str = ""
    dialect: str = ""
    generator_mode: str = ""
    llm_provider: str = ""
    llm_model: str = ""
    answer: str
    sql: str = ""
    query_spec: dict = Field(default_factory=dict)
    validation: dict = Field(default_factory=dict)
    attempts: int = 1
    execution_ms: float = 0.0
    columns: list[str] = Field(default_factory=list)
    rows: list[dict] = Field(default_factory=list)
    sources: list[dict] = Field(default_factory=list)
    included_sources: list[dict] = Field(default_factory=list)
    excluded_sources: list[dict] = Field(default_factory=list)
    source_results: list[dict] = Field(default_factory=list)
    chart_spec: dict | None = None
    charts: list[dict] = Field(default_factory=list)
    analytics_summary: dict = Field(default_factory=dict)
    trust_report: dict = Field(default_factory=dict)
    admin_report: dict = Field(default_factory=dict)
    agent_trace: list[dict] = Field(default_factory=list)
    session_id: str = ""
    memory_turns: int = 0
    followup_used: bool = False
    glossary_terms: list[dict] = Field(default_factory=list)
    cache_hit: bool = False


@app.get("/health")
def health() -> dict:
    """Report backend readiness and current external data source connection states."""
    manager = get_connection_manager()
    return {
        "status": "ok",
        "phase": "Phase 7 - Testing and delivery",
        "structured": manager.structured_summary(),
        "semi_structured": manager.semi_structured_summary(),
        "unstructured": manager.vector_summary(),
    }


class _SlidingRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._buckets: dict[str, deque[float]] = {}

    def is_limited(self, key: str, max_hits: int, window_s: float) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_s
        with self._lock:
            q = self._buckets.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= max_hits:
                retry_after = max(1, int(q[0] + window_s - now))
                return True, retry_after
            return False, 0

    def record(self, key: str, window_s: float) -> None:
        now = time.monotonic()
        cutoff = now - window_s
        with self._lock:
            q = self._buckets.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            q.append(now)

    def clear_key(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._buckets.clear()


_RATE_LIMITER = _SlidingRateLimiter()
_LOGIN_MAX_FAILURES = 8
_LOGIN_WINDOW_S = 300.0
_SIGNUP_MAX_ATTEMPTS = 10
_SIGNUP_WINDOW_S = 300.0
_REPORT_READ_MAX = 30
_REPORT_READ_WINDOW_S = 60.0


def reset_rate_limits() -> None:
    """Reset in-memory auth/report rate limiter buckets (used by test fixtures)."""
    _RATE_LIMITER.clear_all()


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else "unknown"


@app.post("/api/v1/auth/signup")
def auth_signup(payload: SignUpPayload, request: Request) -> dict:
    """Create a new isolated user account and return a signed bearer token."""
    ip = _client_ip(request)
    signup_key = f"signup:{ip}"
    limited, retry_after = _RATE_LIMITER.is_limited(signup_key, _SIGNUP_MAX_ATTEMPTS, _SIGNUP_WINDOW_S)
    if limited:
        raise HTTPException(
            status_code=429,
            detail="Too many signup attempts. Please try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )
    _RATE_LIMITER.record(signup_key, _SIGNUP_WINDOW_S)
    try:
        pw_hash = hash_password(payload.password)
        user = create_user(email=payload.email, name=payload.name, password_hash=pw_hash)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    token = create_access_token(user["user_id"], user["email"], user["name"])
    return {"token": token, "user": user}


@app.post("/api/v1/auth/login")
def auth_login(payload: LoginPayload, request: Request) -> dict:
    """Sign in with email & password and return a signed bearer token."""
    ip = _client_ip(request)
    email_key = (payload.email or "").strip().lower()
    rate_key = f"login:{ip}:{email_key}"
    ip_key = f"login_ip:{ip}"
    for key in (rate_key, ip_key):
        limited, retry_after = _RATE_LIMITER.is_limited(key, _LOGIN_MAX_FAILURES, _LOGIN_WINDOW_S)
        if limited:
            raise HTTPException(
                status_code=429,
                detail="Too many failed login attempts. Please wait a few minutes and try again.",
                headers={"Retry-After": str(retry_after)},
            )

    user_row = get_user_by_email(payload.email)
    if not user_row or not verify_password(payload.password, str(user_row.get("password_hash") or "")):
        _RATE_LIMITER.record(rate_key, _LOGIN_WINDOW_S)
        _RATE_LIMITER.record(ip_key, _LOGIN_WINDOW_S)
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    _RATE_LIMITER.clear_key(rate_key)
    public_user = {
        "user_id": user_row["user_id"],
        "email": user_row["email"],
        "name": user_row["name"],
        "created_at": user_row["created_at"],
    }
    token = create_access_token(public_user["user_id"], public_user["email"], public_user["name"])
    return {"token": token, "user": public_user}


@app.get("/api/v1/auth/me")
def auth_me(request: Request) -> dict:
    """Validate current bearer token and return the authenticated user's profile."""
    auth_header = request.headers.get("authorization", "").strip()
    token_str = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    claims = verify_access_token(token_str) if token_str else None
    if not claims:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    user = get_user_by_id(claims["user_id"])
    if not user:
        raise HTTPException(status_code=401, detail="User account no longer exists.")
    return {"authenticated": True, "user": user}


@app.get("/api/v1/status")
def system_status() -> dict:
    """Return active data sources, pgvector status, and 7-phase progress."""
    manager = get_connection_manager()
    return {
        "version": __version__,
        "current_phase": 7,
        "phases": [
            {"phase": 1, "name": "Setup & plug-and-play sources", "status": "done"},
            {"phase": 2, "name": "Structured SQL querying", "status": "done"},
            {"phase": 3, "name": "Semi-structured querying", "status": "done"},
            {"phase": 4, "name": "Unstructured vector search", "status": "done"},
            {"phase": 5, "name": "Multi-agent system", "status": "done"},
            {"phase": 6, "name": "Charts and interface", "status": "done"},
            {"phase": 7, "name": "Testing and delivery", "status": "done"},
        ],
        "structured": manager.structured_summary(),
        "semi_structured": manager.semi_structured_summary(),
        "unstructured": manager.vector_summary(),
    }


@app.get("/api/v1/connections")
def list_connections() -> dict:
    """Describe currently connected Structured, Semi-Structured, and Vector sources."""
    return get_connection_manager().describe_connections()


@app.post("/api/v1/connections/test")
def test_connection(payload: TestConnectionPayload) -> dict:
    """Test any Structured, Semi-Structured, or pgvector URI without activating it."""
    if payload.source_type == "structured":
        return test_structured_connection(payload.uri)
    if payload.source_type == "semi_structured":
        return test_semi_structured_connection(payload.uri)
    return test_vector_connection(payload.uri, table_name=payload.table_name)


@app.post("/api/v1/connections/structured")
def connect_structured(payload: ConnectionPayload) -> dict:
    """Plug in a Structured SQL source at runtime (multiple sources supported)."""
    result = get_connection_manager().set_structured(
        payload.name,
        payload.uri,
        department=payload.department,
        included=payload.included,
        replace_existing=payload.replace_existing,
    )
    if not result["connected"]:
        raise HTTPException(status_code=400, detail=result.get("error") or "Connection failed")
    return result


@app.post("/api/v1/connections/semi-structured")
def connect_semi_structured(payload: ConnectionPayload) -> dict:
    """Plug in a Semi-Structured source at runtime (multiple sources supported)."""
    result = get_connection_manager().set_semi_structured(
        payload.name,
        payload.uri,
        department=payload.department,
        included=payload.included,
        replace_existing=payload.replace_existing,
    )
    if not result["connected"]:
        raise HTTPException(status_code=400, detail=result.get("error") or "Connection failed")
    return result


@app.post("/api/v1/connections/upload")
def connect_uploaded_file(payload: UploadConnectionPayload) -> dict:
    """Upload a .csv, .db/.sqlite, or .json/.jsonl file without exposing any database URI."""
    try:
        raw_bytes = base64.b64decode(payload.content_base64.encode("ascii"), validate=True)
        result = get_connection_manager().add_uploaded_source(
            name=payload.name,
            filename=payload.filename,
            raw_bytes=raw_bytes,
            department=payload.department,
            included=payload.included,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Upload failed: {exc}") from exc
    if not result.get("connected"):
        raise HTTPException(status_code=400, detail=result.get("error") or "Upload connection failed")
    return result


@app.post("/api/v1/bridge/token")
def create_local_bridge_token(request: Request) -> dict:
    """Generate a per-user pairing token and copy-ready command for datasentinel_agent.py."""
    uid = get_current_user_id()
    token = create_bridge_token(uid)
    base_http = str(request.base_url).rstrip("/")
    ws_base = (
        "wss://" + base_http[len("https://") :]
        if base_http.startswith("https://")
        else "ws://" + base_http[len("http://") :]
    )
    ws_url = f"{ws_base}/api/v1/bridge/ws"
    script_url = f"{base_http}/api/v1/bridge/agent.py"
    return {
        "token": token,
        "ws_url": ws_url,
        "script_url": script_url,
        "command_hint": (
            f'python datasentinel_agent.py --url "{ws_url}" --token "{token}" '
            f'--db "Local DB|Retail|sqlite:///path/to/your.db"'
        ),
        "connected_agents": get_bridge_registry().get_agents_for_user(uid),
    }


@app.get("/api/v1/bridge/status")
def get_local_bridge_status() -> dict:
    """Return active local datasentinel-agent sessions for the current user."""
    uid = get_current_user_id()
    agents = get_bridge_registry().get_agents_for_user(uid)
    return {"connected_count": len(agents), "agents": agents}


@app.get("/api/v1/bridge/agent.py")
def download_bridge_agent_script() -> PlainTextResponse:
    """Serve the standalone datasentinel_agent.py script directly for quick local pairing."""
    script_path = Path(__file__).resolve().parents[3] / "scripts" / "datasentinel_agent.py"
    if not script_path.exists():
        raise HTTPException(status_code=404, detail="Agent script not found.")
    return PlainTextResponse(
        content=script_path.read_text(encoding="utf-8"),
        media_type="text/x-python",
        headers={"Content-Disposition": 'attachment; filename="datasentinel_agent.py"'},
    )


@app.websocket("/api/v1/bridge/ws")
async def bridge_websocket(websocket: WebSocket, token: str = Query(default="")) -> None:
    """Outbound WebSocket tunnel for private local databases via datasentinel-agent."""
    user_id = verify_bridge_token(token)
    if user_id is None:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    registry = get_bridge_registry()
    import asyncio

    loop = asyncio.get_running_loop()
    active_agent_id: str | None = None
    ctx_tok = set_current_user_id(user_id)
    try:
        while True:
            msg = await websocket.receive_json()
            mtype = str(msg.get("type") or "")
            if mtype == "register":
                active_agent_id = str(msg.get("agent_id") or "default").strip() or "default"
                agent_name = str(msg.get("agent_name") or "Local Agent").strip()
                sources = list(msg.get("sources") or [])
                registry.register_agent(
                    user_id=user_id,
                    agent_id=active_agent_id,
                    agent_name=agent_name,
                    ws=websocket,
                    loop=loop,
                    sources=sources,
                )
                get_connection_manager().invalidate_schema_cache()
                await websocket.send_json({"type": "registered", "agent_id": active_agent_id})
            elif mtype == "rpc_result":
                registry.resolve_rpc(str(msg.get("req_id") or ""), msg)
            elif mtype == "pong":
                continue
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if active_agent_id is not None:
            registry.unregister_agent(user_id, active_agent_id, ws=websocket)
            get_connection_manager().invalidate_schema_cache()
        reset_current_user_id(ctx_tok)


@app.post("/api/v1/connections/vector")
def connect_vector(payload: VectorConnectionPayload) -> dict:
    """Plug in a PostgreSQL pgvector database/table for Unstructured vector search (multiple supported)."""
    result = get_connection_manager().set_vector(
        name=payload.name,
        write_uri=payload.write_uri,
        ro_uri=payload.ro_uri,
        table_name=payload.table_name,
        department=payload.department,
        included=payload.included,
        replace_existing=payload.replace_existing,
    )
    if not result["connected"]:
        raise HTTPException(status_code=400, detail=result.get("error") or "Connection failed")
    return result


@app.patch("/api/v1/sources/{source_id}")
def toggle_source_inclusion(source_id: str, payload: SourceTogglePayload) -> dict:
    """Include or pause a registered source without disconnecting it."""
    try:
        return get_connection_manager().set_source_included(source_id, payload.included)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/v1/sources/{source_id}")
def remove_source(source_id: str) -> dict:
    """Disconnect and remove a specific source by ID."""
    removed = get_connection_manager().remove_source(source_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"Source '{source_id}' not found.")
    return {"removed": True, "source_id": source_id}


@app.post("/api/v1/vector/ingest")
def ingest_vector_documents(payload: VectorIngestPayload) -> dict:
    """Chunk, embed, and store text into a connected pgvector database."""
    try:
        if payload.records is not None:
            return ingest_documents_to_vector_store(
                records=payload.records,
                source_entity=payload.source_entity,
                text_fields=payload.text_fields,
                vector_source_id=payload.vector_source_id,
            )
        return ingest_from_semi_structured(
            entity=payload.source_entity,
            text_fields=payload.text_fields,
            semi_source_id=payload.semi_source_id,
            vector_source_id=payload.vector_source_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/v1/vector/search")
def search_vector_documents(payload: VectorSearchPayload) -> dict:
    """Run Phase 4 fixed semantic search directly against pgvector."""
    try:
        return answer_unstructured_question(
            question=payload.query,
            k=payload.k,
            source_entity=payload.source_entity,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/schema/structured")
def structured_schema(source_id: str | None = Query(default=None)) -> dict:
    """Return auto-discovered schema for a Structured source."""
    try:
        return get_connection_manager().structured_schema(source_id=source_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/schema/semi-structured")
def semi_structured_schema(source_id: str | None = Query(default=None)) -> dict:
    """Return inferred field schema for a Semi-Structured source."""
    try:
        return get_connection_manager().semi_structured_schema(source_id=source_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/logs")
def query_logs(
    limit: int = Query(default=20, ge=1, le=100),
    department: str = Query(default="", max_length=120),
) -> dict:
    """Return recent local query audit logs (optionally scoped by section/department)."""
    clean_dept = department if isinstance(department, str) else ""
    logs = get_recent_query_logs(limit=limit, department=clean_dept)
    return {"count": len(logs), "logs": logs}


@app.get("/api/v1/metrics")
def system_metrics(department: str = Query(default="", max_length=120)) -> dict:
    """Phase 7 endpoint: return aggregated query execution, security block, and source metrics."""
    from datasentinel.agents.supervisor import matches_section

    clean_dept = department if isinstance(department, str) else ""
    conns = get_connection_manager().describe_connections()
    all_srcs = [
        s for s in conns["all_sources"] if matches_section(s.get("department", ""), clean_dept)
    ]
    return {
        "audit": get_audit_metrics(department=clean_dept),
        "sources": {
            "structured": sum(1 for s in all_srcs if s.get("source_type") == "structured"),
            "semi_structured": sum(1 for s in all_srcs if s.get("source_type") == "semi_structured"),
            "unstructured": sum(1 for s in all_srcs if s.get("source_type") == "unstructured"),
            "total_connected": len(all_srcs),
            "total_included": sum(1 for s in all_srcs if s.get("included")),
        },
        "latest_eval": (get_eval_history(limit=1) or [None])[0],
    }


@app.get("/api/v1/eval/history")
def eval_history(limit: int = Query(default=15, ge=1, le=50)) -> dict:
    """Return persisted Self-Evaluating Agent benchmark history and regression statuses."""
    runs = get_eval_history(limit=limit)
    return {
        "count": len(runs),
        "latest": runs[0] if runs else None,
        "runs": runs,
    }


@app.post("/api/v1/eval/run")
def trigger_self_evaluation() -> dict:
    """Execute the 30-question accuracy & 34-attack security suite and persist regression history."""
    try:
        return run_full_self_evaluation(trigger="ui", persist=True)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/v1/data/structured/{entity}")
def read_structured_preview(
    entity: str,
    limit: int = Query(default=15, ge=1, le=50),
    source_id: str | None = Query(default=None),
) -> dict:
    """Preview rows from any discovered entity in a Structured source."""
    try:
        rows = get_connection_manager().preview_structured(
            entity=entity, limit=limit, source_id=source_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"entity": entity, "count": len(rows), "rows": rows}


@app.get("/api/v1/data/semi-structured/{entity}")
def read_semi_structured_preview(
    entity: str,
    limit: int = Query(default=10, ge=1, le=50),
    source_id: str | None = Query(default=None),
) -> dict:
    """Preview records from any discovered entity in a Semi-Structured source."""
    try:
        docs = get_connection_manager().preview_semi_structured(
            entity=entity, limit=limit, source_id=source_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"entity": entity, "count": len(docs), "documents": docs}


@app.get("/api/v1/data/unstructured")
def read_unstructured_preview(
    limit: int = Query(default=15, ge=1, le=50),
    source_id: str | None = Query(default=None),
) -> dict:
    """Preview indexed chunks from a connected Unstructured pgvector source."""
    try:
        chunks = get_connection_manager().preview_vector(limit=limit, source_id=source_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"count": len(chunks), "chunks": chunks}


@app.post("/api/v1/ask", response_model=AskResponse)
def ask_question(payload: AskRequest) -> AskResponse:
    """Phase 5 endpoint: run the 6-agent LangGraph workflow across all connected data layers."""
    try:
        result = run_multi_agent_workflow(
            question=payload.question,
            target_hint=payload.target,
            session_id=payload.session_id,
            department=payload.department,
        )
        return AskResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/glossary")
def get_glossary() -> dict:
    """List saved company business glossary rules."""
    terms = list_glossary_terms()
    return {"count": len(terms), "terms": terms}


@app.post("/api/v1/glossary")
def create_glossary_term(payload: GlossaryTermPayload) -> dict:
    """Create or update a business glossary definition."""
    try:
        return add_glossary_term(payload.term, payload.definition, payload.department)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/v1/glossary/{term_id}")
def remove_glossary_term(term_id: int) -> dict:
    """Delete a business glossary term by ID."""
    if not delete_glossary_term(term_id):
        raise HTTPException(status_code=404, detail=f"Glossary term '{term_id}' not found.")
    return {"removed": True, "term_id": term_id}


@app.get("/api/v1/sessions/{session_id}")
def read_session_memory(session_id: str) -> dict:
    """Inspect stored conversational follow-up history for a session_id."""
    turns = get_session_memory().get_history(_scoped_session_id(session_id), limit=6)
    return {"session_id": session_id, "count": len(turns), "turns": turns}


@app.delete("/api/v1/sessions/{session_id}")
def reset_session_memory(session_id: str) -> dict:
    """Clear conversational follow-up memory for a session_id."""
    cleared = get_session_memory().clear_session(_scoped_session_id(session_id))
    return {"session_id": session_id, "cleared": cleared}


@app.post("/api/v1/reports")
def create_shared_report_endpoint(body: ShareReportPayload) -> dict:
    """Save a verified read-only snapshot and return its expiring shareable /report/{id} path."""
    return save_shared_report(body.question, body.payload, ttl_days=body.ttl_days)


@app.get("/api/v1/reports")
def list_shared_reports_endpoint(limit: int = Query(default=15, ge=1, le=50)) -> dict:
    """List recent shared report snapshots."""
    reports = list_shared_reports(limit=limit)
    return {"count": len(reports), "reports": reports}


@app.get("/api/v1/reports/{report_id}")
def read_shared_report_endpoint(report_id: str, request: Request) -> dict:
    """Retrieve a read-only shared report snapshot by ID (rate-limited, checks expiry & revoke)."""
    ip = _client_ip(request)
    r_key = f"report_read:{ip}"
    limited, retry_after = _RATE_LIMITER.is_limited(r_key, _REPORT_READ_MAX, _REPORT_READ_WINDOW_S)
    if limited:
        raise HTTPException(
            status_code=429,
            detail="Too many report lookup requests.",
            headers={"Retry-After": str(retry_after)},
        )
    _RATE_LIMITER.record(r_key, _REPORT_READ_WINDOW_S)
    report = get_shared_report(report_id)
    if not report:
        raise HTTPException(status_code=404, detail="Shared report not found, expired, or revoked.")
    return report


@app.delete("/api/v1/reports/{report_id}")
def revoke_shared_report_endpoint(report_id: str) -> dict:
    """Revoke a shared report snapshot owned by the active user."""
    if not revoke_shared_report(report_id):
        raise HTTPException(status_code=404, detail="Shared report not found.")
    return {"revoked": True, "report_id": report_id}


@app.get("/api/v1/llm")
def get_llm_status_endpoint() -> dict:
    """Return active LLM provider, masked key, failover flag, and ready providers."""
    return get_llm_manager().describe()


@app.post("/api/v1/llm")
def configure_llm_endpoint(payload: LLMConfigurePayload) -> dict:
    """Switch active LLM provider (Gemini, Groq, Ollama, OpenAI) or failover setting at runtime."""
    try:
        return get_llm_manager().configure(
            provider=payload.provider,
            model=payload.model,
            api_key=payload.api_key,
            base_url=payload.base_url,
            auto_failover=payload.auto_failover,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/llm/test")
def test_llm_endpoint(payload: LLMTestPayload) -> dict:
    """Test live connectivity against the configured or specified LLM provider."""
    try:
        return get_llm_manager().test_connection(
            provider=payload.provider,
            model=payload.model,
            api_key=payload.api_key,
            base_url=payload.base_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
