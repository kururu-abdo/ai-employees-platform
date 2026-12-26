"""FastAPI admin + chat API. Auth: X-API-Key header (per tenant, hashed)."""
import os

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from .connectors import build_connector
from .runtime import chat as run_chat
from .store import Store

store = Store(os.environ.get("PLATFORM_DB", "platform.db"))
app = FastAPI(title="AI Employees Platform", version="0.1.0")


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
