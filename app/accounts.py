"""Company-scoped sign-in and short-lived opaque sessions."""
import hashlib
import hmac
import secrets
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS login_accounts (
  id TEXT PRIMARY KEY, realm TEXT NOT NULL, tenant_id TEXT REFERENCES tenants(id),
  email TEXT NOT NULL, salt TEXT NOT NULL, digest TEXT NOT NULL,
  UNIQUE(realm, email));
CREATE INDEX IF NOT EXISTS idx_login_company ON login_accounts(tenant_id, realm);
CREATE TABLE IF NOT EXISTS login_sessions (
  token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES login_accounts(id)
  ON DELETE CASCADE, link_hash TEXT NOT NULL, expires_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_session_expiry ON login_sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_session_account ON login_sessions(account_id);
CREATE TABLE IF NOT EXISTS web_policies (
  employee_id TEXT PRIMARY KEY REFERENCES employees(id) ON DELETE CASCADE,
  tenant_id TEXT NOT NULL REFERENCES tenants(id), login_required INTEGER NOT NULL,
  topics TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS customer_requests (
  lead_id TEXT PRIMARY KEY REFERENCES leads(id) ON DELETE CASCADE,
  tenant_id TEXT NOT NULL REFERENCES tenants(id), account_id TEXT NOT NULL,
  status TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_customer_requests ON customer_requests(tenant_id,account_id);
"""
_slots = threading.BoundedSemaphore(3)


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def derive(password, salt):
    with _slots:
        return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=32768,
                              r=8, p=3, maxmem=64 * 1024 * 1024).hex()


def enroll(store, realm, tenant_id, email, password):
    salt = secrets.token_hex(16)
    digest = derive(password, salt)
    with store.transaction():
        cur = store.conn.execute(
            "INSERT INTO login_accounts VALUES (?,?,?,?,?,?) ON CONFLICT(realm,email) DO NOTHING",
            (secrets.token_hex(16), realm, tenant_id, email, salt, digest))
        if cur.rowcount and tenant_id:
            store.audit(tenant_id, "operator", "account.created", {"realm": realm})
        return bool(cur.rowcount)


def login(store, realm, email, password, link=""):
    with store.transaction():
        row = store.conn.execute(
            "SELECT * FROM login_accounts WHERE realm=? AND email=?", (realm, email)).fetchone()
    supplied = derive(password, row["salt"] if row else "00"*16)
    if not row or not hmac.compare_digest(supplied, row["digest"]):
        return None
    token = "ss_" + secrets.token_urlsafe(32)
    now = time.time()
    with store.transaction():
        store.conn.execute("DELETE FROM login_sessions WHERE expires_at<=?", (now,))
        inserted = store.conn.execute(
            "INSERT INTO login_sessions SELECT ?,id,?,? FROM login_accounts WHERE id=? AND digest=?",
            (fingerprint(token), fingerprint(link), now + 3600, row["id"], row["digest"]))
        return token if inserted.rowcount else None


def resolve(store, token, realm, link=""):
    if not token.startswith("ss_"):
        return None
    with store.transaction():
        row = store.conn.execute(
            "SELECT a.id,a.email,a.tenant_id FROM login_accounts a "
            "JOIN login_sessions s ON a.id=s.account_id "
            "WHERE s.token_hash=? AND a.realm=? AND s.link_hash=? AND s.expires_at>?",
            (fingerprint(token), realm, fingerprint(link), time.time())).fetchone()
        return dict(row) if row else None


def logout(store, token):
    with store.transaction():
        store.conn.execute("DELETE FROM login_sessions WHERE token_hash=?", (fingerprint(token),))


def list_accounts(store, realm, tenant_id):
    with store.transaction():
        rows = store.conn.execute(
            "SELECT id,email FROM login_accounts WHERE realm=? AND COALESCE(tenant_id,'')=? "
            "ORDER BY email", (realm, tenant_id or "")).fetchall()
        return [dict(row) for row in rows]


def revoke(store, realm, tenant_id, account_id):
    with store.transaction():
        cur = store.conn.execute(
            "DELETE FROM login_accounts WHERE id=? AND realm=? AND COALESCE(tenant_id,'')=?",
            (account_id, realm, tenant_id or ""))
        if cur.rowcount and tenant_id:
            store.audit(tenant_id, "operator", "account.revoked", {"account_id": account_id})
        return bool(cur.rowcount)
