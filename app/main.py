"""FastAPI admin + chat API. Auth: X-API-Key header (per tenant, hashed).

WhatsApp webhook endpoints are unauthenticated by API key (Meta calls them);
they are protected by the per-channel verify token (GET handshake) and the
X-Hub-Signature-256 HMAC when WHATSAPP_APP_SECRET is set.
"""
import hmac
import json
import os
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from .connectors import build_connector
from .runtime import chat as run_chat
from .store import Store, hash_key
from .whatsapp import (WhatsAppSender, build_template_payload,
                       process_webhook, verify_signature)

store = Store(os.environ.get("PLATFORM_DB", "platform.db"))
app = FastAPI(title="AI Employees Platform", version="0.3.0")
STATIC_DIR = Path(__file__).parent / "static"
# Injectable for tests; default sends via Graph API with urllib.
whatsapp_sender = WhatsAppSender()


class TenantIn(BaseModel):
    name: str
    sector: str = ""
    contact: str = ""
    status: str = "active"


class CompanyPatch(BaseModel):
    name: str | None = None
    sector: str | None = None
    contact: str | None = None
    status: str | None = None


class TaskIn(BaseModel):
    title: str
    description: str = ""
    trigger_note: str = ""
    enabled: bool = True


class TaskPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    trigger_note: str | None = None
    enabled: bool | None = None


class ContractIn(BaseModel):
    tenant_id: str | None = None  # required on /admin, ignored tenant-scoped
    employee_id: str | None = None
    job_title: str
    role: str = ""
    start_date: str = ""
    end_date: str = ""
    monthly_price: float = 0
    currency: str = "SAR"
    status: str = "draft"
    terms: str = ""


class ContractPatch(BaseModel):
    employee_id: str | None = None
    job_title: str | None = None
    role: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    monthly_price: float | None = None
    currency: str | None = None
    status: str | None = None
    terms: str | None = None


class SubscriptionIn(BaseModel):
    tenant_id: str | None = None  # required on /admin, ignored tenant-scoped
    plan_name: str
    monthly_price: float = 0
    currency: str = "SAR"
    status: str = "active"
    current_period_start: str | None = None
    current_period_end: str | None = None


class SubscriptionPatch(BaseModel):
    plan_name: str | None = None
    monthly_price: float | None = None
    currency: str | None = None
    status: str | None = None
    current_period_start: str | None = None
    current_period_end: str | None = None
    next_billing_date: str | None = None


class EmployeeIn(BaseModel):
    name: str
    role: str = "customer_service"
    instructions: str = ""
    model: str = "local-fallback"
    channels: list = ["web"]
    allowed_tools: list = ["search_records"]
    allow_writes: bool = False
    active: bool = True
    connector_id: str | None = None
    tasks: list = []  # [{title, description, trigger_note, enabled}]


class EmployeePatch(BaseModel):
    name: str | None = None
    role: str | None = None
    instructions: str | None = None
    model: str | None = None
    channels: list | None = None
    allowed_tools: list | None = None
    allow_writes: bool | None = None
    active: bool | None = None
    connector_id: str | None = None
    tasks: list | None = None  # replace-all when provided


class ConnectorIn(BaseModel):
    name: str
    type: str  # csv | sql | rest
    config: dict = {}
    mapping: dict = {}


class ConnectorPatch(BaseModel):
    name: str | None = None
    config: dict | None = None
    mapping: dict | None = None


class ChatIn(BaseModel):
    question: str
    contact: str = ""


class ChannelIn(BaseModel):
    type: str = "whatsapp"
    name: str = ""
    phone_number_id: str
    waba_id: str = ""
    verify_token: str
    access_token_env: str  # env var NAME holding the token, never the token
    employee_id: str
    active: bool = True
    template_name: str = ""
    template_language: str = "ar"


class ChannelPatch(BaseModel):
    name: str | None = None
    phone_number_id: str | None = None
    waba_id: str | None = None
    verify_token: str | None = None
    access_token_env: str | None = None
    employee_id: str | None = None
    active: bool | None = None
    template_name: str | None = None
    template_language: str | None = None


class TemplateSendIn(BaseModel):
    to: str
    template_name: str | None = None  # defaults to channel config
    language: str | None = None
    parameters: list = []


def tenant(x_api_key: str = Header(default="")):
    t = store.tenant_for_key(x_api_key)
    if not t:
        raise HTTPException(401, "invalid or missing X-API-Key")
    return t


def admin(x_admin_key: str = Header(default="")):
    """Developer/owner scope. Tenant API keys never satisfy this."""
    expected = os.environ.get("ADMIN_API_KEY", "")
    if not expected:
        raise HTTPException(503, "ADMIN_API_KEY is not configured")
    if not x_admin_key or not hmac.compare_digest(
            hash_key(x_admin_key), hash_key(expected)):
        raise HTTPException(401, "invalid or missing X-Admin-Key")
    return True


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/tenants", status_code=201)
def create_tenant(body: TenantIn):
    """Bootstrap only — protect/remove in production. Returns key once."""
    try:
        return store.create_tenant(body.name, body.sector, body.contact,
                                   body.status)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/company")
def my_company(t=Depends(tenant)):
    return store.get_company(t["id"])


@app.get("/employees")
def list_employees(t=Depends(tenant)):
    return store.list_employees(t["id"])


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
    if not store.delete_employee(t["id"], eid):
        raise HTTPException(404, "employee not found")
    return {"deleted": True}


@app.get("/connectors")
def list_connectors(t=Depends(tenant)):
    return store.list_connectors(t["id"])


@app.post("/connectors", status_code=201)
def create_connector(body: ConnectorIn, t=Depends(tenant)):
    return store.create_connector(t["id"], body.model_dump())


@app.patch("/connectors/{cid}")
def update_connector(cid: str, body: ConnectorPatch, t=Depends(tenant)):
    conn = store.update_connector(t["id"], cid, body.model_dump(exclude_unset=True))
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


@app.post("/employees/{eid}/chat")
def chat(eid: str, body: ChatIn, t=Depends(tenant)):
    emp = store.get_employee(t["id"], eid)
    if not emp:
        raise HTTPException(404, "employee not found")
    return run_chat(store, t["id"], emp, body.question, body.contact)


@app.get("/leads")
def leads(t=Depends(tenant)):
    return store.list_leads(t["id"])


@app.get("/audit")
def audit(t=Depends(tenant)):
    return store.list_audit(t["id"])


# -- WhatsApp channels ---------------------------------------------------
@app.get("/channels")
def list_channels(t=Depends(tenant)):
    return store.list_channels(t["id"])


@app.post("/channels", status_code=201)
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


@app.patch("/channels/{cid}")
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
    except Exception as e:
        raise HTTPException(502, f"whatsapp send failed: {e}")
    store.audit(t["id"], "admin", "whatsapp.template_sent",
                {"channel_id": cid, "to": body.to, "template": name})
    return {"sent": True, "result": result}


@app.get("/conversations")
def list_conversations(t=Depends(tenant)):
    return store.list_conversations(t["id"])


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
def list_my_contracts(t=Depends(tenant)):
    return store.list_contracts(t["id"])


@app.post("/contracts", status_code=201)
def create_my_contract(body: ContractIn, t=Depends(tenant)):
    try:
        return store.create_contract(t["id"], body.model_dump(), actor="admin")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/subscriptions")
def list_my_subscriptions(t=Depends(tenant)):
    return store.list_subscriptions(t["id"])


@app.get("/invoices")
def list_my_invoices(t=Depends(tenant)):
    return store.list_invoices(t["id"])


# -- Developer admin dashboard + cross-company API --------------------------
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
def admin_companies(_=Depends(admin)):
    return store.list_companies()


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
def admin_company_employees(tid: str, _=Depends(admin)):
    if not store.get_company(tid):
        raise HTTPException(404, "company not found")
    return store.list_employees(tid)


@app.post("/admin/companies/{tid}/employees", status_code=201)
def admin_create_employee(tid: str, body: EmployeeIn, _=Depends(admin)):
    if not store.get_company(tid):
        raise HTTPException(404, "company not found")
    try:
        return store.create_employee(tid, body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/admin/companies/{tid}/connectors")
def admin_company_connectors(tid: str, _=Depends(admin)):
    if not store.get_company(tid):
        raise HTTPException(404, "company not found")
    return store.list_connectors(tid)


@app.get("/admin/employees")
def admin_employees(_=Depends(admin)):
    return store.list_all_employees()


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
    if not emp or not store.delete_employee(emp["tenant_id"], eid):
        raise HTTPException(404, "employee not found")
    return {"deleted": True}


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
def admin_contracts(_=Depends(admin)):
    return store.list_contracts()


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
def admin_subscriptions(_=Depends(admin)):
    return store.list_subscriptions()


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
def admin_invoices(_=Depends(admin)):
    return store.list_invoices()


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
    secret = os.environ.get("WHATSAPP_APP_SECRET")
    if secret and not verify_signature(
            secret, body, request.headers.get("x-hub-signature-256", "")):
        raise HTTPException(403, "invalid signature")
    try:
        payload = json.loads(body or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(400, "invalid JSON")
    return {"ok": True, "results": process_webhook(store, payload, whatsapp_sender)}
