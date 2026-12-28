"""FastAPI admin + chat API. Auth: X-API-Key header (per tenant, hashed).

WhatsApp webhook endpoints are unauthenticated by API key (Meta calls them);
they are protected by the per-channel verify token (GET handshake) and the
X-Hub-Signature-256 HMAC. POST is disabled without WHATSAPP_APP_SECRET.
"""
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger("ai_employees")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

from . import access, accounts, documents, scope
from .connectors import build_connector
from .runtime import chat as run_chat
from .shared import InMemorySharedStore, get_shared_store, set_shared_store
from .store import Store, hash_key
from .whatsapp import (WhatsAppSender, build_template_payload,
                       process_webhook, verify_signature)

def _env_int(name, default, lo, hi):
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}")
    if not lo <= value <= hi:
        raise RuntimeError(f"{name} must be between {lo} and {hi}")
    return value


# Revoked credential previously committed in .env.example.
_REVOKED_ADMIN_HASH = "4ca2f7d45581f400a33d38dd531b155414e8b3b332ced1688efbd3e999c4c857"


def validate_startup_config():
    """Fail fast with clear errors on invalid configuration."""
    _env_int("RATE_LIMIT_PER_MINUTE", 300, 1, 100000)
    _env_int("MAX_BODY_BYTES", 262144, 1024, 10 * 1024 * 1024)
    origin = os.getenv("PUBLIC_CHAT_ORIGIN", "")
    if origin:
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                or any(c.isspace() or c == chr(92) for c in origin)):
            raise RuntimeError("PUBLIC_CHAT_ORIGIN must be a bare HTTPS origin")
    admin_key = os.environ.get("ADMIN_API_KEY", "")
    if hash_key(admin_key.strip()) == _REVOKED_ADMIN_HASH:
        raise RuntimeError("Replace the revoked example ADMIN_API_KEY before starting")
    if os.getenv("DB_AUTO_MIGRATE") == "0":
        if not os.getenv("DATABASE_URL", "").startswith(("postgres://", "postgresql://")):
            raise RuntimeError("DB_AUTO_MIGRATE=0 requires PostgreSQL")
        if os.getenv("APP_ENV") == "production" and not os.getenv("REDIS_URL"):
            raise RuntimeError("Scaled production requires REDIS_URL")
    if os.getenv("APP_ENV") == "production":
        if len(admin_key.strip()) < 32:
            raise RuntimeError("Production requires a strong ADMIN_API_KEY (32+ characters)")
        for flag in ("ALLOW_UNAUTHENTICATED_BOOTSTRAP", "REST_ALLOW_HTTP",
                     "REST_ALLOW_PRIVATE", "LLM_ALLOW_HTTP", "SEED_DEMO"):
            if os.getenv(flag) == "1":
                raise RuntimeError(f"Disable {flag} in production")
        if "*" in os.getenv("CORS_ALLOWED_ORIGINS", ""):
            raise RuntimeError("Explicit production CORS origins required")
    if admin_key and len(admin_key) < 16:
        logger.warning("ADMIN_API_KEY is short; use at least 32 random chars")
    if os.environ.get("ALLOW_UNAUTHENTICATED_BOOTSTRAP") == "1":
        logger.warning("unauthenticated /tenants bootstrap is ENABLED (dev only)")
    _env_int("DB_POOL_MAX", 10, 1, 200)
    _env_int("SHARD_COUNT", 1, 1, 1024)
    if os.environ.get("DATABASE_REPLICA_URLS") and \
            not os.environ.get("DATABASE_URL"):
        raise RuntimeError(
            "DATABASE_REPLICA_URLS requires DATABASE_URL (Postgres primary)")
    if not os.environ.get("WHATSAPP_APP_SECRET"):
        logger.warning("WhatsApp POST disabled without WHATSAPP_APP_SECRET")


validate_startup_config()
store = Store()  # DATABASE_URL/replicas from env, else SQLite default
shared_store = get_shared_store()
if shared_store.backend == "memory":
    # A process (re)start resets in-memory state; Redis state persists.
    shared_store = set_shared_store(InMemorySharedStore())
_docs = os.environ.get("ENABLE_API_DOCS") == "1"
app = FastAPI(title="AI Employees Platform", version="0.5.0",
              docs_url="/docs" if _docs else None,
              redoc_url=None,
              openapi_url="/openapi.json" if _docs else None)

_cors = [o.strip() for o in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",")
         if o.strip()]
if _cors:  # restrictive by default: no CORS unless explicitly configured
    app.add_middleware(CORSMiddleware, allow_origins=_cors,
                       allow_methods=["GET", "POST", "PATCH", "DELETE"],
                       allow_headers=["Content-Type", "X-API-Key",
                                      "X-Admin-Key", "X-Session", "Idempotency-Key"])


class _RateLimiter:
    """Fleet-wide when REDIS_URL is set, in-process otherwise. Redis outage
    fails open to a local limiter rather than blocking all traffic."""
    def __init__(self):
        from .shared import InMemorySharedStore
        self._fallback = InMemorySharedStore()

    def allow(self, key, per_minute):
        try:
            return shared_store.allow(f"http:{key}", per_minute)
        except Exception:
            logger.warning("shared rate limiter unavailable; local fallback")
            return self._fallback.allow(key, per_minute)


rate_limiter = _RateLimiter()


def client_ip(request):
    """Real client IP. X-Forwarded-For is honoured ONLY when the direct
    peer is a configured trusted proxy (TRUSTED_PROXIES, comma list of IPs
    or CIDRs) — otherwise clients could spoof it to dodge rate limits."""
    peer = request.client.host if request.client else "-"
    trusted = [t.strip() for t in
               os.environ.get("TRUSTED_PROXIES", "").split(",") if t.strip()]
    if trusted and peer != "-":
        import ipaddress
        try:
            peer_ip = ipaddress.ip_address(peer)
            if any(peer_ip in ipaddress.ip_network(t, strict=False)
                   for t in trusted):
                forwarded = request.headers.get("x-forwarded-for", "")
                if forwarded:
                    return forwarded.split(",")[0].strip()
        except ValueError:
            pass
    return peer


class HardeningMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        max_body = _env_int("MAX_BODY_BYTES", 262144, 1024, 10 * 1024 * 1024)
        if request.url.path == "/knowledge/preview" and request.method == "POST":
            max_body = documents.MAX_FILE
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > max_body:
            return JSONResponse({"detail": "request body too large",
                                 "request_id": request_id}, status_code=413)
        if request.url.path not in ("/healthz", "/readyz", "/health"):
            cred = (request.headers.get("x-api-key")
                    or request.headers.get("x-admin-key") or "")
            fingerprint = hashlib.sha256(cred.encode()).hexdigest()[:12] if cred else "-"
            ip = client_ip(request)
            per_minute = _env_int("RATE_LIMIT_PER_MINUTE", 300, 1, 100000)
            if (not rate_limiter.allow(f"ip:{ip}", per_minute * 4) or
                    not rate_limiter.allow(f"{ip}:{fingerprint}", per_minute)):
                return JSONResponse({"detail": "rate limit exceeded",
                                     "request_id": request_id},
                                    status_code=429,
                                    headers={"Retry-After": "60"})
        if not length or request.headers.get("transfer-encoding"):
            # Enforce the same cap for streamed bodies without Content-Length.
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > max_body:
                    return JSONResponse({"detail": "request body too large",
                                         "request_id": request_id}, status_code=413)
                body.extend(chunk)
            request._body = bytes(body)
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; "
            "style-src 'self'; img-src 'self' data:; "
            "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'")
        if os.environ.get("ENABLE_HSTS") == "1":
            response.headers["Strict-Transport-Security"] = \
                "max-age=31536000; includeSubDomains"
        logger.info(json.dumps({
            "request_id": request_id, "method": request.method,
            "path": request.url.path, "status": response.status_code,
            "ms": round((time.perf_counter() - started) * 1000, 2)}))
        return response


app.add_middleware(HardeningMiddleware)


@app.exception_handler(RequestValidationError)
async def validation_handler(request, exc):
    # Strip echoed input values (may contain secrets) from 422 responses.
    errors = [{"loc": list(e.get("loc", [])), "msg": e.get("msg", "invalid"),
               "type": e.get("type", "")} for e in exc.errors()]
    return JSONResponse({"detail": errors}, status_code=422)


@app.exception_handler(Exception)
async def unhandled_handler(request, exc):
    request_id = getattr(request.state, "request_id", "-")
    logger.exception("unhandled error request_id=%s", request_id)
    return JSONResponse({"detail": "internal server error",
                         "request_id": request_id}, status_code=500)
STATIC_DIR = Path(__file__).parent / "static"
# Injectable for tests; default sends via Graph API with urllib.
whatsapp_sender = WhatsAppSender()


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Patch(_In):
    @model_validator(mode="after")
    def validate_nulls(self):
        for field in self.model_fields_set:
            if getattr(self, field) is None and field not in {"connector_id", "employee_id"}:
                raise ValueError("Omit unchanged fields instead of sending null")
        return self


class TenantIn(_In):
    name: str = Field(min_length=1, max_length=200)
    sector: str = Field(default="", max_length=200)
    contact: str = Field(default="", max_length=200)
    status: str = "active"


class CompanyPatch(_Patch):
    name: str | None = Field(default=None, max_length=200)
    sector: str | None = None
    contact: str | None = None
    status: str | None = None


class TaskIn(_In):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    trigger_note: str = Field(default="", max_length=500)
    enabled: bool = True


class TaskPatch(_Patch):
    title: str | None = Field(default=None, max_length=200)
    description: str | None = None
    trigger_note: str | None = None
    enabled: bool | None = None


class ContractIn(_In):
    tenant_id: str | None = None  # required on /admin, ignored tenant-scoped
    employee_id: str | None = None
    job_title: str = Field(min_length=1, max_length=200)
    role: str = ""
    start_date: str = ""
    end_date: str = ""
    monthly_price: float = Field(default=0, ge=0, le=1000000)
    currency: str = Field(default="SAR", min_length=3, max_length=3)
    status: str = "draft"
    terms: str = Field(default="", max_length=4000)


class ContractPatch(_Patch):
    employee_id: str | None = None
    job_title: str | None = Field(default=None, max_length=200)
    role: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    monthly_price: float | None = Field(default=None, ge=0, le=1000000)
    currency: str | None = None
    status: str | None = None
    terms: str | None = None


class SubscriptionIn(_In):
    tenant_id: str | None = None  # required on /admin, ignored tenant-scoped
    plan_name: str = Field(min_length=1, max_length=200)
    monthly_price: float = Field(default=0, ge=0, le=1000000)
    currency: str = Field(default="SAR", min_length=3, max_length=3)
    status: str = "active"
    current_period_start: str | None = None
    current_period_end: str | None = None


class SubscriptionPatch(_Patch):
    plan_name: str | None = Field(default=None, max_length=200)
    monthly_price: float | None = Field(default=None, ge=0, le=1000000)
    currency: str | None = None
    status: str | None = None
    current_period_start: str | None = None
    current_period_end: str | None = None
    next_billing_date: str | None = None


class EmployeeIn(_In):
    name: str = Field(min_length=1, max_length=200)
    role: str = "customer_service"
    instructions: str = Field(default="", max_length=8000)
    model: str = Field(default="local-fallback", max_length=100)
    channels: list[str] = Field(default=["web"], max_length=8)
    allowed_tools: list[str] = Field(default=["search_records"], max_length=8)
    allow_writes: bool = False
    active: bool = True
    connector_id: str | None = None
    tasks: list[TaskIn] = Field(default=[], max_length=50)  # [{title, description, trigger_note, enabled}]


class EmployeePatch(_Patch):
    name: str | None = Field(default=None, max_length=200)
    role: str | None = None
    instructions: str | None = None
    model: str | None = None
    channels: list[str] | None = Field(default=None, max_length=8)
    allowed_tools: list[str] | None = Field(default=None, max_length=8)
    allow_writes: bool | None = None
    active: bool | None = None
    connector_id: str | None = None
    tasks: list[TaskIn] | None = Field(default=None, max_length=50)  # replace-all when provided


class ConnectorIn(_In):
    name: str = Field(min_length=1, max_length=200)
    type: str  # csv | sql | rest
    config: dict = {}
    mapping: dict = {}


class ConnectorPatch(_Patch):
    name: str | None = Field(default=None, max_length=200)
    config: dict | None = None
    mapping: dict | None = None


class KnowledgeIn(_In):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=documents.MAX_TEXT)


class ChatIn(_In):
    question: str = Field(min_length=1, max_length=4000)
    contact: str = Field(default="", max_length=200)


class ChannelIn(_In):
    type: str = "whatsapp"
    name: str = Field(default="", max_length=200)
    phone_number_id: str = Field(min_length=1, max_length=64)
    waba_id: str = ""
    verify_token: str = Field(min_length=8, max_length=200)
    access_token_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")  # env var NAME holding the token, never the token
    employee_id: str
    active: bool = True
    template_name: str = Field(default="", max_length=200)
    template_language: str = "ar"


class ChannelPatch(_Patch):
    @model_validator(mode="after")
    def validate_employee(self):
        if "employee_id" in self.model_fields_set and not self.employee_id:
            raise ValueError("Channel requires an employee")
        return self

    name: str | None = Field(default=None, max_length=200)
    phone_number_id: str | None = Field(default=None, max_length=200)
    waba_id: str | None = None
    verify_token: str | None = Field(default=None, max_length=200)
    access_token_env: str | None = Field(default=None, max_length=200)
    employee_id: str | None = None
    active: bool | None = None
    template_name: str | None = Field(default=None, max_length=200)
    template_language: str | None = None


class TemplateSendIn(_In):
    to: str = Field(min_length=5, max_length=32)
    template_name: str | None = Field(default=None, max_length=200)  # defaults to channel config
    language: str | None = None
    parameters: list = Field(default=[], max_length=20)


def tenant(x_api_key: str = Header(default="")):
    if x_api_key.startswith("ss_"):
        identity = accounts.resolve(store, x_api_key, "company")
        t = store.get_company(identity["tenant_id"]) if identity else None
    else:
        t = store.tenant_for_key(x_api_key)
    if not t:
        raise HTTPException(401, "invalid or missing X-API-Key")
    return t


def admin(x_admin_key: str = Header(default="")):
    """Developer/owner scope. Tenant API keys never satisfy this."""
    expected = os.environ.get("ADMIN_API_KEY", "")
    if not expected:
        raise HTTPException(503, "ADMIN_API_KEY is not configured")
    if x_admin_key.startswith("ss_") and accounts.resolve(store, x_admin_key, "admin"):
        return True
    if not x_admin_key or not hmac.compare_digest(
            hash_key(x_admin_key), hash_key(expected)):
        raise HTTPException(401, "invalid or missing X-Admin-Key")
    return True


@app.get("/health")
@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/readyz")
def ready():
    """Ready only when DB (and Redis, if configured) answer: the load
    balancer drains replicas that fail this."""
    try:
        store.ping()
    except Exception:
        raise HTTPException(503, "database unavailable")
    result = {"ok": True, "db": True, "dialect": store.dialect,
              "shared": shared_store.backend}
    if shared_store.backend == "redis":
        try:
            result["redis"] = shared_store.ping()
        except Exception:
            raise HTTPException(503, "redis unavailable")
    return result


@app.on_event("shutdown")
def _graceful_shutdown():
    """Drain: close DB pools after in-flight requests finish (uvicorn
    stops accepting new connections before running shutdown handlers)."""
    try:
        store.close()
    except Exception:
        logger.exception("error closing database pools on shutdown")


@app.post("/tenants", status_code=201)
def create_tenant(body: TenantIn, request: Request):
    """Create a company. Requires X-Admin-Key, unless the explicit dev-only
    ALLOW_UNAUTHENTICATED_BOOTSTRAP=1 flag is set. Returns API key once."""
    if os.environ.get("ALLOW_UNAUTHENTICATED_BOOTSTRAP") != "1":
        admin(request.headers.get("x-admin-key", ""))
    try:
        return store.create_tenant(body.name, body.sector, body.contact,
                                   body.status)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/company/overview")
def company_overview(t=Depends(tenant)):
    return {**store.company_overview(t["id"]), "name": t["name"], "status": t["status"]}


@app.get("/company")
def my_company(t=Depends(tenant)):
    return store.get_company(t["id"])


@app.get("/employees")
def list_employees(t=Depends(tenant), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_employees(t["id"], limit, offset)


@app.post("/employees", status_code=201)
def create_employee(body: EmployeeIn, t=Depends(tenant)):
    try:
        return store.create_employee(t["id"], body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/employees/{eid}")
def get_employee(eid: str, t=Depends(tenant)):
    emp = store.get_employee(t["id"], eid)
    if not emp:
        raise HTTPException(404, "employee not found")
    return emp


@app.patch("/employees/{eid}")
def update_employee(eid: str, body: EmployeePatch, t=Depends(tenant)):
    try:
        emp = store.update_employee(
            t["id"], eid, body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not emp:
        raise HTTPException(404, "employee not found")
    return emp


@app.delete("/employees/{eid}")
def delete_employee(eid: str, t=Depends(tenant)):
    return _delete_employee(t["id"], eid)


def _delete_employee(tid, eid):
    try:
        deleted = store.delete_employee(tid, eid)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    if not deleted:
        raise HTTPException(404, "employee not found")
    return {"deleted": True}


@app.get("/connectors")
def list_connectors(t=Depends(tenant), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_connectors(t["id"], limit, offset)


@app.post("/connectors", status_code=201, dependencies=[Depends(admin)])
def create_connector(body: ConnectorIn, t=Depends(tenant)):
    try:
        return store.create_connector(t["id"], body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.patch("/connectors/{cid}", dependencies=[Depends(admin)])
def update_connector(cid: str, body: ConnectorPatch, t=Depends(tenant)):
    try:
        conn = store.update_connector(t["id"], cid,
                                      body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not conn:
        raise HTTPException(404, "connector not found")
    return conn


@app.delete("/connectors/{cid}")
def delete_connector(cid: str, t=Depends(tenant)):
    if not store.delete_connector(t["id"], cid):
        raise HTTPException(404, "connector not found")
    return {"deleted": True}


@app.get("/connectors/{cid}/health")
def connector_health(cid: str, t=Depends(tenant)):
    row = store.get_connector(t["id"], cid)
    if not row:
        raise HTTPException(404, "connector not found")
    return build_connector(row).health()


@app.post("/knowledge/preview")
async def knowledge_preview(request: Request, extension: str = Query(max_length=16), t=Depends(tenant)):
    if not rate_limiter.allow("preview:" + t["id"], 12):
        raise HTTPException(429, "preview limit")
    if extension not in documents.FORMATS:
        raise HTTPException(415, "unsupported file")
    data = await request.body()
    if len(data) > documents.MAX_FILE:
        raise HTTPException(413, "file too large")
    try:
        return await run_in_threadpool(documents.preview, extension, data)
    except ValueError as exc:
        raise HTTPException(429 if str(exc) == "busy" else 422, "cannot extract text")


@app.get("/employees/{eid}/knowledge")
def list_knowledge(eid: str, t=Depends(tenant)):
    if not store.get_employee(t["id"], eid):
        raise HTTPException(404, "employee not found")
    return store.knowledge_documents(t["id"], eid)


@app.post("/employees/{eid}/knowledge", status_code=201)
def add_knowledge(eid: str, body: KnowledgeIn, t=Depends(tenant)):
    try:
        doc = store.add_knowledge(t["id"], eid, body.title, body.body)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    if not doc:
        raise HTTPException(404, "employee not found")
    return doc


@app.delete("/employees/{eid}/knowledge/{doc_id}")
def delete_knowledge(eid: str, doc_id: str, t=Depends(tenant)):
    if not store.delete_knowledge(t["id"], eid, doc_id):
        raise HTTPException(404, "document not found")
    return {"deleted": True}


@app.post("/employees/{eid}/chat")
def chat(eid: str, body: ChatIn, t=Depends(tenant),
         idempotency_key: str = Header(default="", max_length=128)):
    emp = store.get_employee(t["id"], eid)
    if not emp:
        raise HTTPException(404, "employee not found")
    return run_chat(store, t["id"], emp, body.question, body.contact,
                    idempotency_key=idempotency_key or None)


@app.api_route("/employees/{eid}/web-link", methods=["GET", "POST", "DELETE"])
def manage_web_link(eid: str, request: Request, t=Depends(tenant)):
    action = {"GET": "read", "POST": "enable", "DELETE": "disable"}[request.method]
    try:
        link = store.web_link(t["id"], eid, action)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if link is None:
        raise HTTPException(404, "employee not found")
    return {**link, "origin": os.getenv("PUBLIC_CHAT_ORIGIN", "").rstrip("/")}


@app.get("/conversations/{cid}/messages")
def conversation_messages(cid: str, t=Depends(tenant)):
    if not store.get_conversation(t["id"], cid):
        raise HTTPException(404, "conversation not found")
    return store.recent_messages(t["id"], cid)


class GuestLink(_In):
    token: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")


class GuestChat(GuestLink, ChatIn):
    session: str = Field(pattern=r"^[a-f0-9]{32}$")


def guest_access(request, token):
    if not rate_limiter.allow("guest:" + client_ip(request), 30):
        raise HTTPException(429, "slow down")
    emp = store.guest_employee(token)
    if not emp:
        raise HTTPException(404, "channel unavailable")
    if not rate_limiter.allow("web:" + emp["id"], 150):
        raise HTTPException(429, "channel busy")
    return emp


access.register(app, store, tenant, admin, guest_access, rate_limiter, client_ip)


@app.post("/public/profile")
def guest_profile(body: GuestLink, request: Request):
    emp = guest_access(request, body.token)
    return {"name": emp["name"], "company": emp["company_name"],
            "voice": "voice" in emp["allowed_tools"], "role": emp["role"],
            "login_required": store.web_policy(emp["tenant_id"], emp["id"])["login_required"],
            "request_label": scope.ROLE_REQUESTS[emp["role"]] if scope.can_request(emp) else None}


@app.post("/public/chat")
def guest_chat(body: GuestChat, request: Request, x_session: str = Header(default="")):
    if not body.question.strip():
        raise HTTPException(422, "empty question")
    emp = guest_access(request, body.token)
    tid, eid = emp["tenant_id"], emp["id"]
    policy = store.web_policy(tid, eid)
    user = access.customer_for(store, emp, body.token, x_session, policy["login_required"])
    reason = scope.classify(body.question, policy["topics"], body.contact)
    if reason:
        result = scope.decline(store, emp, reason)
        return {"answer": result["answer"], "escalated": False}
    visitor = "web-" + hash_key(body.token + (user["id"] if user else body.session))[:24]
    conv = store.get_or_create_conversation(tid, eid, "web-" + eid, visitor, "web")
    cid = conv["id"]
    message = body.question.strip()
    contact = user["email"] if user else body.contact.strip()
    if contact:
        message += "\n" + contact
    store.log_conversation_message(cid, "in", message, tenant_id=tid)
    if conv["needs_human"]:
        result = {"answer": "سُجّلت رسالتك للمراجعة من فريق الشركة.", "escalated": True}
    else:
        result = run_chat(store, tid, emp, body.question, contact, public=True)
    if result["escalated"]:
        store.set_conversation_needs_human(cid, True)
    store.log_conversation_message(cid, "out", result["answer"], tenant_id=tid)
    return {"answer": result["answer"], "escalated": result["escalated"]}


@app.get("/leads")
def leads(t=Depends(tenant), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_leads(t["id"], limit, offset)


@app.get("/audit")
def audit(t=Depends(tenant), limit: int = Query(100, ge=1, le=500),
          offset: int = Query(0, ge=0)):
    return store.list_audit(t["id"], limit, offset)


# -- WhatsApp channels ---------------------------------------------------
@app.get("/channels")
def list_channels(t=Depends(tenant), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_channels(t["id"], limit, offset)


@app.post("/channels", status_code=201, dependencies=[Depends(admin)])
def create_channel(body: ChannelIn, t=Depends(tenant)):
    try:
        return store.create_channel(t["id"], body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/channels/{cid}")
def get_channel(cid: str, t=Depends(tenant)):
    channel = store.get_channel(t["id"], cid)
    if not channel:
        raise HTTPException(404, "channel not found")
    return channel


@app.patch("/channels/{cid}", dependencies=[Depends(admin)])
def update_channel(cid: str, body: ChannelPatch, t=Depends(tenant)):
    try:
        channel = store.update_channel(
            t["id"], cid, body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not channel:
        raise HTTPException(404, "channel not found")
    return channel


@app.delete("/channels/{cid}")
def delete_channel(cid: str, t=Depends(tenant)):
    if not store.delete_channel(t["id"], cid):
        raise HTTPException(404, "channel not found")
    return {"deleted": True}


@app.post("/channels/{cid}/send-template")
def send_template(cid: str, body: TemplateSendIn, t=Depends(tenant)):
    """Send an approved template (required outside the 24h window)."""
    channel = store.get_channel(t["id"], cid)
    if not channel:
        raise HTTPException(404, "channel not found")
    name = body.template_name or channel["template_name"]
    if not name:
        raise HTTPException(422, "template_name required (body or channel config)")
    payload = build_template_payload(
        body.to, name, body.language or channel["template_language"],
        body.parameters)
    try:
        result = whatsapp_sender.send(channel, payload)
    except Exception:
        raise HTTPException(502, "whatsapp send failed")
    store.audit(t["id"], "admin", "whatsapp.template_sent",
                {"channel_id": cid, "to": body.to, "template": name})
    return {"sent": True, "result": result}


@app.get("/conversations")
def list_conversations(t=Depends(tenant), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_conversations(t["id"], limit, offset)


@app.post("/conversations/{cid}/resume")
def resume_conversation(cid: str, t=Depends(tenant)):
    conv = store.resume_conversation(t["id"], cid)
    if not conv:
        raise HTTPException(404, "conversation not found")
    return conv


# -- Employee tasks (tenant-scoped) ---------------------------------------
@app.get("/employees/{eid}/tasks")
def list_tasks(eid: str, t=Depends(tenant)):
    if not store.get_employee(t["id"], eid):
        raise HTTPException(404, "employee not found")
    return store.list_tasks(t["id"], eid)


@app.post("/employees/{eid}/tasks", status_code=201)
def create_task(eid: str, body: TaskIn, t=Depends(tenant)):
    task = store.create_task(t["id"], eid, body.model_dump())
    if not task:
        raise HTTPException(404, "employee not found")
    return task


@app.patch("/employees/{eid}/tasks/{task_id}")
def update_task(eid: str, task_id: str, body: TaskPatch, t=Depends(tenant)):
    task = store.update_task(t["id"], eid, task_id,
                             body.model_dump(exclude_unset=True))
    if not task:
        raise HTTPException(404, "task not found")
    return task


@app.delete("/employees/{eid}/tasks/{task_id}")
def delete_task(eid: str, task_id: str, t=Depends(tenant)):
    if not store.delete_task(t["id"], eid, task_id):
        raise HTTPException(404, "task not found")
    return {"deleted": True}


# -- Contracts / subscriptions / invoices (tenant-scoped, read + create) ---
@app.get("/contracts")
def list_my_contracts(t=Depends(tenant), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_contracts(t["id"], limit, offset)


@app.post("/contracts", status_code=201)
def create_my_contract(body: ContractIn, t=Depends(tenant)):
    if body.status != "draft":
        raise HTTPException(403, "Only the developer can approve a contract")
    try:
        return store.create_contract(t["id"], body.model_dump(), actor="admin")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/subscriptions")
def list_my_subscriptions(t=Depends(tenant), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_subscriptions(t["id"], limit, offset)


@app.get("/invoices")
def list_my_invoices(t=Depends(tenant), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_invoices(t["id"], limit, offset)


# -- Developer admin dashboard + cross-company API --------------------------
app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets", check_dir=False), name="assets")


@app.get("/chat", include_in_schema=False)
@app.get("/dashboard", include_in_schema=False)
@app.get("/admin", include_in_schema=False)
def admin_dashboard():
    index = STATIC_DIR / "index.html"
    if not index.exists():
        raise HTTPException(404, "dashboard not installed")
    return FileResponse(index, media_type="text/html")


@app.get("/admin/overview")
def admin_overview(_=Depends(admin)):
    return store.admin_overview()


@app.get("/admin/companies")
def admin_companies(_=Depends(admin), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_companies(limit, offset)


@app.post("/admin/companies", status_code=201)
def admin_create_company(body: TenantIn, _=Depends(admin)):
    try:
        return store.create_tenant(body.name, body.sector, body.contact,
                                   body.status)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/admin/companies/{tid}")
def admin_company(tid: str, _=Depends(admin)):
    company = store.get_company(tid)
    if not company:
        raise HTTPException(404, "company not found")
    return company


@app.patch("/admin/companies/{tid}")
def admin_update_company(tid: str, body: CompanyPatch, _=Depends(admin)):
    try:
        company = store.update_company(
            tid, body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not company:
        raise HTTPException(404, "company not found")
    return company


@app.get("/admin/companies/{tid}/employees")
def admin_company_employees(tid: str, _=Depends(admin), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    if not store.get_company(tid):
        raise HTTPException(404, "company not found")
    return store.list_employees(tid, limit, offset)


@app.post("/admin/companies/{tid}/employees", status_code=201)
def admin_create_employee(tid: str, body: EmployeeIn, _=Depends(admin)):
    if not store.get_company(tid):
        raise HTTPException(404, "company not found")
    try:
        return store.create_employee(tid, body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/admin/companies/{tid}/connectors")
def admin_company_connectors(tid: str, _=Depends(admin), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    if not store.get_company(tid):
        raise HTTPException(404, "company not found")
    return store.list_connectors(tid, limit, offset)


@app.get("/admin/employees")
def admin_employees(_=Depends(admin), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_all_employees(limit, offset)


@app.patch("/admin/employees/{eid}")
def admin_update_employee(eid: str, body: EmployeePatch, _=Depends(admin)):
    emp = store.find_employee(eid)
    if not emp:
        raise HTTPException(404, "employee not found")
    try:
        return store.update_employee(
            emp["tenant_id"], eid, body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.delete("/admin/employees/{eid}")
def admin_delete_employee(eid: str, _=Depends(admin)):
    emp = store.find_employee(eid)
    if not emp:
        raise HTTPException(404, "employee not found")
    return _delete_employee(emp["tenant_id"], eid)


@app.get("/admin/employees/{eid}/tasks")
def admin_list_tasks(eid: str, _=Depends(admin)):
    emp = store.find_employee(eid)
    if not emp:
        raise HTTPException(404, "employee not found")
    return store.list_tasks(emp["tenant_id"], eid)


@app.post("/admin/employees/{eid}/tasks", status_code=201)
def admin_create_task(eid: str, body: TaskIn, _=Depends(admin)):
    emp = store.find_employee(eid)
    if not emp:
        raise HTTPException(404, "employee not found")
    return store.create_task(emp["tenant_id"], eid, body.model_dump(),
                             actor="developer")


@app.patch("/admin/employees/{eid}/tasks/{task_id}")
def admin_update_task(eid: str, task_id: str, body: TaskPatch,
                      _=Depends(admin)):
    emp = store.find_employee(eid)
    if not emp:
        raise HTTPException(404, "employee not found")
    task = store.update_task(emp["tenant_id"], eid, task_id,
                             body.model_dump(exclude_unset=True),
                             actor="developer")
    if not task:
        raise HTTPException(404, "task not found")
    return task


@app.delete("/admin/employees/{eid}/tasks/{task_id}")
def admin_delete_task(eid: str, task_id: str, _=Depends(admin)):
    emp = store.find_employee(eid)
    if not emp or not store.delete_task(emp["tenant_id"], eid, task_id,
                                        actor="developer"):
        raise HTTPException(404, "task not found")
    return {"deleted": True}


@app.get("/admin/contracts")
def admin_contracts(_=Depends(admin), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_contracts(None, limit, offset)


@app.post("/admin/contracts", status_code=201)
def admin_create_contract(body: ContractIn, _=Depends(admin)):
    if not body.tenant_id:
        raise HTTPException(422, "tenant_id (company) required")
    try:
        contract = store.create_contract(body.tenant_id, body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not contract:
        raise HTTPException(404, "company not found")
    return contract


@app.patch("/admin/contracts/{cid}")
def admin_update_contract(cid: str, body: ContractPatch, _=Depends(admin)):
    contract = store.find_contract(cid)
    if not contract:
        raise HTTPException(404, "contract not found")
    try:
        return store.update_contract(contract["tenant_id"], cid,
                                     body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.delete("/admin/contracts/{cid}")
def admin_delete_contract(cid: str, _=Depends(admin)):
    contract = store.find_contract(cid)
    if not contract or not store.delete_contract(contract["tenant_id"], cid):
        raise HTTPException(404, "contract not found")
    return {"deleted": True}


@app.get("/admin/subscriptions")
def admin_subscriptions(_=Depends(admin), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_subscriptions(None, limit, offset)


@app.post("/admin/subscriptions", status_code=201)
def admin_create_subscription(body: SubscriptionIn, _=Depends(admin)):
    if not body.tenant_id:
        raise HTTPException(422, "tenant_id (company) required")
    try:
        sub = store.create_subscription(body.tenant_id, body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not sub:
        raise HTTPException(404, "company not found")
    return sub


@app.patch("/admin/subscriptions/{sid}")
def admin_update_subscription(sid: str, body: SubscriptionPatch,
                              _=Depends(admin)):
    sub = store.find_subscription(sid)
    if not sub:
        raise HTTPException(404, "subscription not found")
    try:
        return store.update_subscription(sub["tenant_id"], sid,
                                         body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.delete("/admin/subscriptions/{sid}")
def admin_delete_subscription(sid: str, _=Depends(admin)):
    sub = store.find_subscription(sid)
    if not sub or not store.delete_subscription(sub["tenant_id"], sid):
        raise HTTPException(404, "subscription not found")
    return {"deleted": True}


@app.post("/admin/subscriptions/{sid}/generate-invoice", status_code=201)
def admin_generate_invoice(sid: str, _=Depends(admin)):
    sub = store.find_subscription(sid)
    if not sub:
        raise HTTPException(404, "subscription not found")
    return store.generate_invoice(sub["tenant_id"], sid)


@app.get("/admin/invoices")
def admin_invoices(_=Depends(admin), limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    return store.list_invoices(None, limit, offset)


@app.post("/admin/invoices/{iid}/mark-paid")
def admin_mark_paid(iid: str, _=Depends(admin)):
    inv = store.find_invoice(iid)
    if not inv:
        raise HTTPException(404, "invoice not found")
    return store.mark_invoice_paid(inv["tenant_id"], iid)


# -- WhatsApp webhook (called by Meta, no API key) ------------------------
@app.get("/webhooks/whatsapp")
def whatsapp_verify(request: Request):
    params = request.query_params
    if params.get("hub.mode") == "subscribe" and store.channel_by_verify_token(
            params.get("hub.verify_token", "")):
        return PlainTextResponse(params.get("hub.challenge", ""))
    raise HTTPException(403, "verification failed")


@app.post("/webhooks/whatsapp")
async def whatsapp_webhook(request: Request):
    body = await request.body()
    if len(body) > _env_int("MAX_BODY_BYTES", 262144, 1024, 10 * 1024 * 1024):
        raise HTTPException(413, "request body too large")
    secret = os.environ.get("WHATSAPP_APP_SECRET")
    if not secret:
        raise HTTPException(503, "webhook signature secret not configured")
    if secret and not verify_signature(
            secret, body, request.headers.get("x-hub-signature-256", "")):
        raise HTTPException(403, "invalid signature")
    try:
        payload = json.loads(body or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(400, "invalid JSON")
    return {"ok": True, "results": await run_in_threadpool(
        process_webhook, store, payload, whatsapp_sender)}
