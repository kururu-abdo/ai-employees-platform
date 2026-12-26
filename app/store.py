"""Platform store: tenants, employees, connectors, audit log, leads.

Employees and connectors are plain DB rows, editable at runtime. Every row is
scoped to a tenant; all lookups require tenant_id so cross-tenant access is
impossible through this layer.
"""
import hashlib
import json
import secrets
import sqlite3
import time
import uuid

ROLES = {"customer_service", "marketing", "sales", "seo", "social"}
TOOLS = {"search_records", "create_lead"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, api_key_hash TEXT NOT NULL,
  created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS employees (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
  name TEXT NOT NULL, role TEXT NOT NULL, instructions TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT 'local-fallback', channels TEXT NOT NULL DEFAULT '["web"]',
  allowed_tools TEXT NOT NULL DEFAULT '["search_records"]',
  allow_writes INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
  connector_id TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS connectors (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
  name TEXT NOT NULL, type TEXT NOT NULL, config TEXT NOT NULL DEFAULT '{}',
  mapping TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, actor TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS leads (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, employee_id TEXT NOT NULL,
  record_id TEXT, contact TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, employee_id TEXT NOT NULL,
  question TEXT NOT NULL, answer TEXT NOT NULL, citations TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL);
"""


def _id():
    return uuid.uuid4().hex[:16]


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class Store:
    def __init__(self, path="platform.db"):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # -- tenants / auth -------------------------------------------------
    def create_tenant(self, name):
        tid, key = _id(), "ak_" + secrets.token_urlsafe(24)
        self.conn.execute(
            "INSERT INTO tenants VALUES (?,?,?,?)", (tid, name, hash_key(key), time.time()))
        self.conn.commit()
        self.audit(tid, "system", "tenant.created", {"name": name})
        return {"id": tid, "name": name, "api_key": key}  # key shown once

    def tenant_for_key(self, key):
        if not key:
            return None
        row = self.conn.execute(
            "SELECT * FROM tenants WHERE api_key_hash=?", (hash_key(key),)).fetchone()
        return dict(row) if row else None

    # -- audit ----------------------------------------------------------
    def audit(self, tenant_id, actor, action, detail=None):
        self.conn.execute(
            "INSERT INTO audit_log VALUES (?,?,?,?,?,?)",
            (_id(), tenant_id, actor, action, json.dumps(detail or {}), time.time()))
        self.conn.commit()

    def list_audit(self, tenant_id, limit=100):
        rows = self.conn.execute(
            "SELECT * FROM audit_log WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?",
            (tenant_id, limit)).fetchall()
        return [self._row(r) for r in rows]

    # -- employees ------------------------------------------------------
    def create_employee(self, tenant_id, data):
        if data.get("role", "customer_service") not in ROLES:
            raise ValueError(f"role must be one of {sorted(ROLES)}")
        eid, now = _id(), time.time()
        self.conn.execute(
            "INSERT INTO employees VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (eid, tenant_id, data["name"], data.get("role", "customer_service"),
             data.get("instructions", ""), data.get("model", "local-fallback"),
             json.dumps(data.get("channels", ["web"])),
             json.dumps(data.get("allowed_tools", ["search_records"])),
             1 if data.get("allow_writes") else 0,
             1 if data.get("active", True) else 0,
             data.get("connector_id"), now, now))
        self.conn.commit()
        self.audit(tenant_id, "admin", "employee.created", {"employee_id": eid})
        return self.get_employee(tenant_id, eid)

    def get_employee(self, tenant_id, eid):
        row = self.conn.execute(
            "SELECT * FROM employees WHERE id=? AND tenant_id=?", (eid, tenant_id)).fetchone()
        return self._employee(row) if row else None

    def list_employees(self, tenant_id):
        rows = self.conn.execute(
            "SELECT * FROM employees WHERE tenant_id=? ORDER BY created_at", (tenant_id,)).fetchall()
        return [self._employee(r) for r in rows]

    def update_employee(self, tenant_id, eid, data):
        emp = self.get_employee(tenant_id, eid)
        if not emp:
            return None
        if "role" in data and data["role"] not in ROLES:
            raise ValueError(f"role must be one of {sorted(ROLES)}")
        fields = {"name": "name", "role": "role", "instructions": "instructions",
                  "model": "model", "connector_id": "connector_id"}
        sets, vals = [], []
        for k, col in fields.items():
            if k in data:
                sets.append(f"{col}=?"); vals.append(data[k])
        for k in ("channels", "allowed_tools"):
            if k in data:
                sets.append(f"{k}=?"); vals.append(json.dumps(data[k]))
        for k in ("allow_writes", "active"):
            if k in data:
                sets.append(f"{k}=?"); vals.append(1 if data[k] else 0)
        if sets:
            sets.append("updated_at=?"); vals += [time.time(), eid, tenant_id]
            self.conn.execute(
                f"UPDATE employees SET {','.join(sets)} WHERE id=? AND tenant_id=?", vals)
            self.conn.commit()
        self.audit(tenant_id, "admin", "employee.updated",
                   {"employee_id": eid, "changed": sorted(data.keys())})
        return self.get_employee(tenant_id, eid)

    def delete_employee(self, tenant_id, eid):
        cur = self.conn.execute(
            "DELETE FROM employees WHERE id=? AND tenant_id=?", (eid, tenant_id))
        self.conn.commit()
        if cur.rowcount:
            self.audit(tenant_id, "admin", "employee.deleted", {"employee_id": eid})
        return bool(cur.rowcount)

    # -- connectors -----------------------------------------------------
    def create_connector(self, tenant_id, data):
        cid, now = _id(), time.time()
        self.conn.execute(
            "INSERT INTO connectors VALUES (?,?,?,?,?,?,?,?)",
            (cid, tenant_id, data["name"], data["type"],
             json.dumps(data.get("config", {})), json.dumps(data.get("mapping", {})),
             now, now))
        self.conn.commit()
        self.audit(tenant_id, "admin", "connector.created", {"connector_id": cid})
        return self.get_connector(tenant_id, cid)

    def get_connector(self, tenant_id, cid):
        if not cid:
            return None
        row = self.conn.execute(
            "SELECT * FROM connectors WHERE id=? AND tenant_id=?", (cid, tenant_id)).fetchone()
        return self._connector(row) if row else None

    def list_connectors(self, tenant_id):
        rows = self.conn.execute(
            "SELECT * FROM connectors WHERE tenant_id=? ORDER BY created_at", (tenant_id,)).fetchall()
        return [self._connector(r) for r in rows]

    def update_connector(self, tenant_id, cid, data):
        if not self.get_connector(tenant_id, cid):
            return None
        sets, vals = [], []
        if "name" in data:
            sets.append("name=?"); vals.append(data["name"])
        for k in ("config", "mapping"):
            if k in data:
                sets.append(f"{k}=?"); vals.append(json.dumps(data[k]))
        if sets:
            sets.append("updated_at=?"); vals += [time.time(), cid, tenant_id]
            self.conn.execute(
                f"UPDATE connectors SET {','.join(sets)} WHERE id=? AND tenant_id=?", vals)
            self.conn.commit()
        self.audit(tenant_id, "admin", "connector.updated",
                   {"connector_id": cid, "changed": sorted(data.keys())})
        return self.get_connector(tenant_id, cid)

    def delete_connector(self, tenant_id, cid):
        cur = self.conn.execute(
            "DELETE FROM connectors WHERE id=? AND tenant_id=?", (cid, tenant_id))
        self.conn.commit()
        if cur.rowcount:
            self.audit(tenant_id, "admin", "connector.deleted", {"connector_id": cid})
        return bool(cur.rowcount)

    # -- leads / messages ----------------------------------------------
    def create_lead(self, tenant_id, employee_id, record_id, contact, note):
        lid = _id()
        self.conn.execute(
            "INSERT INTO leads VALUES (?,?,?,?,?,?,?)",
            (lid, tenant_id, employee_id, record_id, contact, note, time.time()))
        self.conn.commit()
        return {"id": lid, "record_id": record_id, "contact": contact, "note": note}

    def list_leads(self, tenant_id):
        rows = self.conn.execute(
            "SELECT * FROM leads WHERE tenant_id=? ORDER BY created_at DESC", (tenant_id,)).fetchall()
        return [self._row(r) for r in rows]

    def log_message(self, tenant_id, employee_id, question, answer, citations):
        self.conn.execute(
            "INSERT INTO messages VALUES (?,?,?,?,?,?,?)",
            (_id(), tenant_id, employee_id, question, answer,
             json.dumps(citations), time.time()))
        self.conn.commit()

    # -- helpers --------------------------------------------------------
    @staticmethod
    def _row(r):
        d = dict(r)
        for k in ("detail", "citations"):
            if k in d and isinstance(d[k], str):
                try:
                    d[k] = json.loads(d[k])
                except json.JSONDecodeError:
                    pass
        return d

    def _employee(self, r):
        d = dict(r)
        d["channels"] = json.loads(d["channels"])
        d["allowed_tools"] = json.loads(d["allowed_tools"])
        d["allow_writes"] = bool(d["allow_writes"])
        d["active"] = bool(d["active"])
        return d

    def _connector(self, r):
        d = dict(r)
        d["config"] = json.loads(d["config"])
        d["mapping"] = json.loads(d["mapping"])
        return d
