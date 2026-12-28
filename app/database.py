"""Platform database routing: SQLite (default) or Postgres primary/replicas.

The Store speaks one portable SQL dialect (``?`` placeholders). This module
translates placeholders for Postgres, routes writes to the primary and reads
round-robin across replicas, and keeps read-your-writes by sticking a thread
to the primary briefly after it writes (replica lag must never hide a row the
same request just created). Replica errors fall back to the primary.

Postgres connections come from a bounded pool per endpoint; psycopg is an
optional, lazily imported dependency. SQLite keeps its single WAL connection
(local dev / tests / single-node demo).
"""
import hashlib
import itertools
import os
import queue
import re
import sqlite3
import threading
import time


def is_read_query(sql):
    return sql.lstrip().split(None, 1)[0].upper() in ("SELECT", "WITH")


def translate_sql(sql, dialect):
    """Portable ``?`` SQL -> dialect SQL. Only our own queries pass here."""
    if dialect == "sqlite":
        return sql
    if dialect != "postgres":
        raise ValueError(f"unknown dialect: {dialect}")
    out = sql
    if out.lstrip().upper().startswith("INSERT OR IGNORE INTO"):
        out = re.sub(r"(?i)^(\s*)INSERT OR IGNORE INTO", r"\1INSERT INTO", out)
        out = out.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    out = out.replace("BEGIN IMMEDIATE", "BEGIN")
    return out.replace("?", "%s")


def postgres_schema(sqlite_schema):
    """SQLite DDL -> Postgres DDL (types only; syntax is otherwise shared)."""
    out = sqlite_schema.replace(" REAL", " DOUBLE PRECISION")
    return out


class CursorResult:
    """Materialized result: rows survive returning the connection to a pool."""

    def __init__(self, rows, rowcount=-1):
        self._rows = list(rows)
        self.rowcount = rowcount if rowcount is not None else -1
        self._pos = 0

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self):
        rows = self._rows[self._pos:]
        self._pos = len(self._rows)
        return rows

    def __iter__(self):
        return iter(self.fetchall())


class BoundedPool:
    """Bounded connection pool: min pre-created lazily, max hard cap,
    acquire timeout instead of unbounded queueing."""

    def __init__(self, factory, min_size=1, max_size=10, timeout=5.0):
        if not 0 <= min_size <= max_size or max_size < 1:
            raise ValueError("pool sizes must satisfy 0 <= min <= max, max >= 1")
        self._factory = factory
        self.min_size, self.max_size, self.timeout = min_size, max_size, timeout
        self._idle = queue.Queue()
        self._created = 0
        self._lock = threading.Lock()
        self._closed = False

    def _create(self):
        with self._lock:
            if self._created >= self.max_size:
                return None
            self._created += 1
        try:
            return self._factory()
        except Exception:
            with self._lock:
                self._created -= 1
            raise

    def acquire(self):
        if self._closed:
            raise RuntimeError("connection pool is closed")
        try:
            return self._idle.get_nowait()
        except queue.Empty:
            pass
        conn = self._create()
        if conn is not None:
            return conn
        try:
            return self._idle.get(timeout=self.timeout)
        except queue.Empty:
            raise TimeoutError(
                f"no database connection available within {self.timeout}s "
                f"(pool max={self.max_size})") from None

    def release(self, conn, discard=False):
        if discard or self._closed:
            with self._lock:
                self._created -= 1
            try:
                conn.close()
            except Exception:
                pass
            return
        self._idle.put(conn)

    def warm(self):
        conns = [self.acquire() for _ in range(self.min_size)]
        for c in conns:
            self.release(c)

    def close(self):
        self._closed = True
        while True:
            try:
                self._idle.get_nowait().close()
            except queue.Empty:
                return
            except Exception:
                pass

    @property
    def created(self):
        return self._created


def _postgres_factory(dsn, autocommit=True):
    def factory():
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as e:
            raise RuntimeError(
                "DATABASE_URL is Postgres but psycopg is not installed; "
                "pip install 'psycopg[binary]'") from e
        return psycopg.connect(dsn, autocommit=autocommit, row_factory=dict_row)
    return factory


def _sqlite_factory(path):
    def factory():
        conn = sqlite3.connect(path, check_same_thread=False, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn
    return factory


def _dialect_of(url):
    if url.startswith(("postgresql://", "postgres://")):
        return "postgres"
    if url.startswith("sqlite://") or not "://" in url:
        return "sqlite"
    raise ValueError(f"unsupported DATABASE_URL scheme: {url.split('://')[0]}")


def _sqlite_path(url):
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///"):] or ":memory:"
    if url.startswith("sqlite://"):
        return url[len("sqlite://"):] or ":memory:"
    return url


class RoutedConnection:
    """One facade over primary (+replicas). Store code calls execute/commit
    exactly as it did on a raw sqlite3 connection.

    - writes and transactions -> primary (connection pinned per thread)
    - reads -> replicas round-robin, falling back to primary on error
    - after a write, the writing thread reads from primary for
      ``sticky_seconds`` (read-your-writes under replica lag)
    """

    def __init__(self, primary_url, replica_urls=(), pool_min=1, pool_max=10,
                 pool_timeout=5.0, sticky_seconds=5.0, factories=None):
        self.dialect = _dialect_of(primary_url)
        self.primary_url = primary_url
        self.replica_urls = list(replica_urls)
        self.sticky_seconds = sticky_seconds
        self._local = threading.local()
        self._counter = itertools.count()
        self._counter_lock = threading.Lock()
        factories = factories or {}
        self._primary_pool = BoundedPool(
            factories.get("primary") or self._factory(primary_url),
            pool_min if self.dialect == "postgres" else 1,
            pool_max if self.dialect == "postgres" else 1, pool_timeout)
        self._replica_pools = [
            BoundedPool(factories.get(f"replica{i}") or self._factory(url),
                        pool_min, pool_max, pool_timeout)
            for i, url in enumerate(self.replica_urls)]
        self.stats = {"primary_reads": 0, "replica_reads": 0,
                      "replica_fallbacks": 0, "writes": 0}
        self._stats_lock = threading.Lock()

    def _factory(self, url):
        if _dialect_of(url) == "postgres":
            return _postgres_factory(url)
        return _sqlite_factory(_sqlite_path(url))

    @property
    def is_postgres(self):
        return self.dialect == "postgres"

    def _bump(self, key):
        with self._stats_lock:
            self.stats[key] += 1

    def _run(self, conn, sql, params):
        cur = conn.execute(translate_sql(sql, self.dialect), params or ())
        rows = []
        if cur.description is not None:
            rows = cur.fetchall()
        return CursorResult(rows, cur.rowcount)

    def _sticky(self):
        return time.monotonic() < getattr(self._local, "sticky_until", 0)

    def execute(self, sql, params=()):
        head = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
        if head == "BEGIN":
            conn = self._primary_pool.acquire()
            self._local.tx_conn = conn
            try:
                if self.is_postgres:
                    conn.autocommit = False
                return self._run(conn, sql, params)
            except Exception:
                self._local.tx_conn = None
                self._primary_pool.release(conn, discard=True)
                raise
        tx_conn = getattr(self._local, "tx_conn", None)
        if tx_conn is not None:
            return self._run(tx_conn, sql, params)
        if is_read_query(sql) and self._replica_pools and not self._sticky():
            with self._counter_lock:
                idx = next(self._counter) % len(self._replica_pools)
            pool = self._replica_pools[idx]
            conn = None
            try:
                conn = pool.acquire()
                result = self._run(conn, sql, params)
                pool.release(conn)
                self._bump("replica_reads")
                return result
            except Exception:
                if conn is not None:
                    pool.release(conn, discard=True)
                self._bump("replica_fallbacks")  # fall through to primary
        conn = self._primary_pool.acquire()
        try:
            result = self._run(conn, sql, params)
        except Exception:
            self._primary_pool.release(conn, discard=self.is_postgres)
            raise
        if self.dialect == "sqlite":
            # Single shared connection: caller commits explicitly (legacy
            # semantics the Store's transaction manager relies on).
            self._primary_pool.release(conn)
        else:
            self._primary_pool.release(conn)  # autocommit outside tx
        if is_read_query(sql):
            self._bump("primary_reads")
        else:
            self._bump("writes")
            self._local.sticky_until = time.monotonic() + self.sticky_seconds
        return result

    def executescript(self, script):
        if self.dialect == "sqlite":
            conn = self._primary_pool.acquire()
            try:
                conn.executescript(script)
            finally:
                self._primary_pool.release(conn)
            return
        conn = self._primary_pool.acquire()
        try:
            with conn.cursor() as cur:
                cur.execute(postgres_schema(script))
        finally:
            self._primary_pool.release(conn)

    def commit(self):
        tx_conn = getattr(self._local, "tx_conn", None)
        if tx_conn is not None:
            try:
                tx_conn.commit()
            finally:
                self._local.tx_conn = None
                if self.is_postgres:
                    tx_conn.autocommit = True
                self._primary_pool.release(tx_conn)
        elif self.dialect == "sqlite":
            conn = self._primary_pool.acquire()
            try:
                conn.commit()
            finally:
                self._primary_pool.release(conn)
        # Postgres outside a transaction is autocommit: nothing to do.

    def rollback(self):
        tx_conn = getattr(self._local, "tx_conn", None)
        if tx_conn is not None:
            try:
                tx_conn.rollback()
            finally:
                self._local.tx_conn = None
                if self.is_postgres:
                    tx_conn.autocommit = True
                self._primary_pool.release(tx_conn)
        elif self.dialect == "sqlite":
            conn = self._primary_pool.acquire()
            try:
                conn.rollback()
            finally:
                self._primary_pool.release(conn)

    def ping(self):
        self.execute("SELECT 1").fetchone()
        return True

    def close(self):
        self._primary_pool.close()
        for pool in self._replica_pools:
            pool.close()


def connection_from_env(default_path="platform.db"):
    """DATABASE_URL wins; else PLATFORM_DB sqlite path (legacy default).
    Replicas: DATABASE_REPLICA_URLS=comma,separated,urls."""
    primary = os.environ.get("DATABASE_URL") or \
        os.environ.get("PLATFORM_DB") or default_path
    replicas = [u.strip() for u in
                os.environ.get("DATABASE_REPLICA_URLS", "").split(",")
                if u.strip()]
    return RoutedConnection(
        primary, replicas,
        pool_min=int(os.environ.get("DB_POOL_MIN", "1")),
        pool_max=int(os.environ.get("DB_POOL_MAX", "10")),
        pool_timeout=float(os.environ.get("DB_POOL_TIMEOUT", "5")),
        sticky_seconds=float(os.environ.get("READ_YOUR_WRITES_SECONDS", "5")))


class ShardRouter:
    """Consistent-hash tenant -> shard routing (readiness, default 1 shard).

    Adding a shard remaps only ~1/N of tenants. DSN resolution order:
    ``SHARD_<n>_DATABASE_URL`` env, else ``SHARD_DSN_PATTERN`` with
    ``{shard}`` substituted, else the primary DATABASE_URL.
    """

    def __init__(self, shard_count=1, dsn_pattern=None, env=None,
                 virtual_nodes=128):
        if shard_count < 1:
            raise ValueError("shard_count must be >= 1")
        self.shard_count = shard_count
        self.dsn_pattern = dsn_pattern
        self.env = env if env is not None else os.environ
        ring = []
        for shard in range(shard_count):
            for v in range(virtual_nodes):
                ring.append((self._hash(f"shard-{shard}#{v}"), shard))
        self._ring = sorted(ring)

    @staticmethod
    def _hash(key):
        return int(hashlib.sha256(str(key).encode()).hexdigest()[:16], 16)

    def shard_for(self, tenant_id):
        if self.shard_count == 1:
            return 0
        h = self._hash(tenant_id)
        for point, shard in self._ring:
            if h <= point:
                return shard
        return self._ring[0][1]

    def dsn_for(self, tenant_id):
        shard = self.shard_for(tenant_id)
        specific = self.env.get(f"SHARD_{shard}_DATABASE_URL")
        if specific:
            return specific
        pattern = self.dsn_pattern or self.env.get("SHARD_DSN_PATTERN")
        if pattern:
            return pattern.format(shard=shard)
        return self.env.get("DATABASE_URL", "")

    @classmethod
    def from_env(cls):
        return cls(shard_count=int(os.environ.get("SHARD_COUNT", "1")))


def set_tenant_context(conn, tenant_id):
    """Bind the RLS tenant for a Postgres transaction (see migrations/).
    No-op on SQLite, where tenant scoping is enforced in the Store layer."""
    if getattr(conn, "dialect", "sqlite") == "postgres":
        conn.execute("SELECT set_config('app.tenant_id', ?, true)",
                     (str(tenant_id),))
