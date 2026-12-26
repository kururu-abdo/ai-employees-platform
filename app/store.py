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
CREATE TABLE IF NOT EXISTS channels (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
  type TEXT NOT NULL DEFAULT 'whatsapp', name TEXT NOT NULL DEFAULT '',
  phone_number_id TEXT NOT NULL UNIQUE, waba_id TEXT NOT NULL DEFAULT '',
  verify_token TEXT NOT NULL, access_token_env TEXT NOT NULL,
  employee_id TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  template_name TEXT NOT NULL DEFAULT '', template_language TEXT NOT NULL DEFAULT 'ar',
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, employee_id TEXT NOT NULL,
  channel_id TEXT NOT NULL, channel_type TEXT NOT NULL DEFAULT 'whatsapp',
  customer_id TEXT NOT NULL, needs_human INTEGER NOT NULL DEFAULT 0,
  last_message_at REAL NOT NULL, created_at REAL NOT NULL,
  UNIQUE(channel_id, customer_id));
CREATE TABLE IF NOT EXISTS conversation_messages (
  id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, direction TEXT NOT NULL,
  body TEXT NOT NULL, external_id TEXT, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS processed_messages (
  external_id TEXT PRIMARY KEY, tenant_id TEXT, channel_id TEXT,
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

    # -- channels (WhatsApp) ---------------------------------------------
    # Access tokens are never stored: access_token_env names the env var
    # holding the token. phone_number_id is globally unique so one tenant
    # cannot claim another tenant's WhatsApp number.
    def create_channel(self, tenant_id, data):
        if data.get("type", "whatsapp") != "whatsapp":
            raise ValueError("only whatsapp channels are supported")
        if not self.get_employee(tenant_id, data.get("employee_id")):
            raise ValueError("employee_id must belong to this tenant")
        if self.channel_by_phone_number_id(data["phone_number_id"]):
            raise ValueError("phone_number_id already registered")
        cid, now = _id(), time.time()
        self.conn.execute(
            "INSERT INTO channels VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, tenant_id, "whatsapp", data.get("name", ""),
             data["phone_number_id"], data.get("waba_id", ""),
             data["verify_token"], data["access_token_env"],
             data["employee_id"], 1 if data.get("active", True) else 0,
             data.get("template_name", ""), data.get("template_language", "ar"),
             now, now))
        self.conn.commit()
        self.audit(tenant_id, "admin", "channel.created",
                   {"channel_id": cid, "type": "whatsapp",
                    "phone_number_id": data["phone_number_id"]})
        return self.get_channel(tenant_id, cid)

    def get_channel(self, tenant_id, cid):
        row = self.conn.execute(
            "SELECT * FROM channels WHERE id=? AND tenant_id=?",
            (cid, tenant_id)).fetchone()
        return self._channel(row) if row else None

    def list_channels(self, tenant_id):
        rows = self.conn.execute(
            "SELECT * FROM channels WHERE tenant_id=? ORDER BY created_at",
            (tenant_id,)).fetchall()
        return [self._channel(r) for r in rows]

    def update_channel(self, tenant_id, cid, data):
        if not self.get_channel(tenant_id, cid):
            return None
        if "employee_id" in data and not self.get_employee(
                tenant_id, data["employee_id"]):
            raise ValueError("employee_id must belong to this tenant")
        if "phone_number_id" in data:
            other = self.channel_by_phone_number_id(data["phone_number_id"])
            if other and other["id"] != cid:
                raise ValueError("phone_number_id already registered")
        fields = ("name", "phone_number_id", "waba_id", "verify_token",
                  "access_token_env", "employee_id", "template_name",
                  "template_language")
        sets, vals = [], []
        for k in fields:
            if k in data:
                sets.append(f"{k}=?"); vals.append(data[k])
        if "active" in data:
            sets.append("active=?"); vals.append(1 if data["active"] else 0)
        if sets:
            sets.append("updated_at=?"); vals += [time.time(), cid, tenant_id]
            self.conn.execute(
                f"UPDATE channels SET {','.join(sets)} WHERE id=? AND tenant_id=?",
                vals)
            self.conn.commit()
        self.audit(tenant_id, "admin", "channel.updated",
                   {"channel_id": cid, "changed": sorted(data.keys())})
        return self.get_channel(tenant_id, cid)

    def delete_channel(self, tenant_id, cid):
        cur = self.conn.execute(
            "DELETE FROM channels WHERE id=? AND tenant_id=?", (cid, tenant_id))
        self.conn.commit()
        if cur.rowcount:
            self.audit(tenant_id, "admin", "channel.deleted", {"channel_id": cid})
        return bool(cur.rowcount)

    def channel_by_phone_number_id(self, phone_number_id):
        """Webhook routing lookup (no tenant known yet)."""
        if not phone_number_id:
            return None
        row = self.conn.execute(
            "SELECT * FROM channels WHERE phone_number_id=?",
            (str(phone_number_id),)).fetchone()
        return self._channel(row) if row else None

    def channel_by_verify_token(self, verify_token):
        if not verify_token:
            return None
        row = self.conn.execute(
            "SELECT * FROM channels WHERE verify_token=? AND active=1",
            (verify_token,)).fetchone()
        return self._channel(row) if row else None

    @staticmethod
    def _channel(r):
        d = dict(r)
        d["active"] = bool(d["active"])
        return d

    # -- conversations / dedupe ------------------------------------------
    def claim_message(self, external_id, tenant_id=None, channel_id=None):
        """True first time a webhook message id is seen, False on redelivery."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO processed_messages VALUES (?,?,?,?)",
            (external_id, tenant_id, channel_id, time.time()))
        self.conn.commit()
        return bool(cur.rowcount)

    def get_or_create_conversation(self, tenant_id, employee_id, channel_id,
                                   customer_id, channel_type="whatsapp"):
        row = self.conn.execute(
            "SELECT * FROM conversations WHERE channel_id=? AND customer_id=?",
            (channel_id, customer_id)).fetchone()
        now = time.time()
        if row:
            self.conn.execute(
                "UPDATE conversations SET last_message_at=? WHERE id=?",
                (now, row["id"]))
            self.conn.commit()
            return self._conversation(self.conn.execute(
                "SELECT * FROM conversations WHERE id=?", (row["id"],)).fetchone())
        cid = _id()
        self.conn.execute(
            "INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?,?)",
            (cid, tenant_id, employee_id, channel_id, channel_type,
             customer_id, 0, now, now))
        self.conn.commit()
        return self.get_conversation(tenant_id, cid)

    def get_conversation(self, tenant_id, cid):
        row = self.conn.execute(
            "SELECT * FROM conversations WHERE id=? AND tenant_id=?",
            (cid, tenant_id)).fetchone()
        return self._conversation(row) if row else None

    def list_conversations(self, tenant_id):
        rows = self.conn.execute(
            "SELECT * FROM conversations WHERE tenant_id=? "
            "ORDER BY last_message_at DESC", (tenant_id,)).fetchall()
        return [self._conversation(r) for r in rows]

    def set_conversation_needs_human(self, conversation_id, flag):
        self.conn.execute(
            "UPDATE conversations SET needs_human=? WHERE id=?",
            (1 if flag else 0, conversation_id))
        self.conn.commit()

    def resume_conversation(self, tenant_id, cid):
        conv = self.get_conversation(tenant_id, cid)
        if not conv:
            return None
        self.set_conversation_needs_human(cid, False)
        self.audit(tenant_id, "admin", "conversation.resumed",
                   {"conversation_id": cid, "customer_id": conv["customer_id"]})
        return self.get_conversation(tenant_id, cid)

    def log_conversation_message(self, conversation_id, direction, body,
                                 external_id=None):
        self.conn.execute(
            "INSERT INTO conversation_messages VALUES (?,?,?,?,?,?)",
            (_id(), conversation_id, direction, body, external_id, time.time()))
        self.conn.commit()

    def conversation_history(self, conversation_id, limit=20):
        rows = self.conn.execute(
            "SELECT * FROM conversation_messages WHERE conversation_id=? "
            "ORDER BY created_at DESC LIMIT ?", (conversation_id, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]

    @staticmethod
    def _conversation(r):
        d = dict(r)
        d["needs_human"] = bool(d["needs_human"])
        return d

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
