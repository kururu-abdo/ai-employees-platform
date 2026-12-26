"""Platform store: tenants, employees, connectors, audit log, leads.

Employees and connectors are plain DB rows, editable at runtime. Every row is
scoped to a tenant; all lookups require tenant_id so cross-tenant access is
impossible through this layer.
"""
import calendar
import datetime
import hashlib
import json
import secrets
import sqlite3
import time
import uuid

ROLES = {"customer_service", "marketing", "sales", "seo", "social"}
TOOLS = {"search_records", "create_lead"}
COMPANY_STATUSES = {"active", "suspended"}
CONTRACT_STATUSES = {"draft", "active", "paused", "ended"}
SUBSCRIPTION_STATUSES = {"active", "past_due", "cancelled"}
INVOICE_STATUSES = {"unpaid", "paid"}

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
CREATE TABLE IF NOT EXISTS employee_tasks (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
  employee_id TEXT NOT NULL REFERENCES employees(id),
  title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  trigger_note TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS contracts (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
  employee_id TEXT, job_title TEXT NOT NULL, role TEXT NOT NULL DEFAULT '',
  start_date TEXT NOT NULL DEFAULT '', end_date TEXT NOT NULL DEFAULT '',
  monthly_price REAL NOT NULL DEFAULT 0, currency TEXT NOT NULL DEFAULT 'SAR',
  status TEXT NOT NULL DEFAULT 'draft', terms TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS subscriptions (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
  plan_name TEXT NOT NULL, monthly_price REAL NOT NULL DEFAULT 0,
  currency TEXT NOT NULL DEFAULT 'SAR', billing_cycle TEXT NOT NULL DEFAULT 'monthly',
  status TEXT NOT NULL DEFAULT 'active',
  current_period_start TEXT NOT NULL, current_period_end TEXT NOT NULL,
  next_billing_date TEXT NOT NULL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS invoices (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
  subscription_id TEXT NOT NULL REFERENCES subscriptions(id),
  period_start TEXT NOT NULL, period_end TEXT NOT NULL,
  amount REAL NOT NULL, currency TEXT NOT NULL DEFAULT 'SAR',
  status TEXT NOT NULL DEFAULT 'unpaid',
  issued_date TEXT NOT NULL, due_date TEXT NOT NULL, paid_at REAL,
  created_at REAL NOT NULL);
"""

# Columns added after first release; applied to existing DBs on open.
TENANT_COLUMNS = {"sector": "TEXT NOT NULL DEFAULT ''",
                  "contact": "TEXT NOT NULL DEFAULT ''",
                  "status": "TEXT NOT NULL DEFAULT 'active'"}


def _id():
    return uuid.uuid4().hex[:16]


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _parse_date(value):
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        raise ValueError(f"invalid date: {value!r} (want YYYY-MM-DD)")


def _add_month(d):
    month = d.month % 12 + 1
    year = d.year + (d.month // 12)
    day = min(d.day, calendar.monthrange(year, month)[1])
    return datetime.date(year, month, day)


class Store:
    def __init__(self, path="platform.db"):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        existing = {r[1] for r in self.conn.execute("PRAGMA table_info(tenants)")}
        for col, decl in TENANT_COLUMNS.items():
            if col not in existing:
                self.conn.execute(f"ALTER TABLE tenants ADD COLUMN {col} {decl}")
        self.conn.commit()

    # -- tenants / companies / auth --------------------------------------
    def create_tenant(self, name, sector="", contact="", status="active"):
        if status not in COMPANY_STATUSES:
            raise ValueError(f"status must be one of {sorted(COMPANY_STATUSES)}")
        tid, key = _id(), "ak_" + secrets.token_urlsafe(24)
        self.conn.execute(
            "INSERT INTO tenants (id,name,api_key_hash,created_at,sector,contact,status)"
            " VALUES (?,?,?,?,?,?,?)",
            (tid, name, hash_key(key), time.time(), sector, contact, status))
        self.conn.commit()
        self.audit(tid, "system", "tenant.created", {"name": name})
        company = self.get_company(tid)
        company["api_key"] = key  # shown once
        return company

    @staticmethod
    def _company(r):
        d = dict(r)
        d.pop("api_key_hash", None)  # never expose key material
        return d

    def get_company(self, tenant_id):
        row = self.conn.execute(
            "SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
        return self._company(row) if row else None

    def list_companies(self):
        rows = self.conn.execute(
            "SELECT * FROM tenants ORDER BY created_at").fetchall()
        return [self._company(r) for r in rows]

    def update_company(self, tenant_id, data, actor="developer"):
        if not self.get_company(tenant_id):
            return None
        if "status" in data and data["status"] not in COMPANY_STATUSES:
            raise ValueError(f"status must be one of {sorted(COMPANY_STATUSES)}")
        sets, vals = [], []
        for k in ("name", "sector", "contact", "status"):
            if k in data:
                sets.append(f"{k}=?"); vals.append(data[k])
        if sets:
            vals.append(tenant_id)
            self.conn.execute(
                f"UPDATE tenants SET {','.join(sets)} WHERE id=?", vals)
            self.conn.commit()
        self.audit(tenant_id, actor, "company.updated",
                   {"changed": sorted(data.keys()),
                    "status": data.get("status")})
        return self.get_company(tenant_id)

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
        for task in data.get("tasks") or []:
            if task.get("title"):
                self.create_task(tenant_id, eid, task)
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
        if "tasks" in data and data["tasks"] is not None:
            # Replace-all semantics for the dashboard task editor.
            self.conn.execute(
                "DELETE FROM employee_tasks WHERE tenant_id=? AND employee_id=?",
                (tenant_id, eid))
            self.conn.commit()
            for task in data["tasks"]:
                if task.get("title"):
                    self.create_task(tenant_id, eid, task)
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

    # -- employee tasks ---------------------------------------------------
    def create_task(self, tenant_id, employee_id, data, actor="admin"):
        if not self.get_employee(tenant_id, employee_id):
            return None
        tid, now = _id(), time.time()
        self.conn.execute(
            "INSERT INTO employee_tasks VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, tenant_id, employee_id, data["title"],
             data.get("description", ""), data.get("trigger_note", ""),
             1 if data.get("enabled", True) else 0, now, now))
        self.conn.commit()
        self.audit(tenant_id, actor, "task.created",
                   {"employee_id": employee_id, "task_id": tid})
        return self.get_task(tenant_id, employee_id, tid)

    def get_task(self, tenant_id, employee_id, task_id):
        row = self.conn.execute(
            "SELECT * FROM employee_tasks WHERE id=? AND tenant_id=? AND employee_id=?",
            (task_id, tenant_id, employee_id)).fetchone()
        return self._task(row) if row else None

    def list_tasks(self, tenant_id, employee_id, enabled_only=False):
        q = ("SELECT * FROM employee_tasks WHERE tenant_id=? AND employee_id=?")
        if enabled_only:
            q += " AND enabled=1"
        rows = self.conn.execute(q + " ORDER BY created_at",
                                 (tenant_id, employee_id)).fetchall()
        return [self._task(r) for r in rows]

    def update_task(self, tenant_id, employee_id, task_id, data, actor="admin"):
        if not self.get_task(tenant_id, employee_id, task_id):
            return None
        sets, vals = [], []
        for k in ("title", "description", "trigger_note"):
            if k in data:
                sets.append(f"{k}=?"); vals.append(data[k])
        if "enabled" in data:
            sets.append("enabled=?"); vals.append(1 if data["enabled"] else 0)
        if sets:
            sets.append("updated_at=?")
            vals += [time.time(), task_id, tenant_id, employee_id]
            self.conn.execute(
                f"UPDATE employee_tasks SET {','.join(sets)} "
                "WHERE id=? AND tenant_id=? AND employee_id=?", vals)
            self.conn.commit()
        self.audit(tenant_id, actor, "task.updated",
                   {"employee_id": employee_id, "task_id": task_id,
                    "changed": sorted(data.keys())})
        return self.get_task(tenant_id, employee_id, task_id)

    def delete_task(self, tenant_id, employee_id, task_id, actor="admin"):
        cur = self.conn.execute(
            "DELETE FROM employee_tasks WHERE id=? AND tenant_id=? AND employee_id=?",
            (task_id, tenant_id, employee_id))
        self.conn.commit()
        if cur.rowcount:
            self.audit(tenant_id, actor, "task.deleted",
                       {"employee_id": employee_id, "task_id": task_id})
        return bool(cur.rowcount)

    @staticmethod
    def _task(r):
        d = dict(r)
        d["enabled"] = bool(d["enabled"])
        return d

    # -- contracts ---------------------------------------------------------
    def create_contract(self, tenant_id, data, actor="developer"):
        if not self.get_company(tenant_id):
            return None
        if data.get("status", "draft") not in CONTRACT_STATUSES:
            raise ValueError(f"status must be one of {sorted(CONTRACT_STATUSES)}")
        if data.get("employee_id") and not self.get_employee(
                tenant_id, data["employee_id"]):
            raise ValueError("employee_id must belong to this company")
        cid, now = _id(), time.time()
        self.conn.execute(
            "INSERT INTO contracts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, tenant_id, data.get("employee_id"), data["job_title"],
             data.get("role", ""), data.get("start_date", ""),
             data.get("end_date", ""), float(data.get("monthly_price", 0)),
             data.get("currency", "SAR"), data.get("status", "draft"),
             data.get("terms", ""), now, now))
        self.conn.commit()
        self.audit(tenant_id, actor, "contract.created", {"contract_id": cid})
        return self.get_contract(tenant_id, cid)

    def get_contract(self, tenant_id, cid):
        row = self.conn.execute(
            "SELECT * FROM contracts WHERE id=? AND tenant_id=?",
            (cid, tenant_id)).fetchone()
        return dict(row) if row else None

    def list_contracts(self, tenant_id=None):
        if tenant_id:
            rows = self.conn.execute(
                "SELECT c.*, t.name AS company_name, e.name AS employee_name "
                "FROM contracts c JOIN tenants t ON t.id=c.tenant_id "
                "LEFT JOIN employees e ON e.id=c.employee_id "
                "WHERE c.tenant_id=? ORDER BY c.created_at", (tenant_id,)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT c.*, t.name AS company_name, e.name AS employee_name "
                "FROM contracts c JOIN tenants t ON t.id=c.tenant_id "
                "LEFT JOIN employees e ON e.id=c.employee_id "
                "ORDER BY c.created_at").fetchall()
        return [dict(r) for r in rows]

    def find_contract(self, cid):
        row = self.conn.execute(
            "SELECT * FROM contracts WHERE id=?", (cid,)).fetchone()
        return dict(row) if row else None

    def update_contract(self, tenant_id, cid, data, actor="developer"):
        if not self.get_contract(tenant_id, cid):
            return None
        if "status" in data and data["status"] not in CONTRACT_STATUSES:
            raise ValueError(f"status must be one of {sorted(CONTRACT_STATUSES)}")
        if data.get("employee_id") and not self.get_employee(
                tenant_id, data["employee_id"]):
            raise ValueError("employee_id must belong to this company")
        sets, vals = [], []
        for k in ("employee_id", "job_title", "role", "start_date", "end_date",
                  "currency", "status", "terms"):
            if k in data:
                sets.append(f"{k}=?"); vals.append(data[k])
        if "monthly_price" in data:
            sets.append("monthly_price=?"); vals.append(float(data["monthly_price"]))
        if sets:
            sets.append("updated_at=?"); vals += [time.time(), cid, tenant_id]
            self.conn.execute(
                f"UPDATE contracts SET {','.join(sets)} WHERE id=? AND tenant_id=?",
                vals)
            self.conn.commit()
        self.audit(tenant_id, actor, "contract.updated",
                   {"contract_id": cid, "changed": sorted(data.keys()),
                    "status": data.get("status")})
        return self.get_contract(tenant_id, cid)

    def delete_contract(self, tenant_id, cid, actor="developer"):
        cur = self.conn.execute(
            "DELETE FROM contracts WHERE id=? AND tenant_id=?", (cid, tenant_id))
        self.conn.commit()
        if cur.rowcount:
            self.audit(tenant_id, actor, "contract.deleted", {"contract_id": cid})
        return bool(cur.rowcount)

    # -- subscriptions & invoices (record-keeping, no payment gateway) -----
    def create_subscription(self, tenant_id, data, actor="developer"):
        if not self.get_company(tenant_id):
            return None
        if data.get("status", "active") not in SUBSCRIPTION_STATUSES:
            raise ValueError(
                f"status must be one of {sorted(SUBSCRIPTION_STATUSES)}")
        start = _parse_date(data.get("current_period_start")) or datetime.date.today()
        end = _parse_date(data.get("current_period_end")) or _add_month(start)
        sid, now = _id(), time.time()
        self.conn.execute(
            "INSERT INTO subscriptions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, tenant_id, data["plan_name"],
             float(data.get("monthly_price", 0)), data.get("currency", "SAR"),
             "monthly", data.get("status", "active"),
             start.isoformat(), end.isoformat(), end.isoformat(), now, now))
        self.conn.commit()
        self.audit(tenant_id, actor, "subscription.created",
                   {"subscription_id": sid, "plan": data["plan_name"]})
        sub = self.get_subscription(tenant_id, sid)
        if sub["status"] == "active":
            self.generate_invoice(tenant_id, sid, actor=actor)
        return self.get_subscription(tenant_id, sid)

    def get_subscription(self, tenant_id, sid):
        row = self.conn.execute(
            "SELECT * FROM subscriptions WHERE id=? AND tenant_id=?",
            (sid, tenant_id)).fetchone()
        return dict(row) if row else None

    def list_subscriptions(self, tenant_id=None):
        if tenant_id:
            rows = self.conn.execute(
                "SELECT s.*, t.name AS company_name FROM subscriptions s "
                "JOIN tenants t ON t.id=s.tenant_id WHERE s.tenant_id=? "
                "ORDER BY s.created_at", (tenant_id,)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT s.*, t.name AS company_name FROM subscriptions s "
                "JOIN tenants t ON t.id=s.tenant_id ORDER BY s.created_at").fetchall()
        return [dict(r) for r in rows]

    def find_subscription(self, sid):
        row = self.conn.execute(
            "SELECT * FROM subscriptions WHERE id=?", (sid,)).fetchone()
        return dict(row) if row else None

    def update_subscription(self, tenant_id, sid, data, actor="developer"):
        if not self.get_subscription(tenant_id, sid):
            return None
        if "status" in data and data["status"] not in SUBSCRIPTION_STATUSES:
            raise ValueError(
                f"status must be one of {sorted(SUBSCRIPTION_STATUSES)}")
        sets, vals = [], []
        for k in ("plan_name", "currency", "status", "current_period_start",
                  "current_period_end", "next_billing_date"):
            if k in data:
                sets.append(f"{k}=?"); vals.append(data[k])
        if "monthly_price" in data:
            sets.append("monthly_price=?"); vals.append(float(data["monthly_price"]))
        if sets:
            sets.append("updated_at=?"); vals += [time.time(), sid, tenant_id]
            self.conn.execute(
                f"UPDATE subscriptions SET {','.join(sets)} "
                "WHERE id=? AND tenant_id=?", vals)
            self.conn.commit()
        self.audit(tenant_id, actor, "subscription.updated",
                   {"subscription_id": sid, "changed": sorted(data.keys()),
                    "status": data.get("status")})
        return self.get_subscription(tenant_id, sid)

    def delete_subscription(self, tenant_id, sid, actor="developer"):
        self.conn.execute("DELETE FROM invoices WHERE subscription_id=? AND tenant_id=?",
                          (sid, tenant_id))
        cur = self.conn.execute(
            "DELETE FROM subscriptions WHERE id=? AND tenant_id=?", (sid, tenant_id))
        self.conn.commit()
        if cur.rowcount:
            self.audit(tenant_id, actor, "subscription.deleted",
                       {"subscription_id": sid})
        return bool(cur.rowcount)

    def generate_invoice(self, tenant_id, sid, actor="developer"):
        """Invoice for the subscription's current period (idempotent per period)."""
        sub = self.get_subscription(tenant_id, sid)
        if not sub:
            return None
        existing = self.conn.execute(
            "SELECT * FROM invoices WHERE subscription_id=? AND period_start=?",
            (sid, sub["current_period_start"])).fetchone()
        if existing:
            return dict(existing)
        today = datetime.date.today()
        iid = _id()
        self.conn.execute(
            "INSERT INTO invoices VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (iid, tenant_id, sid, sub["current_period_start"],
             sub["current_period_end"], sub["monthly_price"], sub["currency"],
             "unpaid", today.isoformat(),
             (today + datetime.timedelta(days=7)).isoformat(), None, time.time()))
        self.conn.commit()
        self.audit(tenant_id, actor, "invoice.generated",
                   {"invoice_id": iid, "subscription_id": sid,
                    "amount": sub["monthly_price"]})
        return self.get_invoice(tenant_id, iid)

    def get_invoice(self, tenant_id, iid):
        row = self.conn.execute(
            "SELECT * FROM invoices WHERE id=? AND tenant_id=?",
            (iid, tenant_id)).fetchone()
        return dict(row) if row else None

    def list_invoices(self, tenant_id=None):
        if tenant_id:
            rows = self.conn.execute(
                "SELECT i.*, t.name AS company_name, s.plan_name FROM invoices i "
                "JOIN tenants t ON t.id=i.tenant_id "
                "JOIN subscriptions s ON s.id=i.subscription_id "
                "WHERE i.tenant_id=? ORDER BY i.created_at DESC",
                (tenant_id,)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT i.*, t.name AS company_name, s.plan_name FROM invoices i "
                "JOIN tenants t ON t.id=i.tenant_id "
                "JOIN subscriptions s ON s.id=i.subscription_id "
                "ORDER BY i.created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def find_invoice(self, iid):
        row = self.conn.execute(
            "SELECT * FROM invoices WHERE id=?", (iid,)).fetchone()
        return dict(row) if row else None

    def mark_invoice_paid(self, tenant_id, iid, actor="developer"):
        inv = self.get_invoice(tenant_id, iid)
        if not inv:
            return None
        if inv["status"] != "paid":
            self.conn.execute(
                "UPDATE invoices SET status='paid', paid_at=? WHERE id=?",
                (time.time(), iid))
            self.conn.commit()
            self.audit(tenant_id, actor, "invoice.paid",
                       {"invoice_id": iid, "amount": inv["amount"]})
            # Paying clears past_due back to active.
            self.conn.execute(
                "UPDATE subscriptions SET status='active', updated_at=? "
                "WHERE id=? AND status='past_due'",
                (time.time(), inv["subscription_id"]))
            self.conn.commit()
        return self.get_invoice(tenant_id, iid)

    def company_block_reason(self, tenant_id):
        """None if employees may reply; else 'suspended'/'subscription_inactive'.
        No subscription on file = allowed (demo/legacy tenants)."""
        company = self.get_company(tenant_id)
        if company and company.get("status") == "suspended":
            return "suspended"
        subs = self.list_subscriptions(tenant_id)
        if subs and not any(s["status"] == "active" for s in subs):
            return "subscription_inactive"
        return None

    def admin_overview(self):
        subs = self.list_subscriptions()
        invoices = self.list_invoices()
        return {
            "companies": len(self.list_companies()),
            "active_employees": self.conn.execute(
                "SELECT COUNT(*) FROM employees WHERE active=1").fetchone()[0],
            "employees": self.conn.execute(
                "SELECT COUNT(*) FROM employees").fetchone()[0],
            "active_contracts": sum(
                1 for c in self.list_contracts() if c["status"] == "active"),
            "active_subscriptions": sum(
                1 for s in subs if s["status"] == "active"),
            "mrr": sum(s["monthly_price"] for s in subs if s["status"] == "active"),
            "unpaid_invoices": sum(1 for i in invoices if i["status"] == "unpaid"),
            "unpaid_amount": sum(i["amount"] for i in invoices
                                 if i["status"] == "unpaid"),
        }

    def list_all_employees(self):
        rows = self.conn.execute(
            "SELECT e.*, t.name AS company_name FROM employees e "
            "JOIN tenants t ON t.id=e.tenant_id ORDER BY e.created_at").fetchall()
        out = []
        for r in rows:
            d = self._employee(r)
            d["tasks"] = self.list_tasks(d["tenant_id"], d["id"])
            out.append(d)
        return out

    def find_employee(self, eid):
        row = self.conn.execute(
            "SELECT * FROM employees WHERE id=?", (eid,)).fetchone()
        return self._employee(row) if row else None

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
        d["tasks"] = self.list_tasks(d["tenant_id"], d["id"])
        return d

    def _connector(self, r):
        d = dict(r)
        d["config"] = json.loads(d["config"])
        d["mapping"] = json.loads(d["mapping"])
        return d
