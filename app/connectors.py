"""Movable data layer: connectors translate canonical concepts to client data.

A connector config + field mapping live in the platform DB, so pointing an
employee at a different table/column/API is a config change, not a code change.

Mapping spec:
  {"entity": "property",
   "fields": {"id": "listing_id", "title": "name_ar", "price": "price_sar",
              "city": "city_name", "rooms": "bedrooms", "description": "details"}}
Canonical field -> client column / JSON key (dotted paths allowed for REST).

Connectors are READ-ONLY by default. Writes never go to the client database in
this MVP; write tools (create_lead) write to the platform DB with audit.
Secrets are referenced by environment-variable NAME in config, never stored.
"""
import csv
import json
import os
import re
import sqlite3
import urllib.request

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _canonical(row, mapping):
    out = {}
    for canon, source in mapping.get("fields", {}).items():
        value = row
        for part in str(source).split("."):
            value = value.get(part) if isinstance(value, dict) else None
            if value is None:
                break
        out[canon] = value
    return out


def _matches(record, terms, filters):
    haystack = " ".join(str(v) for v in record.values() if v is not None).lower()
    if terms and not any(t in haystack for t in terms):
        return False
    if filters.get("city") and str(record.get("city", "")).lower() != filters["city"].lower():
        return False
    if filters.get("price_max") is not None:
        try:
            if float(record.get("price")) > filters["price_max"]:
                return False
        except (TypeError, ValueError):
            return False
    if filters.get("rooms_min") is not None:
        try:
            if float(record.get("rooms")) < filters["rooms_min"]:
                return False
        except (TypeError, ValueError):
            return False
    return True


def _score(record, terms):
    haystack = " ".join(str(v) for v in record.values() if v is not None).lower()
    return sum(haystack.count(t) for t in terms)


class BaseConnector:
    def __init__(self, config, mapping):
        self.config = config or {}
        self.mapping = mapping or {}

    def fetch_all(self):
        raise NotImplementedError

    def search(self, terms=None, filters=None, limit=5):
        terms = [t.lower() for t in (terms or []) if len(t) > 1]
        filters = filters or {}
        records = [_canonical(r, self.mapping) for r in self.fetch_all()]
        hits = [r for r in records if _matches(r, terms, filters)]
        hits.sort(key=lambda r: _score(r, terms), reverse=True)
        return hits[:limit]

    def health(self):
        try:
            return {"ok": True, "records": len(self.fetch_all())}
        except Exception as exc:  # surfaced to admin, not hidden
            return {"ok": False, "error": str(exc)}


class CsvConnector(BaseConnector):
    """config: {"path": "data/listings.csv"}"""

    def fetch_all(self):
        path = self.config["path"]
        with open(path, newline="", encoding="utf-8-sig") as fh:
            return list(csv.DictReader(fh))


class SqlConnector(BaseConnector):
    """SQLite file today; same mapping/identifier rules carry to Postgres.

    config: {"path": "client.db", "table": "listings"}
    For Postgres, set config {"dsn_env": "CLIENT_DB_DSN", "table": "listings"}
    and install psycopg — see docs/CONNECTORS.md. Read-only connection.
    """

    def fetch_all(self):
        table = self.config.get("table", "")
        if not _IDENT.match(table):
            raise ValueError("invalid table name")
        cols = [c for c in self.mapping.get("fields", {}).values() if _IDENT.match(str(c))]
        select = ", ".join(cols) if cols else "*"
        dsn_env = self.config.get("dsn_env")
        if dsn_env:
            import psycopg  # optional dependency, only for Postgres clients
            with psycopg.connect(os.environ[dsn_env], autocommit=True) as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                cur = conn.execute(f"SELECT {select} FROM {table} LIMIT 5000")
                names = [d.name for d in cur.description]
                return [dict(zip(names, row)) for row in cur.fetchall()]
        uri = f"file:{self.config['path']}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(f"SELECT {select} FROM {table} LIMIT 5000").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


class RestConnector(BaseConnector):
    """config: {"url": "https://client.example/api/listings",
                "items_path": "data.items",          # optional dotted path
                "auth_header_env": "CLIENT_API_TOKEN"}  # optional, env name only
    """

    def fetch_all(self):
        req = urllib.request.Request(self.config["url"],
                                     headers={"Accept": "application/json"})
        env = self.config.get("auth_header_env")
        if env and os.environ.get(env):
            req.add_header("Authorization", f"Bearer {os.environ[env]}")
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        for part in filter(None, self.config.get("items_path", "").split(".")):
            payload = payload.get(part, []) if isinstance(payload, dict) else []
        return payload if isinstance(payload, list) else [payload]


CONNECTORS = {"csv": CsvConnector, "sql": SqlConnector, "rest": RestConnector}


def build_connector(connector_row):
    cls = CONNECTORS.get(connector_row["type"])
    if not cls:
        raise ValueError(f"unknown connector type: {connector_row['type']}")
    return cls(connector_row["config"], connector_row["mapping"])
