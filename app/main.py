"""FastAPI admin + chat API. Auth: X-API-Key header (per tenant, hashed).

WhatsApp webhook endpoints are unauthenticated by API key (Meta calls them);
they are protected by the per-channel verify token (GET handshake) and the
X-Hub-Signature-256 HMAC when WHATSAPP_APP_SECRET is set.
"""
import json
import os

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from .connectors import build_connector
from .runtime import chat as run_chat
from .store import Store
from .whatsapp import (WhatsAppSender, build_template_payload,
                       process_webhook, verify_signature)

store = Store(os.environ.get("PLATFORM_DB", "platform.db"))
app = FastAPI(title="AI Employees Platform", version="0.2.0")
# Injectable for tests; default sends via Graph API with urllib.
whatsapp_sender = WhatsAppSender()


class TenantIn(BaseModel):
    name: str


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


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/tenants", status_code=201)
def create_tenant(body: TenantIn):
    """Bootstrap only — protect/remove in production. Returns key once."""
    return store.create_tenant(body.name)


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
