import os
import pathlib
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.database import (BoundedPool, RoutedConnection, ShardRouter,
                          is_read_query, postgres_schema, translate_sql)
from app.shared import InMemorySharedStore, RedisSharedStore
from app.store import Store

ROOT = os.path.join(os.path.dirname(__file__), "..")


class FakeCursor:
    def __init__(self, rows, rowcount=-1):
        self._rows = rows
        self.rowcount = rowcount
        self.description = [("n",)] if rows is not None else None

    def fetchall(self):
        return list(self._rows or [])


class FakeConn:
    def __init__(self, name, fail=False):
        self.name, self.fail, self.queries = name, fail, []
        self.autocommit = True

    def execute(self, sql, params=()):
        if self.fail:
            raise RuntimeError(f"{self.name} down")
        self.queries.append(sql)
        if is_read_query(sql):
            return FakeCursor([{"src": self.name}])
        return FakeCursor(None, rowcount=1)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def routed(replicas=2, fail_replica=None, sticky=5.0):
    made = {}

    def factory(name, fail=False):
        def make():
            conn = FakeConn(name, fail)
            made[name] = conn
            return conn
        return make

    factories = {"primary": factory("primary")}
    for i in range(replicas):
        factories[f"replica{i}"] = factory(f"replica{i}", fail_replica == i)
    conn = RoutedConnection(
        "postgresql://u:p@primary/db",
        [f"postgresql://u:p@replica{i}/db" for i in range(replicas)],
        sticky_seconds=sticky, factories=factories)
    return conn, made


class RoutingTest(unittest.TestCase):
    def test_placeholder_translation(self):
        self.assertEqual(translate_sql("SELECT * FROM t WHERE id=?", "postgres"),
                         "SELECT * FROM t WHERE id=%s")
        self.assertIn("ON CONFLICT DO NOTHING", translate_sql(
            "INSERT OR IGNORE INTO t VALUES (?,?)", "postgres"))
        self.assertEqual(translate_sql("BEGIN IMMEDIATE", "postgres"), "BEGIN")
        self.assertIn("DOUBLE PRECISION", postgres_schema("x REAL"))

    def test_reads_round_robin_writes_primary(self):
        conn, _ = routed()
        sources = [conn.execute("SELECT 1").fetchone()["src"]
                   for _ in range(4)]
        self.assertEqual(sources, ["replica0", "replica1",
                                   "replica0", "replica1"])
        conn.execute("INSERT INTO t VALUES (?)", (1,))
        self.assertEqual(conn.stats["writes"], 1)

    def test_read_your_writes_sticks_to_primary(self):
        conn, _ = routed(sticky=0.2)
        conn.execute("UPDATE t SET x=?", (1,))
        self.assertEqual(conn.execute("SELECT 1").fetchone()["src"], "primary")
        time.sleep(0.25)
        self.assertTrue(conn.execute("SELECT 1").fetchone()["src"]
                        .startswith("replica"))

    def test_replica_failure_falls_back_to_primary(self):
        conn, _ = routed(replicas=1, fail_replica=0)
        self.assertEqual(conn.execute("SELECT 1").fetchone()["src"], "primary")
        self.assertEqual(conn.stats["replica_fallbacks"], 1)

    def test_transaction_pins_primary(self):
        conn, made = routed()
        conn.execute("BEGIN IMMEDIATE")
        self.assertEqual(conn.execute("SELECT 1").fetchone()["src"], "primary")
        conn.commit()
        self.assertIn("BEGIN", made["primary"].queries)


class PoolTest(unittest.TestCase):
    def test_bounded_pool_timeout_and_reuse(self):
        pool = BoundedPool(lambda: FakeConn("c"), min_size=0, max_size=2,
                           timeout=0.1)
        a, b = pool.acquire(), pool.acquire()
        with self.assertRaises(TimeoutError):
            pool.acquire()
        pool.release(a)
        self.assertIs(pool.acquire(), a)
        pool.release(b, discard=True)
        self.assertEqual(pool.created, 1)


class ShardRouterTest(unittest.TestCase):
    def test_distribution_and_stability(self):
        router = ShardRouter(shard_count=4)
        counts = [0] * 4
        for i in range(4000):
            counts[router.shard_for(f"tenant-{i}")] += 1
        self.assertTrue(all(700 < c < 1300 for c in counts), counts)
        self.assertEqual(router.shard_for("tenant-7"),
                         ShardRouter(4).shard_for("tenant-7"))

    def test_adding_shard_remaps_minority(self):
        before, after = ShardRouter(4), ShardRouter(5)
        moved = sum(1 for i in range(2000)
                    if before.shard_for(f"t{i}") != after.shard_for(f"t{i}"))
        self.assertLess(moved / 2000, 0.45)

    def test_dsn_resolution(self):
        env = {"SHARD_DSN_PATTERN": "postgresql://h/shard_{shard}",
               "SHARD_0_DATABASE_URL": "postgresql://special/db"}
        router = ShardRouter(1, env=env)
        self.assertEqual(router.dsn_for("any"), "postgresql://special/db")
        router = ShardRouter(4, env={"SHARD_DSN_PATTERN":
                                     "postgresql://h/shard_{shard}"})
        self.assertTrue(router.dsn_for("tenant-1")
                        .startswith("postgresql://h/shard_"))


class FakeRedis:
    def __init__(self):
        self.data, self.expiry = {}, {}

    def ping(self):
        return True

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    def delete(self, *keys):
        for k in keys:
            self.data.pop(k, None)

    def scan_iter(self, match=None, count=None):
        prefix = (match or "").rstrip("*")
        return [k for k in list(self.data) if k.startswith(prefix)]

    def incr(self, key):
        self.data[key] = str(int(self.data.get(key, "0")) + 1)
        return int(self.data[key])

    def expire(self, key, seconds):
        self.expiry[key] = seconds
        return True


class SharedStoreTest(unittest.TestCase):
    def test_redis_rate_limit_shared_across_replicas(self):
        client = FakeRedis()
        a, b = RedisSharedStore(client), RedisSharedStore(client)
        self.assertTrue(a.allow("k", 2))
        self.assertTrue(b.allow("k", 2))
        self.assertFalse(a.allow("k", 2))  # fleet-wide, not per-process

    def test_redis_claim_and_cache(self):
        client = FakeRedis()
        a, b = RedisSharedStore(client), RedisSharedStore(client)
        self.assertTrue(a.claim("dedupe:m1"))
        self.assertFalse(b.claim("dedupe:m1"))
        a.set_json("config:employee:t:e", {"name": "سارة"}, ttl=5)
        self.assertEqual(b.get_json("config:employee:t:e")["name"], "سارة")
        b.delete_prefix("config:employee:t:e")
        self.assertIsNone(a.get_json("config:employee:t:e"))
        self.assertEqual(a.bump_version("v"), 1)
        self.assertEqual(b.version("v"), 1)

    def test_memory_token_bucket(self):
        store = InMemorySharedStore()
        self.assertTrue(store.allow("k", 1))
        self.assertFalse(store.allow("k", 1))


class StoreScaleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "platform.db")
        self.shared = InMemorySharedStore()
        self.store = Store(self.db, shared=self.shared)
        self.tenant = self.store.create_tenant("شركة")
        self.tid = self.tenant["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_dedupe_and_cache_shared_across_store_instances(self):
        other = Store(self.db, shared=self.shared)
        self.assertTrue(self.store.claim_message("m1", self.tid, "c1"))
        self.assertFalse(other.claim_message("m1", self.tid, "c1"))
        emp = self.store.create_employee(self.tid, {"name": "سارة"})
        self.assertEqual(other.get_employee(self.tid, emp["id"])["name"],
                         "سارة")
        self.store.update_employee(self.tid, emp["id"], {"name": "ليلى"})
        # Shared cache invalidation: other replica sees the edit at once.
        self.assertEqual(other.get_employee(self.tid, emp["id"])["name"],
                         "ليلى")

    def test_old_schema_conversation_messages_migrates(self):
        old = os.path.join(self.tmp.name, "old.db")
        conn = sqlite3.connect(old)
        conn.execute("CREATE TABLE conversation_messages (id TEXT PRIMARY KEY,"
                     " conversation_id TEXT, direction TEXT, body TEXT,"
                     " external_id TEXT, created_at REAL)")
        conn.commit(); conn.close()
        store = Store(old, shared=InMemorySharedStore())
        store.log_conversation_message("c1", "in", "مرحبا", "m1",
                                       tenant_id=self.tid)
        history = store.conversation_history("c1")
        self.assertEqual(history[0]["tenant_id"], self.tid)
        self.assertEqual(history[0]["body"], "مرحبا")

    def test_sqlite_replica_read_routing(self):
        replica = os.path.join(self.tmp.name, "replica.db")
        src = sqlite3.connect(self.db)
        dst = sqlite3.connect(replica)
        src.backup(dst)
        dst.close(); src.close()
        conn = RoutedConnection(self.db, [replica], sticky_seconds=0)
        store = Store(connection=conn, shared=InMemorySharedStore())
        self.assertEqual(store.get_company(self.tid)["name"], "شركة")
        self.assertGreaterEqual(conn.stats["replica_reads"], 1)
        store.create_tenant("جديدة")  # write -> primary only
        self.assertGreaterEqual(conn.stats["writes"], 1)


class MigrationAndAssetsTest(unittest.TestCase):
    def test_migrate_sqlite_dry_run_and_apply(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import migrate_sqlite_to_postgres as mig
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src.db")
            store = Store(src, shared=InMemorySharedStore())
            tenant = store.create_tenant("شركة")
            store.create_employee(tenant["id"], {"name": "سارة"})
            target = os.path.join(tmp, "dst.db")
            Store(target, shared=InMemorySharedStore())  # create schema
            dry = mig.migrate(src, f"sqlite:///{target}", apply=False)
            self.assertEqual(dry["tenants"]["source_rows"], 1)
            self.assertEqual(dry["tenants"]["copied"], 0)
            done = mig.migrate(src, f"sqlite:///{target}", apply=True)
            self.assertTrue(done["employees"]["verified"])
            again = mig.migrate(src, f"sqlite:///{target}", apply=True)
            self.assertEqual(again["tenants"]["copied"], 0)  # idempotent

    def test_scaling_assets_exist(self):
        rls = pathlib.Path(ROOT, "migrations/001_postgres_rls.sql").read_text()
        self.assertIn("ROW LEVEL SECURITY", rls)
        self.assertIn("app.tenant_id", rls)
        compose = pathlib.Path(ROOT, "docker-compose.scale.yml").read_text()
        for needle in ("app1", "app2", "app3", "pgbouncer",
                       "postgres-replica", "redis", "DATABASE_REPLICA_URLS"):
            self.assertIn(needle, compose)
        nginx = pathlib.Path(ROOT, "deploy/nginx.conf").read_text()
        self.assertIn("least_conn", nginx)
        self.assertIn("client_max_body_size 256k", nginx)


if __name__ == "__main__":
    unittest.main()
