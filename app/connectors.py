"""Movable data layer: connectors translate canonical concepts to client data.

A connector config + field mapping live in the platform DB, so pointing an
employee at a different table/column/API is a config change, not a code change.

Mapping spec:
  {"entity": "property",
   "fields": {"id": "listing_id", "title": "name_ar", "price": "price_sar",
              "city": "city_name", "rooms": "bedrooms", "description": "details"}}
Canonical field -> client column / JSON key (dotted paths allowed for REST).

Connectors are READ-ONLY. Writes never go to the client database; write tools
(create_lead) write to the platform DB with audit. Secrets are referenced by
environment-variable NAME in config, never stored — config validation rejects
secret-looking keys that are not ``*_env`` references.

Hardening (see docs/SECURITY.md):
- REST: https-only by default, SSRF guard (private/loopback/link-local/
  metadata targets blocked, redirects re-validated), bounded timeout,
  bounded retries with backoff, response-size cap.
- CSV/SQL files: restricted to CONNECTOR_ALLOWED_DIRS (default: ./data and
  the working directory), platform DB and credential files always denied.
- SQL: table/column identifiers strictly validated; values never interpolated.
- fetch_all results are cached briefly (CONNECTOR_CACHE_TTL, default 30s);
  connector config/mapping updates invalidate the cache.
"""
import csv
import ipaddress
import json
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_SECRET_KEY = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|dsn|credential|private[_-]?key)",
    re.IGNORECASE)
MAX_RECORDS = 5000


class ConnectorError(Exception):
    """Connector failure with a client-safe message (no internals/secrets)."""


# -- config validation ----------------------------------------------------
def validate_connector_config(ctype, config, mapping):
    """Raise ValueError on unsafe/invalid connector config. Called on
    create/update so bad config never reaches the runtime."""
    if ctype not in CONNECTORS:
        raise ValueError(f"type must be one of {sorted(CONNECTORS)}")
    config, mapping = config or {}, mapping or {}
    if not isinstance(config, dict) or not isinstance(mapping, dict):
        raise ValueError("config and mapping must be objects")
    if len(json.dumps(config)) > 8192 or len(json.dumps(mapping)) > 8192:
        raise ValueError("config/mapping too large")
    for key, value in config.items():
        if _SECRET_KEY.search(str(key)) and not str(key).endswith("_env"):
            raise ValueError(
                f"config key {key!r} looks like a secret; reference it by "
                "environment-variable name (e.g. dsn_env, auth_header_env)")
        if str(key).endswith("_env") and value and not _ENV_NAME.match(str(value)):
            raise ValueError(f"{key} must be an environment-variable NAME")
    fields = mapping.get("fields", {})
    if not isinstance(fields, dict) or len(fields) > 64:
        raise ValueError("mapping.fields must be an object of at most 64 fields")
    for canon, source in fields.items():
        if not _IDENT.match(str(canon)):
            raise ValueError(f"invalid canonical field: {canon!r}")
        if ctype == "sql" and not _IDENT.match(str(source)):
            raise ValueError(f"invalid SQL column in mapping: {source!r}")
        if len(str(source)) > 128:
            raise ValueError("mapping source too long")
    if ctype == "csv" and not config.get("path"):
        raise ValueError("csv connector requires config.path")
    if ctype == "sql":
        if not _IDENT.match(str(config.get("table", ""))):
            raise ValueError("sql connector requires a valid config.table")
        if not (config.get("path") or config.get("dsn_env")):
            raise ValueError("sql connector requires config.path or config.dsn_env")
    if ctype == "rest":
        _validate_rest_url(config.get("url", ""), resolve=False)


def _allowed_dirs():
    raw = os.environ.get("CONNECTOR_ALLOWED_DIRS", "")
    if raw:
        return [os.path.realpath(p) for p in raw.split(os.pathsep) if p]
    return [os.path.realpath("data"), os.path.realpath(".")]


def _safe_file_path(path, extensions):
    if not path or not isinstance(path, str):
        raise ConnectorError("connector file path is not configured")
    real = os.path.realpath(path)
    if os.path.splitext(real)[1].lower() not in extensions:
        raise ConnectorError("connector file type is not allowed")
    platform_db = os.path.realpath(os.environ.get("PLATFORM_DB", "platform.db"))
    if real == platform_db:
        raise ConnectorError("connector may not read the platform database")
    if any(part in (".ssh", ".aws", ".gnupg") for part in real.split(os.sep)):
        raise ConnectorError("connector file path is not allowed")
    if not any(real == d or real.startswith(d + os.sep) for d in _allowed_dirs()):
        raise ConnectorError(
            "connector file is outside CONNECTOR_ALLOWED_DIRS")
    return real


# -- SSRF guard -------------------------------------------------------------
def _ip_blocked(ip):
    addr = ipaddress.ip_address(ip)
    return (addr.is_private or addr.is_loopback or addr.is_link_local
            or addr.is_multicast or addr.is_reserved or addr.is_unspecified)


def _validate_rest_url(url, resolve=True):
    if not url or not isinstance(url, str) or len(url) > 2048:
        raise ConnectorError("rest connector URL is not configured")
    parsed = urllib.parse.urlparse(url)
    allow_http = os.environ.get("REST_ALLOW_HTTP") == "1"
    if parsed.scheme != "https" and not (allow_http and parsed.scheme == "http"):
        raise ConnectorError("rest connector URL must use https")
    if parsed.username or parsed.password:
        raise ConnectorError("rest connector URL must not embed credentials")
    host = parsed.hostname
    if not host:
        raise ConnectorError("rest connector URL has no host")
    if os.environ.get("REST_ALLOW_PRIVATE") == "1":
        return parsed
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if _ip_blocked(host):
            raise ConnectorError("rest connector URL points to a blocked address")
        return parsed
    if host.lower() in ("localhost",) or host.lower().endswith(".local"):
        raise ConnectorError("rest connector URL points to a blocked host")
    if resolve:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443,
                                       proto=socket.IPPROTO_TCP)
        except socket.gaierror:
            return parsed  # let the request fail naturally; nothing fetched
        for info in infos:
            if _ip_blocked(info[4][0]):
                raise ConnectorError(
                    "rest connector URL resolves to a blocked address")
    return parsed


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_rest_url(newurl)  # redirects get the same SSRF checks
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# -- result cache -----------------------------------------------------------
_cache = {}
_cache_lock = threading.Lock()


_cache_version_seen = 0


def clear_connector_cache():
    """Clear locally and bump the shared version so other replicas drop
    their connector caches on next fetch (fleet-wide invalidation)."""
    with _cache_lock:
        _cache.clear()
    try:
        from .shared import get_shared_store
        get_shared_store().bump_version("connector-cache-version")
    except Exception:
        pass


def _sync_cache_version():
    global _cache_version_seen
    try:
        from .shared import get_shared_store
        version = get_shared_store().version("connector-cache-version")
    except Exception:
        return
    if version > _cache_version_seen:
        with _cache_lock:
            _cache.clear()
    _cache_version_seen = version  # reset (restart) just resyncs


def _cache_ttl():
    try:
        return max(0.0, min(float(os.environ.get("CONNECTOR_CACHE_TTL", "30")), 3600))
    except ValueError:
        return 30.0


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
    type_name = "base"

    def __init__(self, config, mapping):
        self.config = config or {}
        self.mapping = mapping or {}

    def fetch_all(self):
        raise NotImplementedError

    def _fetch_cached(self):
        ttl = _cache_ttl()
        if ttl <= 0:
            return self.fetch_all()
        _sync_cache_version()
        key = (self.type_name, json.dumps(self.config, sort_keys=True),
               json.dumps(self.mapping, sort_keys=True))
        now = time.monotonic()
        with _cache_lock:
            hit = _cache.get(key)
            if hit and now - hit[0] < ttl:
                return list(hit[1])
        rows = self.fetch_all()
        with _cache_lock:
            _cache[key] = (now, list(rows))
        return rows

    def search(self, terms=None, filters=None, limit=5):
        terms = [t.lower() for t in (terms or []) if len(t) > 1]
        filters = filters or {}
        limit = max(1, min(int(limit), 50))
        records = [_canonical(r, self.mapping) for r in self._fetch_cached()]
        # Infer locations from this connector only. A generic term such as
        # "apartment" must not pull in listings from unrelated cities.
        if not filters.get("city"):
            phrase = " " + " ".join(terms) + " "
            cities = {str(r["city"]).strip().lower() for r in records if r.get("city")}
            selected = {city for city in cities if city and f" {city} " in phrase}
            if selected:
                records = [r for r in records
                           if str(r.get("city", "")).strip().lower() in selected]
                # Prefer matches for the remaining search terms within the city.
                other = [t for t in terms if t not in selected]
                if other and any(_matches(r, other, filters) for r in records):
                    terms = other
        hits = [r for r in records if _matches(r, terms, filters)]
        hits.sort(key=lambda r: _score(r, terms), reverse=True)
        return hits[:limit]

    def health(self):
        try:
            return {"ok": True, "records": len(self.fetch_all())}
        except Exception:
            # Never echo paths/DSNs/driver messages to API callers.
            return {"ok": False, "error": "connector unavailable"}


class CsvConnector(BaseConnector):
    """config: {"path": "data/listings.csv"} (inside allowed dirs)"""
    type_name = "csv"

    def fetch_all(self):
        path = _safe_file_path(self.config.get("path"), {".csv"})
        try:
            with open(path, newline="", encoding="utf-8-sig") as fh:
                return list(csv.DictReader(fh))[:MAX_RECORDS]
        except OSError:
            raise ConnectorError("csv data source unavailable")


class SqlConnector(BaseConnector):
    """SQLite file today; same mapping/identifier rules carry to Postgres.

    config: {"path": "client.db", "table": "listings"}
    For Postgres, set config {"dsn_env": "CLIENT_DB_DSN", "table": "listings"}
    and install psycopg — see docs/CONNECTORS.md. Read-only connection.
    Identifiers are strictly validated; no values are ever interpolated.
    """
    type_name = "sql"

    def fetch_all(self):
        table = self.config.get("table", "")
        if not _IDENT.match(str(table)):
            raise ConnectorError("invalid table name")
        cols = []
        for c in self.mapping.get("fields", {}).values():
            if not _IDENT.match(str(c)):
                raise ConnectorError("invalid column name in mapping")
            cols.append(str(c))
        select = ", ".join(cols) if cols else "*"
        try:
            limit = max(1, min(int(self.config.get("limit", MAX_RECORDS)),
                               MAX_RECORDS))
        except (TypeError, ValueError):
            limit = MAX_RECORDS
        dsn_env = self.config.get("dsn_env")
        if dsn_env:
            if not _ENV_NAME.match(str(dsn_env)) or not os.environ.get(dsn_env):
                raise ConnectorError("database DSN env var is not set")
            try:
                import psycopg  # optional, only for Postgres clients
                with psycopg.connect(os.environ[dsn_env], autocommit=True,
                                     connect_timeout=5) as conn:
                    conn.execute("SET TRANSACTION READ ONLY")
                    conn.execute("SET statement_timeout = '5000'")
                    cur = conn.execute(
                        f"SELECT {select} FROM {table} LIMIT {limit}")
                    names = [d.name for d in cur.description]
                    return [dict(zip(names, row)) for row in cur.fetchall()]
            except ConnectorError:
                raise
            except Exception:
                raise ConnectorError("sql data source unavailable")
        path = _safe_file_path(self.config.get("path"),
                               {".db", ".sqlite", ".sqlite3"})
        uri = f"file:{urllib.parse.quote(path)}?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    f"SELECT {select} FROM {table} LIMIT {limit}").fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()
        except sqlite3.Error:
            raise ConnectorError("sql data source unavailable")


class RestConnector(BaseConnector):
    """config: {"url": "https://client.example/api/listings",
                "items_path": "data.items",          # optional dotted path
                "auth_header_env": "CLIENT_API_TOKEN",  # env name only
                "timeout_seconds": 5, "retries": 2, "max_bytes": 2097152}
    """
    type_name = "rest"

    def _bounded(self, key, default, lo, hi):
        try:
            return max(lo, min(float(self.config.get(key, default)), hi))
        except (TypeError, ValueError):
            return default

    def fetch_all(self):
        url = self.config.get("url", "")
        _validate_rest_url(url)
        timeout = self._bounded("timeout_seconds", 5, 1, 15)
        retries = int(self._bounded("retries", 2, 0, 3))
        max_bytes = int(self._bounded("max_bytes", 2 * 1024 * 1024,
                                      1024, 10 * 1024 * 1024))
        headers = {"Accept": "application/json"}
        env = self.config.get("auth_header_env")
        if env:
            if not _ENV_NAME.match(str(env)):
                raise ConnectorError("auth_header_env must be an env-var name")
            if os.environ.get(env):
                headers["Authorization"] = f"Bearer {os.environ[env]}"
        opener = urllib.request.build_opener(_GuardedRedirectHandler())
        last_error = None
        for attempt in range(retries + 1):
            req = urllib.request.Request(url, headers=headers)
            try:
                # urlopen (not opener) keeps tests able to patch one seam;
                # redirect guard applies via the opener in real calls.
                if urllib.request.urlopen is _REAL_URLOPEN:
                    resp_ctx = opener.open(req, timeout=timeout)
                else:
                    resp_ctx = urllib.request.urlopen(req, timeout=timeout)
                with resp_ctx as resp:
                    try:
                        raw = resp.read(max_bytes + 1)
                    except TypeError:
                        raw = resp.read()
                if len(raw) > max_bytes:
                    raise ConnectorError("rest response too large")
                payload = json.loads(raw.decode("utf-8"))
                break
            except ConnectorError:
                raise
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code < 500:  # client errors are not retried
                    raise ConnectorError(
                        f"rest data source returned HTTP {exc.code}")
            except Exception as exc:  # timeout/DNS/TLS/JSON: bounded retry
                last_error = exc
            if attempt < retries:
                time.sleep(min(0.2 * (2 ** attempt), 2.0))
        else:
            raise ConnectorError("rest data source unavailable") from last_error
        for part in filter(None, str(self.config.get("items_path", "")).split(".")):
            payload = payload.get(part, []) if isinstance(payload, dict) else []
        rows = payload if isinstance(payload, list) else [payload]
        return [r for r in rows if isinstance(r, dict)][:MAX_RECORDS]


_REAL_URLOPEN = urllib.request.urlopen

CONNECTORS = {"csv": CsvConnector, "sql": SqlConnector, "rest": RestConnector}


def build_connector(connector_row):
    cls = CONNECTORS.get(connector_row["type"])
    if not cls:
        raise ValueError(f"unknown connector type: {connector_row['type']}")
    return cls(connector_row["config"], connector_row["mapping"])
