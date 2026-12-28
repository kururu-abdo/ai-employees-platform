"""Access endpoints. Each realm is selected by the server, never by a login form."""
from typing import Literal

from fastapi import Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import accounts, scope


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Input):
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=12, max_length=256)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value):
        return value.casefold()


class Link(Input):
    token: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")


class CustomerLogin(Link, Credentials):
    pass


class ServiceRequest(Link):
    text: str = Field(min_length=3, max_length=1000)
    nonce: str = Field(pattern=r"^[a-f0-9]{32}$")


class Status(Input):
    status: Literal["received", "processing", "completed", "cancelled"]


class Policy(Input):
    login_required: bool
    topics: str = Field(max_length=600)


def customer_for(store, emp, link, session, required=True):
    user = accounts.resolve(store, session, "customer:" + emp["tenant_id"], link)
    if user and user["tenant_id"] == emp["tenant_id"]:
        return user
    if required or session:
        raise HTTPException(401, "customer sign-in required")
    return None


def register(app, store, tenant, admin, guest_access, limiter, client_ip):
    def authenticate(body, request, realm, link=""):
        if not limiter.allow("login:" + client_ip(request), 15):
            raise HTTPException(429, "try later")
        session = accounts.login(store, realm, body.email, body.password, link)
        if not session:
            raise HTTPException(401, "invalid credentials")
        return {"session": session}

    @app.post("/auth/admin/login")
    def login_admin(body: Credentials, request: Request):
        return authenticate(body, request, "admin")

    @app.post("/auth/company/login")
    def login_company(body: Credentials, request: Request):
        return authenticate(body, request, "company")

    @app.post("/public/login")
    def login_customer(body: CustomerLogin, request: Request):
        emp = guest_access(request, body.token)
        return authenticate(body, request, "customer:" + emp["tenant_id"], body.token)

    @app.post("/auth/logout")
    def logout(x_session: str = Header(max_length=128)):
        accounts.logout(store, x_session)
        return {"ok": True}

    def provision(body, realm, tid):
        if not accounts.enroll(store, realm, tid, body.email, body.password):
            raise HTTPException(409, "account exists")
        return {"created": True}

    # Only the original API key can grant or revoke operator access.
    def key_admin(x_admin_key: str = Header(default=""), _=Depends(admin)):
        if x_admin_key.startswith("ss_"):
            raise HTTPException(403, "use developer key")

    def key_company(x_api_key: str = Header(default=""), t=Depends(tenant)):
        if x_api_key.startswith("ss_"):
            raise HTTPException(403, "use company key")
        return t

    def remove(realm, tid, uid):
        if not accounts.revoke(store, realm, tid, uid):
            raise HTTPException(404, "account not found")
        return {"deleted": True}

    @app.get("/admin/accounts")
    def admins(_=Depends(key_admin)):
        return accounts.list_accounts(store, "admin", None)

    @app.post("/admin/accounts", status_code=201)
    def add_admin(body: Credentials, _=Depends(key_admin)):
        return provision(body, "admin", None)

    @app.delete("/admin/accounts/{uid}")
    def remove_admin(uid: str, _=Depends(key_admin)):
        return remove("admin", None, uid)

    @app.get("/company/accounts")
    def operators(t=Depends(key_company)):
        return accounts.list_accounts(store, "company", t["id"])

    @app.post("/company/accounts", status_code=201)
    def add_operator(body: Credentials, t=Depends(key_company)):
        return provision(body, "company", t["id"])

    @app.delete("/company/accounts/{uid}")
    def remove_operator(uid: str, t=Depends(key_company)):
        return remove("company", t["id"], uid)

    @app.get("/company/customers")
    def customers(t=Depends(tenant)):
        return accounts.list_accounts(store, "customer:" + t["id"], t["id"])

    @app.post("/company/customers", status_code=201)
    def add_customer(body: Credentials, t=Depends(tenant)):
        return provision(body, "customer:" + t["id"], t["id"])

    @app.delete("/company/customers/{uid}")
    def remove_customer(uid: str, t=Depends(tenant)):
        return remove("customer:" + t["id"], t["id"], uid)

    @app.get("/employees/{eid}/policy")
    def get_policy(eid: str, t=Depends(tenant)):
        data = store.web_policy(t["id"], eid)
        if not data:
            raise HTTPException(404, "employee not found")
        return data

    @app.patch("/employees/{eid}/policy")
    def update_policy(eid: str, body: Policy, t=Depends(tenant)):
        data = store.web_policy(t["id"], eid, body.model_dump())
        if not data:
            raise HTTPException(404, "employee not found")
        return data

    @app.post("/public/my-requests")
    def my_requests(body: Link, request: Request, x_session: str = Header(default="")):
        emp = guest_access(request, body.token)
        user = customer_for(store, emp, body.token, x_session)
        return store.my_requests(emp, user)

    @app.post("/public/requests", status_code=201)
    def submit(body: ServiceRequest, request: Request, x_session: str = Header(default="")):
        emp = guest_access(request, body.token)
        user = customer_for(store, emp, body.token, x_session)
        policy = store.web_policy(emp["tenant_id"], emp["id"])
        if not scope.can_request(emp) or not scope.allows_request(emp, policy["topics"], body.text):
            store.audit(emp["tenant_id"], "customer", "request.blocked", {"employee_id": emp["id"]})
            raise HTTPException(403, "outside employee scope")
        return {"id": store.submit_request(emp, user, body.text.strip(), body.nonce)}

    @app.patch("/leads/{lead_id}/status")
    def update_status(lead_id: str, body: Status, t=Depends(tenant)):
        if not store.set_request_status(t["id"], lead_id, body.status):
            raise HTTPException(404, "request not found")
        return {"status": body.status}
