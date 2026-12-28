"""Platform store: tenants, employees, connectors, audit log, leads.

Employees and connectors are plain DB rows, editable at runtime. Every row is
scoped to a tenant; all lookups require tenant_id so cross-tenant access is
impossible through this layer.
"""
import calendar
import copy
import datetime
import hashlib
import json
import secrets
import threading
import time
import os
import uuid

from . import accounts
from .database import RoutedConnection, ShardRouter, connection_from_env
from .shared import InMemorySharedStore, get_shared_store

ROLES = {"customer_service", "marketing", "sales", "seo", "social"}
TOOLS = {"search_records", "create_lead", "rag", "voice"}
COMPANY_STATUSES = {"active", "suspended"}
CONTRACT_STATUSES = {"draft", "active", "paused", "ended"}
SUBSCRIPTION_STATUSES = {"active", "past_due", "cancelled"}
INVOICE_STATUSES = {"unpaid", "paid"}
CHANNELS = {"web", "whatsapp", "telegram", "messenger"}
CONNECTOR_TYPES = {"csv", "sql", "rest"}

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
CREATE TABLE IF NOT EXISTS web_links (
  employee_id TEXT PRIMARY KEY REFERENCES employees(id) ON DELETE CASCADE,
  tenant_id TEXT NOT NULL REFERENCES tenants(id), token TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS employee_knowledge (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
  employee_id TEXT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
  title TEXT NOT NULL, body TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_knowledge_employee
  ON employee_knowledge(tenant_id, employee_id, created_at);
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
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL DEFAULT '',
  conversation_id TEXT NOT NULL, direction TEXT NOT NULL,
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
CREATE INDEX IF NOT EXISTS idx_employees_tenant ON employees(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_connectors_tenant ON connectors(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_tenant ON audit_log(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_leads_tenant ON leads(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_tenant_emp ON messages(tenant_id, employee_id, created_at);
CREATE INDEX IF NOT EXISTS idx_channels_tenant ON channels(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_conversations_tenant ON conversations(tenant_id, last_message_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_tenant_emp ON employee_tasks(tenant_id, employee_id, created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_employee ON employee_tasks(employee_id, tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_contracts_tenant ON contracts(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_subscriptions_tenant ON subscriptions(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_invoices_tenant ON invoices(tenant_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_invoice_period ON invoices(subscription_id, period_start);
CREATE INDEX IF NOT EXISTS idx_tenants_api_key_hash ON tenants(api_key_hash);
CREATE INDEX IF NOT EXISTS idx_processed_tenant ON processed_messages(tenant_id, created_at);
""" + accounts.SCHEMA

# Columns added after first release; applied to existing DBs on open.
LEAD_COLUMNS = {"idempotency_key": "TEXT"}
CONVERSATION_MESSAGE_COLUMNS = {"tenant_id": "TEXT NOT NULL DEFAULT ''"}
TENANT_COLUMNS = {"sector": "TEXT NOT NULL DEFAULT ''",
                  "contact": "TEXT NOT NULL DEFAULT ''",
                  "status": "TEXT NOT NULL DEFAULT 'active'"}


def _id():
    return uuid.uuid4().hex[:16]


_SECRET_HINT = ("password", "secret", "token", "api_key", "dsn", "credential")


def _sanitize(value):
    """Strip secret-looking values before they reach the audit log."""
    if isinstance(value, dict):
        return {k: ("[redacted]" if any(h in str(k).lower()
                                        for h in _SECRET_HINT)
                    and not str(k).endswith("_env") else _sanitize(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize(v) for v in value]
    return value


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


def _page(limit, offset):
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 100
    try:
        offset = int(offset)
    except (TypeError, ValueError):
        offset = 0
    return max(1, min(limit, 500)), max(0, offset)


def _validate_employee_data(data):
    if "role" in data and data["role"] not in ROLES:
        raise ValueError(f"role must be one of {sorted(ROLES)}")
    for k, allowed in (("channels", CHANNELS), ("allowed_tools", TOOLS)):
        if k in data and data[k] is not None:
            if not isinstance(data[k], list) or len(data[k]) > 16:
                raise ValueError(f"{k} must be a list of at most 16 items")
            bad = [v for v in data[k] if v not in allowed]
            if bad:
                raise ValueError(f"{k} contains unsupported values: {bad}")


class Store:
    def __init__(self, path=None, connection=None, shared=None):
        """path: legacy SQLite file. connection: RoutedConnection (Postgres
        primary/replicas). With neither, env decides: DATABASE_URL /
        DATABASE_REPLICA_URLS, else PLATFORM_DB, else platform.db SQLite."""
        self._lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self._tx_local = threading.local()
        self._cache = {}
        self._cache_ttl = float(os.environ.get("CONFIG_CACHE_TTL", "5"))
        # Redis = fleet-wide; memory = per-store (never leak dedupe/cache
        # across independent databases in one process).
        self.shared = shared if shared is not None else (
            get_shared_store() if os.environ.get("REDIS_URL")
            else InMemorySharedStore())
        self.shards = ShardRouter.from_env()
        if connection is not None:
            self.conn = connection
        elif path is not None:
            self.conn = RoutedConnection(path)
        else:
            self.conn = connection_from_env()
        self.dialect = self.conn.dialect
        if self.dialect == "postgres" and os.getenv("DB_AUTO_MIGRATE") == "0":
            # Serving replicas use a separate DML role after a singleton schema job.
            self.conn.execute(
                "SELECT a.id, s.expires_at, p.topics, r.status, k.title, l.idempotency_key "
                "FROM login_accounts a, login_sessions s, web_policies p, customer_requests r, "
                "employee_knowledge k, leads l WHERE 1=0")
        else:
            self._initialize_schema()
        # Serialize whole public operations on the shared connection.
        # RLock: nested public calls (create -> audit) re-enter safely.
        import functools
        for _name in dir(type(self)):
            if _name.startswith("_") or self.dialect != "sqlite":
                continue
            _fn = getattr(self, _name)
            if callable(_fn):
                def _wrap(fn):
                    @functools.wraps(fn)
                    def _locked(*a, **kw):
                        with self._lock:
                            return fn(*a, **kw)
                    return _locked
                setattr(self, _name, _wrap(_fn))
        # Multi-write operations commit once or roll back together.
        for _name in ("create_tenant", "create_employee", "update_employee",
                      "create_subscription", "delete_subscription",
                      "generate_invoice", "mark_invoice_paid",
                      "create_channel", "update_company"):
            _fn = getattr(self, _name)
            def _tx_wrap(fn):
                @functools.wraps(fn)
                def _in_tx(*a, **kw):
                    with self.transaction():
                        return fn(*a, **kw)
                return _in_tx
            setattr(self, _name, _tx_wrap(_fn))

    def _initialize_schema(self):
        if self.dialect == "sqlite":
            self.conn.executescript(SCHEMA)
            self._migrate_sqlite_columns()
        else:
            from .database import postgres_schema
            self.conn.executescript(postgres_schema(SCHEMA))
            self._migrate_postgres_columns()
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_messages_tenant "
            "ON conversation_messages(tenant_id, conversation_id, created_at)")
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_leads_idempotency "
            "ON leads(tenant_id, idempotency_key) "
            "WHERE idempotency_key IS NOT NULL")
        self._commit()

    # -- schema migration helpers ----------------------------------------
    def _migrate_sqlite_columns(self):
        for table, columns in (("tenants", TENANT_COLUMNS),
                               ("leads", LEAD_COLUMNS),
                               ("conversation_messages",
                                CONVERSATION_MESSAGE_COLUMNS)):
            existing = {r[1] for r in
                        self.conn.execute(f"PRAGMA table_info({table})")}
            for col, decl in columns.items():
                if col not in existing:
                    self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    def _migrate_postgres_columns(self):
        for table, columns in (("tenants", TENANT_COLUMNS),
                               ("leads", LEAD_COLUMNS),
                               ("conversation_messages",
                                CONVERSATION_MESSAGE_COLUMNS)):
            for col, decl in columns.items():
                self.conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS "
                    f"{col} {decl}")

    def shard_for_tenant(self, tenant_id):
        """Shard index for a tenant (0 until SHARD_COUNT > 1; see SCALING)."""
        return self.shards.shard_for(tenant_id)

    def close(self):
        self.conn.close()

    # -- concurrency / transactions / cache -------------------------------
    @property
    def _tx_depth(self):
        return getattr(self._tx_local, "depth", 0)

    @_tx_depth.setter
    def _tx_depth(self, value):
        self._tx_local.depth = value

    def _commit(self):
        if self._tx_depth == 0:
            self.conn.commit()

    def transaction(self):
        """Context manager: multi-write operations commit once or roll back.
        SQLite serializes on the store lock; Postgres pins one pooled
        primary connection to this thread for the whole transaction."""
        store = self
        class _Tx:
            def __enter__(self):
                if store.dialect == "sqlite":
                    store._lock.acquire()
                if store._tx_depth == 0:
                    store.conn.execute("BEGIN IMMEDIATE")
                store._tx_depth += 1
                return store
            def __exit__(self, exc_type, exc, tb):
                store._tx_depth -= 1
                try:
                    if store._tx_depth == 0:
                        if exc_type:
                            store.conn.rollback()
                        else:
                            store.conn.commit()
                finally:
                    if store.dialect == "sqlite":
                        store._lock.release()
                return False
        return _Tx()

    # Config cache: shared (Redis) when configured so every replica sees
    # edits immediately; local dict otherwise. TTL bounds staleness anyway.
    def _cache_key(self, key):
        return "config:" + ":".join(str(part) for part in key)

    def _cache_get(self, key):
        try:
            hit = self.shared.get_json(self._cache_key(key))
            if hit is not None:
                return hit
        except Exception:
            pass  # shared store down: fall back to local + DB
        with self._cache_lock:
            hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < self._cache_ttl:
                return copy.deepcopy(hit[1])
        return None

    def _cache_put(self, key, value):
        if value is not None:
            with self._cache_lock:
                self._cache[key] = (time.monotonic(), copy.deepcopy(value))
            try:
                self.shared.set_json(self._cache_key(key), value,
                                     ttl=self._cache_ttl)
            except Exception:
                pass
        return value

    def _cache_drop(self, *prefixes):
        with self._cache_lock:
            for key in list(self._cache):
                if any(key[:len(p)] == p for p in prefixes):
                    del self._cache[key]
        for prefix in prefixes:
            try:
                self.shared.delete_prefix(self._cache_key(prefix))
            except Exception:
                pass

    def ping(self):
        return self.conn.ping()

    # -- tenants / companies / auth --------------------------------------
    def create_tenant(self, name, sector="", contact="", status="active"):
        if status not in COMPANY_STATUSES:
            raise ValueError(f"status must be one of {sorted(COMPANY_STATUSES)}")
        tid, key = _id(), "ak_" + secrets.token_urlsafe(24)
        self.conn.execute(
            "INSERT INTO tenants (id,name,api_key_hash,created_at,sector,contact,status)"
            " VALUES (?,?,?,?,?,?,?)",
            (tid, name, hash_key(key), time.time(), sector, contact, status))
        self._commit()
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

    def list_companies(self, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        rows = self.conn.execute(
            "SELECT * FROM tenants ORDER BY created_at LIMIT ? OFFSET ?",
            (limit, offset)).fetchall()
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
            self._commit()
        self.audit(tenant_id, actor, "company.updated",
                   {"changed": sorted(data.keys()),
                    "status": data.get("status")})
        return self.get_company(tenant_id)

    def tenant_for_key(self, key):
        if not key:
            return None
        digest = hash_key(key)
        row = self.conn.execute(
            "SELECT * FROM tenants WHERE api_key_hash=?", (digest,)).fetchone()
        if not row:
            return None
        import hmac as _hmac
        if not _hmac.compare_digest(row["api_key_hash"], digest):
            return None
        return dict(row)

    # -- audit ----------------------------------------------------------
    def audit(self, tenant_id, actor, action, detail=None):
        self.conn.execute(
            "INSERT INTO audit_log VALUES (?,?,?,?,?,?)",
            (_id(), tenant_id, actor, action,
             json.dumps(_sanitize(detail or {})), time.time()))
        self._commit()

    def list_audit(self, tenant_id, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        rows = self.conn.execute(
            "SELECT * FROM audit_log WHERE tenant_id=? ORDER BY created_at DESC "
            "LIMIT ? OFFSET ?", (tenant_id, limit, offset)).fetchall()
        return [self._row(r) for r in rows]

    # -- employees ------------------------------------------------------
    def create_employee(self, tenant_id, data):
        _validate_employee_data({"role": data.get("role", "customer_service"),
                                 **data})
        if data.get("connector_id") and not self.get_connector(tenant_id, data["connector_id"]):
            raise ValueError("connector_id must belong to this company")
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
        self.audit(tenant_id, "admin", "employee.created", {"employee_id": eid})
        for task in data.get("tasks") or []:
            if task.get("title"):
                self.create_task(tenant_id, eid, task)
        self._commit()
        return self.get_employee(tenant_id, eid)

    def get_employee(self, tenant_id, eid):
        if not eid:
            return None
        cached = self._cache_get(("employee", tenant_id, eid))
        if cached is not None:
            return cached
        row = self.conn.execute(
            "SELECT * FROM employees WHERE id=? AND tenant_id=?", (eid, tenant_id)).fetchone()
        emp = self._employee(row) if row else None
        return self._cache_put(("employee", tenant_id, eid), emp)

    _employee_page = """
        SELECT e.*, c.name AS source_name, c.type AS source_type,
               c.config AS source_config,
               (SELECT COUNT(*) FROM employee_knowledge k
                WHERE k.tenant_id=e.tenant_id AND k.employee_id=e.id) AS knowledge_count,
               t.name AS company_name
        FROM employees e JOIN tenants t ON t.id=e.tenant_id
        LEFT JOIN connectors c ON c.tenant_id=e.tenant_id AND c.id=e.connector_id
    """

    def list_employees(self, tenant_id, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        rows = self.conn.execute(
            self._employee_page + " WHERE e.tenant_id=? ORDER BY e.created_at, e.id "
            "LIMIT ? OFFSET ?", (tenant_id, limit, offset)).fetchall()
        return self._employees_with_tasks(rows)

    def update_employee(self, tenant_id, eid, data):
        emp = self.get_employee(tenant_id, eid)
        if not emp:
            return None
        if data.get("connector_id") and not self.get_connector(tenant_id, data["connector_id"]):
            raise ValueError("connector_id must belong to this company")
        _validate_employee_data(data)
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
            self._commit()
        if "tasks" in data and data["tasks"] is not None:
            # Replace-all semantics for the dashboard task editor.
            self.conn.execute(
                "DELETE FROM employee_tasks WHERE tenant_id=? AND employee_id=?",
                (tenant_id, eid))
            self._commit()
            for task in data["tasks"]:
                if task.get("title"):
                    self.create_task(tenant_id, eid, task)
        self.audit(tenant_id, "admin", "employee.updated",
                   {"employee_id": eid, "changed": sorted(data.keys())})
        self._cache_drop(("employee", tenant_id, eid))
        return self.get_employee(tenant_id, eid)

    def delete_employee(self, tenant_id, eid):
        with self.transaction():
            for table in ("channels", "contracts"):
                if self.conn.execute(
                        f"SELECT 1 FROM {table} WHERE tenant_id=? AND employee_id=? LIMIT 1",
                        (tenant_id, eid)).fetchone():
                    raise ValueError("Employee has channels or contracts. Deactivate instead.")
            self.conn.execute("DELETE FROM employee_tasks WHERE tenant_id=? AND employee_id=?",
                              (tenant_id, eid))
            cur = self.conn.execute(
                "DELETE FROM employees WHERE id=? AND tenant_id=?", (eid, tenant_id))
        if cur.rowcount:
            self.audit(tenant_id, "admin", "employee.deleted", {"employee_id": eid})
            self._cache_drop(("employee", tenant_id, eid))
        return bool(cur.rowcount)

    def web_policy(self, tenant_id, eid, data=None):
        with self.transaction():
            if not self.conn.execute("SELECT id FROM employees WHERE id=? AND tenant_id=?",
                                     (eid, tenant_id)).fetchone():
                return None
            if data is not None:
                self.conn.execute(
                    "INSERT INTO web_policies VALUES (?,?,?,?) ON CONFLICT(employee_id) "
                    "DO UPDATE SET login_required=excluded.login_required, topics=excluded.topics "
                    "WHERE web_policies.tenant_id=excluded.tenant_id",
                    (eid, tenant_id, int(data["login_required"]), data["topics"]))
                self.audit(tenant_id, "operator", "web.policy", {"employee_id": eid})
            row = self.conn.execute(
                "SELECT login_required,topics FROM web_policies WHERE employee_id=? AND tenant_id=?",
                (eid, tenant_id)).fetchone()
            return {"login_required": bool(row["login_required"]) if row else False,
                    "topics": row["topics"] if row else ""}

    def submit_request(self, emp, customer, text, nonce):
        tid = emp["tenant_id"]
        with self.transaction():
            lead = self.create_lead(tid, emp["id"], None, customer["email"], text,
                                    "request:" + customer["id"] + ":" + emp["id"] + ":" + nonce)
            self.conn.execute(
                "INSERT INTO customer_requests VALUES (?,?,?,?) ON CONFLICT(lead_id) DO NOTHING",
                (lead["id"], tid, customer["id"], "received"))
            if not lead.get("duplicate"):
                self.audit(tid, "customer", "request.created", {"lead_id": lead["id"]})
            return lead["id"]

    def my_requests(self, emp, customer):
        with self.transaction():
            rows = self.conn.execute(
                "SELECT l.id,l.note,l.created_at,r.status FROM leads l JOIN customer_requests r "
                "ON r.lead_id=l.id AND r.tenant_id=l.tenant_id "
                "WHERE l.tenant_id=? AND l.employee_id=? AND r.account_id=? "
                "ORDER BY l.created_at DESC LIMIT 50",
                (emp["tenant_id"], emp["id"], customer["id"])).fetchall()
            return [dict(r) for r in rows]

    def set_request_status(self, tenant_id, lead_id, status):
        with self.transaction():
            cur = self.conn.execute(
                "UPDATE customer_requests SET status=? WHERE tenant_id=? AND lead_id=?",
                (status, tenant_id, lead_id))
            if cur.rowcount:
                self.audit(tenant_id, "operator", "request.updated",
                           {"lead_id": lead_id, "status": status})
            return bool(cur.rowcount)

    def web_link(self, tenant_id, eid, action="read"):
        with self.transaction():
            row = self.conn.execute(
                "SELECT channels, active FROM employees WHERE tenant_id=? AND id=?",
                (tenant_id, eid)).fetchone()
            if not row:
                return None
            if action == "enable":
                if not row["active"] or "web" not in json.loads(row["channels"]):
                    raise ValueError("Enable web channel and employee first")
                self.conn.execute(
                    "INSERT INTO web_links (employee_id, tenant_id, token) VALUES (?,?,?) "
                    "ON CONFLICT(employee_id) DO UPDATE SET token=excluded.token "
                    "WHERE web_links.tenant_id=excluded.tenant_id",
                    (eid, tenant_id, secrets.token_urlsafe(32)))
            elif action == "disable":
                self.conn.execute("DELETE FROM web_links WHERE tenant_id=? AND employee_id=?",
                                  (tenant_id, eid))
            if action != "read":
                self.audit(tenant_id, "admin", "web_link." + action, {"employee_id": eid})
            link = self.conn.execute(
                "SELECT token FROM web_links WHERE tenant_id=? AND employee_id=?",
                (tenant_id, eid)).fetchone()
            return {"token": link["token"] if link else None}

    def guest_employee(self, token):
        # Resolve on the primary so revocation takes effect across replicas.
        with self.transaction():
            row = self.conn.execute(
                "SELECT e.*, t.name AS company_name FROM web_links w JOIN employees e "
                "ON w.employee_id=e.id AND w.tenant_id=e.tenant_id "
                "JOIN tenants t ON t.id=e.tenant_id "
                "WHERE w.token=? AND e.active=1 AND t.status='active'", (token,)).fetchone()
            if not row or "web" not in json.loads(row["channels"]):
                return None
            if self.company_block_reason(row["tenant_id"]):
                return None
            return self._employee(row)

    def recent_messages(self, tenant_id, cid):
        rows = self.conn.execute(
            "SELECT direction, body, created_at FROM conversation_messages "
            "WHERE tenant_id=? AND conversation_id=? ORDER BY created_at DESC LIMIT 100",
            (tenant_id, cid)).fetchall()
        return [dict(row) for row in reversed(rows)]

    def knowledge_documents(self, tenant_id, eid):
        rows = self.conn.execute(
            "SELECT id, title, body FROM employee_knowledge "
            "WHERE tenant_id=? AND employee_id=? ORDER BY created_at DESC LIMIT 20",
            (tenant_id, eid)).fetchall()
        return [dict(row) for row in rows]

    def add_knowledge(self, tenant_id, eid, title, body):
        with self.transaction():
            lock = " FOR UPDATE" if self.dialect == "postgres" else ""
            employee = self.conn.execute(
                "SELECT id FROM employees WHERE tenant_id=? AND id=?" + lock,
                (tenant_id, eid)).fetchone()
            if not employee:
                return None
            if len(self.knowledge_documents(tenant_id, eid)) >= 20:
                raise ValueError("Document limit reached")
            doc_id = _id()
            self.conn.execute(
                "INSERT INTO employee_knowledge VALUES (?,?,?,?,?,?)",
                (doc_id, tenant_id, eid, title, body, time.time()))
            self.audit(tenant_id, "admin", "knowledge.added",
                       {"employee_id": eid, "document_id": doc_id})
            return {"id": doc_id, "title": title, "body": body}

    def delete_knowledge(self, tenant_id, eid, doc_id):
        with self.transaction():
            cur = self.conn.execute(
                "DELETE FROM employee_knowledge WHERE tenant_id=? AND employee_id=? AND id=?",
                (tenant_id, eid, doc_id))
            if cur.rowcount:
                self.audit(tenant_id, "admin", "knowledge.deleted",
                           {"employee_id": eid, "document_id": doc_id})
            return bool(cur.rowcount)

    # -- connectors -----------------------------------------------------
    def create_connector(self, tenant_id, data):
        from .connectors import validate_connector_config
        validate_connector_config(data.get("type"), data.get("config", {}),
                                  data.get("mapping", {}))
        cid, now = _id(), time.time()
        self.conn.execute(
            "INSERT INTO connectors VALUES (?,?,?,?,?,?,?,?)",
            (cid, tenant_id, data["name"], data["type"],
             json.dumps(data.get("config", {})), json.dumps(data.get("mapping", {})),
             now, now))
        self._commit()
        self.audit(tenant_id, "admin", "connector.created", {"connector_id": cid})
        return self.get_connector(tenant_id, cid)

    def get_connector(self, tenant_id, cid):
        if not cid:
            return None
        cached = self._cache_get(("connector", tenant_id, cid))
        if cached is not None:
            return cached
        row = self.conn.execute(
            "SELECT * FROM connectors WHERE id=? AND tenant_id=?", (cid, tenant_id)).fetchone()
        conn = self._connector(row) if row else None
        return self._cache_put(("connector", tenant_id, cid), conn)

    def list_connectors(self, tenant_id, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        rows = self.conn.execute(
            "SELECT * FROM connectors WHERE tenant_id=? ORDER BY created_at "
            "LIMIT ? OFFSET ?", (tenant_id, limit, offset)).fetchall()
        return [self._connector(r) for r in rows]

    def update_connector(self, tenant_id, cid, data):
        existing = self.get_connector(tenant_id, cid)
        if not existing:
            return None
        from .connectors import clear_connector_cache, validate_connector_config
        validate_connector_config(
            existing["type"], data.get("config", existing["config"]),
            data.get("mapping", existing["mapping"]))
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
            self._commit()
        self.audit(tenant_id, "admin", "connector.updated",
                   {"connector_id": cid, "changed": sorted(data.keys())})
        self._cache_drop(("connector", tenant_id, cid))
        from .connectors import clear_connector_cache
        clear_connector_cache()  # mapping/config change = new data path now
        return self.get_connector(tenant_id, cid)

    def delete_connector(self, tenant_id, cid):
        cur = self.conn.execute(
            "DELETE FROM connectors WHERE id=? AND tenant_id=?", (cid, tenant_id))
        self._commit()
        if cur.rowcount:
            self.audit(tenant_id, "admin", "connector.deleted", {"connector_id": cid})
            self._cache_drop(("connector", tenant_id, cid))
            from .connectors import clear_connector_cache
            clear_connector_cache()
        return bool(cur.rowcount)

    # -- leads / messages ----------------------------------------------
    def create_lead(self, tenant_id, employee_id, record_id, contact, note,
                    idempotency_key=None):
        lid = _id()
        cur = self.conn.execute(
            "INSERT INTO leads (id,tenant_id,employee_id,record_id,contact,"
            "note,created_at,idempotency_key) VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL "
            "DO NOTHING",
            (lid, tenant_id, employee_id, record_id, contact, note,
             time.time(), idempotency_key or None))
        self._commit()
        if not cur.rowcount:
            row = self.conn.execute(
                "SELECT id, record_id, contact, note FROM leads "
                "WHERE tenant_id=? AND idempotency_key=?",
                (tenant_id, idempotency_key)).fetchone()
            return {**dict(row), "duplicate": True}
        return {"id": lid, "record_id": record_id, "contact": contact, "note": note}

    def list_leads(self, tenant_id, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        rows = self.conn.execute(
            "SELECT l.*,r.status AS request_status,e.name AS employee_name FROM leads l "
            "LEFT JOIN customer_requests r ON r.lead_id=l.id AND r.tenant_id=l.tenant_id "
            "LEFT JOIN employees e ON e.id=l.employee_id AND e.tenant_id=l.tenant_id "
            "WHERE l.tenant_id=? ORDER BY l.created_at DESC "
            "LIMIT ? OFFSET ?", (tenant_id, limit, offset)).fetchall()
        return [self._row(r) for r in rows]

    def log_message(self, tenant_id, employee_id, question, answer, citations):
        self.conn.execute(
            "INSERT INTO messages VALUES (?,?,?,?,?,?,?)",
            (_id(), tenant_id, employee_id, question, answer,
             json.dumps(citations), time.time()))
        self._commit()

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
        self._commit()
        self.audit(tenant_id, "admin", "channel.created",
                   {"channel_id": cid, "type": "whatsapp",
                    "phone_number_id": data["phone_number_id"]})
        return self.get_channel(tenant_id, cid)

    def get_channel(self, tenant_id, cid):
        row = self.conn.execute(
            "SELECT * FROM channels WHERE id=? AND tenant_id=?",
            (cid, tenant_id)).fetchone()
        return self._channel(row) if row else None

    def list_channels(self, tenant_id, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        rows = self.conn.execute(
            "SELECT * FROM channels WHERE tenant_id=? ORDER BY created_at "
            "LIMIT ? OFFSET ?", (tenant_id, limit, offset)).fetchall()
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
            self._commit()
        self.audit(tenant_id, "admin", "channel.updated",
                   {"channel_id": cid, "changed": sorted(data.keys())})
        return self.get_channel(tenant_id, cid)

    def delete_channel(self, tenant_id, cid):
        cur = self.conn.execute(
            "DELETE FROM channels WHERE id=? AND tenant_id=?", (cid, tenant_id))
        self._commit()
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
        if d.get("verify_token"):
            d["verify_token"] = "********"  # never echo secrets via API
        return d

    # -- conversations / dedupe ------------------------------------------
    def claim_message(self, external_id, tenant_id=None, channel_id=None):
        """True first time a webhook message id is seen, False on redelivery.
        Shared-store claim first (fleet-wide under load balancing); the DB
        row remains the durable record and the fallback if Redis is down."""
        try:
            if not self.shared.claim(f"dedupe:{external_id}"):
                return False
        except Exception:
            pass
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO processed_messages VALUES (?,?,?,?)",
            (external_id, tenant_id, channel_id, time.time()))
        self._commit()
        return bool(cur.rowcount)

    def get_or_create_conversation(self, tenant_id, employee_id, channel_id,
                                   customer_id, channel_type="whatsapp"):
        now = time.time()
        row = self.conn.execute(
            "INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(channel_id, customer_id) DO UPDATE "
            "SET last_message_at=excluded.last_message_at "
            "WHERE conversations.tenant_id=excluded.tenant_id RETURNING *",
            (_id(), tenant_id, employee_id, channel_id, channel_type,
             customer_id, 0, now, now)).fetchone()
        self._commit()
        if not row:
            raise ValueError("channel does not belong to company")
        return self._conversation(row)

    def get_conversation(self, tenant_id, cid):
        row = self.conn.execute(
            "SELECT * FROM conversations WHERE id=? AND tenant_id=?",
            (cid, tenant_id)).fetchone()
        return self._conversation(row) if row else None

    def list_conversations(self, tenant_id, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        rows = self.conn.execute(
            "SELECT * FROM conversations WHERE tenant_id=? "
            "ORDER BY last_message_at DESC LIMIT ? OFFSET ?",
            (tenant_id, limit, offset)).fetchall()
        return [self._conversation(r) for r in rows]

    def set_conversation_needs_human(self, conversation_id, flag):
        self.conn.execute(
            "UPDATE conversations SET needs_human=? WHERE id=?",
            (1 if flag else 0, conversation_id))
        self._commit()

    def resume_conversation(self, tenant_id, cid):
        conv = self.get_conversation(tenant_id, cid)
        if not conv:
            return None
        self.set_conversation_needs_human(cid, False)
        self.audit(tenant_id, "admin", "conversation.resumed",
                   {"conversation_id": cid, "customer_id": conv["customer_id"]})
        return self.get_conversation(tenant_id, cid)

    def log_conversation_message(self, conversation_id, direction, body,
                                 external_id=None, tenant_id=""):
        self.conn.execute(
            "INSERT INTO conversation_messages (id,tenant_id,conversation_id,"
            "direction,body,external_id,created_at) VALUES (?,?,?,?,?,?,?)",
            (_id(), tenant_id, conversation_id, direction, body,
             external_id, time.time()))
        self._commit()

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
        self._commit()
        self.audit(tenant_id, actor, "task.created",
                   {"employee_id": employee_id, "task_id": tid})
        self._cache_drop(("employee", tenant_id, employee_id))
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
            self._commit()
        self.audit(tenant_id, actor, "task.updated",
                   {"employee_id": employee_id, "task_id": task_id,
                    "changed": sorted(data.keys())})
        self._cache_drop(("employee", tenant_id, employee_id))
        return self.get_task(tenant_id, employee_id, task_id)

    def delete_task(self, tenant_id, employee_id, task_id, actor="admin"):
        cur = self.conn.execute(
            "DELETE FROM employee_tasks WHERE id=? AND tenant_id=? AND employee_id=?",
            (task_id, tenant_id, employee_id))
        self._commit()
        if cur.rowcount:
            self.audit(tenant_id, actor, "task.deleted",
                       {"employee_id": employee_id, "task_id": task_id})
            self._cache_drop(("employee", tenant_id, employee_id))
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
        self._commit()
        self.audit(tenant_id, actor, "contract.created", {"contract_id": cid})
        return self.get_contract(tenant_id, cid)

    def get_contract(self, tenant_id, cid):
        row = self.conn.execute(
            "SELECT * FROM contracts WHERE id=? AND tenant_id=?",
            (cid, tenant_id)).fetchone()
        return dict(row) if row else None

    def list_contracts(self, tenant_id=None, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        if tenant_id:
            rows = self.conn.execute(
                "SELECT c.*, t.name AS company_name, e.name AS employee_name "
                "FROM contracts c JOIN tenants t ON t.id=c.tenant_id "
                "LEFT JOIN employees e ON e.id=c.employee_id AND e.tenant_id=c.tenant_id "
                "WHERE c.tenant_id=? ORDER BY c.created_at LIMIT ? OFFSET ?", (tenant_id, limit, offset)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT c.*, t.name AS company_name, e.name AS employee_name "
                "FROM contracts c JOIN tenants t ON t.id=c.tenant_id "
                "LEFT JOIN employees e ON e.id=c.employee_id AND e.tenant_id=c.tenant_id "
                "ORDER BY c.created_at LIMIT ? OFFSET ?", (limit, offset)).fetchall()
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
            self._commit()
        self.audit(tenant_id, actor, "contract.updated",
                   {"contract_id": cid, "changed": sorted(data.keys()),
                    "status": data.get("status")})
        return self.get_contract(tenant_id, cid)

    def delete_contract(self, tenant_id, cid, actor="developer"):
        cur = self.conn.execute(
            "DELETE FROM contracts WHERE id=? AND tenant_id=?", (cid, tenant_id))
        self._commit()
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
        self._commit()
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

    def list_subscriptions(self, tenant_id=None, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        if tenant_id:
            rows = self.conn.execute(
                "SELECT s.*, t.name AS company_name FROM subscriptions s "
                "JOIN tenants t ON t.id=s.tenant_id WHERE s.tenant_id=? "
                "ORDER BY s.created_at LIMIT ? OFFSET ?", (tenant_id, limit, offset)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT s.*, t.name AS company_name FROM subscriptions s "
                "JOIN tenants t ON t.id=s.tenant_id ORDER BY s.created_at LIMIT ? OFFSET ?", (limit, offset)).fetchall()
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
            self._commit()
        self.audit(tenant_id, actor, "subscription.updated",
                   {"subscription_id": sid, "changed": sorted(data.keys()),
                    "status": data.get("status")})
        return self.get_subscription(tenant_id, sid)

    def delete_subscription(self, tenant_id, sid, actor="developer"):
        self.conn.execute("DELETE FROM invoices WHERE subscription_id=? AND tenant_id=?",
                          (sid, tenant_id))
        cur = self.conn.execute(
            "DELETE FROM subscriptions WHERE id=? AND tenant_id=?", (sid, tenant_id))
        self._commit()
        if cur.rowcount:
            self.audit(tenant_id, actor, "subscription.deleted",
                       {"subscription_id": sid})
        return bool(cur.rowcount)

    def generate_invoice(self, tenant_id, sid, actor="developer"):
        """Invoice for the subscription's current period (idempotent per period)."""
        sub = self.get_subscription(tenant_id, sid)
        if not sub:
            return None
        today = datetime.date.today()
        iid = _id()
        cur = self.conn.execute(
            "INSERT INTO invoices VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(subscription_id, period_start) DO NOTHING",
            (iid, tenant_id, sid, sub["current_period_start"],
             sub["current_period_end"], sub["monthly_price"], sub["currency"],
             "unpaid", today.isoformat(),
             (today + datetime.timedelta(days=7)).isoformat(), None, time.time()))
        self._commit()
        if not cur.rowcount:
            row = self.conn.execute(
                "SELECT * FROM invoices WHERE tenant_id=? AND subscription_id=? AND period_start=?",
                (tenant_id, sid, sub["current_period_start"])).fetchone()
            return dict(row) if row else None
        self.audit(tenant_id, actor, "invoice.generated",
                   {"invoice_id": iid, "subscription_id": sid,
                    "amount": sub["monthly_price"]})
        return self.get_invoice(tenant_id, iid)

    def get_invoice(self, tenant_id, iid):
        row = self.conn.execute(
            "SELECT * FROM invoices WHERE id=? AND tenant_id=?",
            (iid, tenant_id)).fetchone()
        return dict(row) if row else None

    def list_invoices(self, tenant_id=None, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        if tenant_id:
            rows = self.conn.execute(
                "SELECT i.*, t.name AS company_name, s.plan_name FROM invoices i "
                "JOIN tenants t ON t.id=i.tenant_id "
                "JOIN subscriptions s ON s.id=i.subscription_id AND s.tenant_id=i.tenant_id "
                "WHERE i.tenant_id=? ORDER BY i.created_at DESC LIMIT ? OFFSET ?",
                (tenant_id, limit, offset)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT i.*, t.name AS company_name, s.plan_name FROM invoices i "
                "JOIN tenants t ON t.id=i.tenant_id "
                "JOIN subscriptions s ON s.id=i.subscription_id AND s.tenant_id=i.tenant_id "
                "ORDER BY i.created_at DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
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
            self._commit()
            self.audit(tenant_id, actor, "invoice.paid",
                       {"invoice_id": iid, "amount": inv["amount"]})
            # Paying clears past_due back to active.
            self.conn.execute(
                "UPDATE subscriptions SET status='active', updated_at=? "
                "WHERE id=? AND status='past_due'",
                (time.time(), inv["subscription_id"]))
            self._commit()
        return self.get_invoice(tenant_id, iid)

    def company_block_reason(self, tenant_id):
        """None if employees may reply; else 'suspended'/'subscription_inactive'.
        No subscription on file = allowed (demo/legacy tenants)."""
        company = self.get_company(tenant_id)
        if company and company.get("status") == "suspended":
            return "suspended"
        if not company:
            return "suspended"
        counts = self.conn.execute(
            "SELECT COUNT(*) AS total, COUNT(CASE WHEN status='active' THEN 1 END) AS active "
            "FROM subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()
        if counts["total"] and not counts["active"]:
            return "subscription_inactive"
        return None

    def company_overview(self, tenant_id):
        return dict(self.conn.execute(
            "SELECT (SELECT COUNT(*) FROM employees WHERE tenant_id=?) AS employees, "
            "(SELECT COUNT(*) FROM employees WHERE tenant_id=? AND active=1) AS active_employees, "
            "(SELECT COUNT(*) FROM employee_tasks WHERE tenant_id=? AND enabled=1) AS enabled_tasks, "
            "(SELECT COUNT(*) FROM conversations WHERE tenant_id=? AND needs_human=1) AS escalations",
            (tenant_id,) * 4).fetchone())

    def admin_overview(self):
        def q(sql):
            row = self.conn.execute(sql.replace("COUNT(*)", "COUNT(*) AS n")
                                    .replace("COALESCE(SUM(monthly_price),0)",
                                             "COALESCE(SUM(monthly_price),0) AS n")
                                    .replace("COALESCE(SUM(amount),0)",
                                             "COALESCE(SUM(amount),0) AS n")
                                    ).fetchone()
            return row["n"] if isinstance(row, dict) else row[0]
        return {
            "billing": [dict(r) for r in self.conn.execute(
                "SELECT currency, SUM(mrr) AS mrr, SUM(unpaid) AS unpaid FROM ("
                "SELECT currency, monthly_price AS mrr, 0 AS unpaid FROM subscriptions WHERE status='active' "
                "UNION ALL SELECT currency, 0, amount FROM invoices WHERE status='unpaid'"
                ") totals GROUP BY currency ORDER BY currency").fetchall()],
            "companies": q("SELECT COUNT(*) FROM tenants"),
            "active_employees": q(
                "SELECT COUNT(*) FROM employees WHERE active=1"),
            "employees": q("SELECT COUNT(*) FROM employees"),
            "active_contracts": q(
                "SELECT COUNT(*) FROM contracts WHERE status='active'"),
            "active_subscriptions": q(
                "SELECT COUNT(*) FROM subscriptions WHERE status='active'"),
            "mrr": q("SELECT COALESCE(SUM(monthly_price),0) FROM subscriptions "
                     "WHERE status='active'"),
            "unpaid_invoices": q(
                "SELECT COUNT(*) FROM invoices WHERE status='unpaid'"),
            "unpaid_amount": q(
                "SELECT COALESCE(SUM(amount),0) FROM invoices "
                "WHERE status='unpaid'"),
        }

    def list_all_employees(self, limit=100, offset=0):
        limit, offset = _page(limit, offset)
        rows = self.conn.execute(
            self._employee_page + " ORDER BY e.created_at, e.id "
            "LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        return self._employees_with_tasks(rows)

    def _employees_with_tasks(self, rows):
        """Batch-load tasks for a page of employees (no N+1)."""
        employees = []
        ids = []
        for r in rows:
            d = dict(r)
            d["channels"] = json.loads(d["channels"])
            d["allowed_tools"] = json.loads(d["allowed_tools"])
            d["allow_writes"] = bool(d["allow_writes"])
            d["active"] = bool(d["active"])
            config = json.loads(d.pop("source_config") or "{}")
            if d["source_type"] == "sql":
                d["source_type"] = "postgres" if config.get("dsn_env") else "sqlite"
            d["tasks"] = []
            employees.append(d)
            ids.append(d["id"])
        if ids:
            marks = ",".join("?" * len(ids))
            task_rows = self.conn.execute(
                f"SELECT * FROM employee_tasks WHERE employee_id IN ({marks}) "
                "ORDER BY created_at", ids).fetchall()
            by_emp = {e["id"]: e for e in employees}
            for tr in task_rows:
                task = self._task(tr)
                if (task["employee_id"] in by_emp and
                        task["tenant_id"] == by_emp[task["employee_id"]]["tenant_id"]):
                    by_emp[task["employee_id"]]["tasks"].append(task)
        return employees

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
