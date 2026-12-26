"""Security / reliability / speed hardening tests."""
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.connectors import (ConnectorError, build_connector,  # noqa: E402
                            clear_connector_cache, validate_connector_config)
from app.runtime import chat  # noqa: E402
from app.seed import MAPPING, seed  # noqa: E402
from app.store import Store  # noqa: E402

CSV = os.path.join(os.path.dirname(__file__), "..", "data", "listings.csv")
PUBLIC_DNS = [(2, 1, 6, "", ("93.184.216.34", 443))]


class ConnectorSecurityTest(unittest.TestCase):
    def setUp(self):
        clear_connector_cache()
        os.environ.pop("REST_ALLOW_PRIVATE", None)
        os.environ.pop("REST_ALLOW_HTTP", None)

    def test_ssrf_targets_blocked(self):
        for url in ("https://127.0.0.1/api", "https://169.254.169.254/latest",
                    "https://10.0.0.5/api", "https://[::1]/api",
                    "https://localhost/api", "http://client.example.com/api",
                    "https://user:pass@client.example.com/api"):
            with self.assertRaises(ConnectorError, msg=url):
                build_connector({"type": "rest", "config": {"url": url},
                                 "mapping": MAPPING}).fetch_all()

    def test_secret_in_config_rejected_env_ref_ok(self):
        with self.assertRaises(ValueError):
            validate_connector_config(
                "rest", {"url": "https://client.example.com",
                         "api_token": "plaintext"}, MAPPING)
        validate_connector_config(
            "rest", {"url": "https://client.example.com",
                     "auth_header_env": "CLIENT_API_TOKEN"}, MAPPING)
        with self.assertRaises(ValueError):
            validate_connector_config(
                "sql", {"dsn_env": "not an env name", "table": "listings"},
                MAPPING)

    def test_sql_identifier_injection_rejected(self):
        bad = {"entity": "property",
               "fields": {"id": "listing_id; DROP TABLE listings"}}
        with self.assertRaises(ValueError):
            validate_connector_config(
                "sql", {"path": "data/x.db", "table": "listings"}, bad)
        with self.assertRaises(ConnectorError):
            build_connector({"type": "sql",
                             "config": {"path": "data/x.db",
                                        "table": "listings;DROP"},
                             "mapping": MAPPING}).fetch_all()

    def test_file_path_restrictions(self):
        os.environ["CONNECTOR_ALLOWED_DIRS"] = os.path.realpath(
            os.path.join(os.path.dirname(__file__), "..", "data"))
        try:
            with self.assertRaises(ConnectorError):
                build_connector({"type": "csv",
                                 "config": {"path": "/etc/passwd.csv"},
                                 "mapping": MAPPING}).fetch_all()
            with self.assertRaises(ConnectorError):
                build_connector({"type": "csv",
                                 "config": {"path": "data/listings.txt"},
                                 "mapping": MAPPING}).fetch_all()
        finally:
            os.environ.pop("CONNECTOR_ALLOWED_DIRS", None)

    def test_rest_retry_and_size_cap(self):
        import urllib.error
        payload = json.dumps([{"listing_id": "R1", "name_ar": "شقة",
                               "price_sar": 5, "city_name": "جدة",
                               "bedrooms": 1, "details": ""}]).encode()

        class Resp:
            def read(self, n=-1):
                return payload if n < 0 else payload[:n]
            def __enter__(self):
                return self
            def __exit__(self, *a):
                pass

        err = urllib.error.HTTPError("https://x", 503, "down", {}, None)
        conn = build_connector({"type": "rest",
                                "config": {"url": "https://client.example.com/a",
                                           "retries": 2},
                                "mapping": MAPPING})
        with patch("app.connectors.socket.getaddrinfo", return_value=PUBLIC_DNS), \
                patch("app.connectors.urllib.request.urlopen",
                      side_effect=[err, Resp()]) as mock_open, \
                patch("app.connectors.time.sleep"):
            self.assertEqual(conn.search(["شقة"])[0]["id"], "R1")
            self.assertEqual(mock_open.call_count, 2)

        clear_connector_cache()
        big = build_connector({"type": "rest",
                               "config": {"url": "https://client.example.com/a",
                                          "max_bytes": 1024, "retries": 0},
                               "mapping": MAPPING})

        class BigResp(Resp):
            def read(self, n=-1):
                return b"x" * 5000 if n < 0 else b"x" * n
        with patch("app.connectors.socket.getaddrinfo", return_value=PUBLIC_DNS), \
                patch("app.connectors.urllib.request.urlopen",
                      return_value=BigResp()):
            with self.assertRaises(ConnectorError):
                big.fetch_all()


class ReliabilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "platform.db")
        self.tenant, self.connector, self.employee = seed(self.db, CSV)
        self.store = Store(self.db)
        self.tid = self.tenant["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def emp(self):
        return self.store.get_employee(self.tid, self.employee["id"])

    def test_connector_down_escalates_not_crashes(self):
        self.store.update_connector(
            self.tid, self.connector["id"],
            {"config": {"path": "data/does-not-exist.csv"}})
        r = chat(self.store, self.tid, self.emp(), "شقة في الرياض")
        self.assertTrue(r["escalated"])
        self.assertTrue(r["connector_unavailable"])
        self.assertEqual(r["citations"], [])

    def test_lead_idempotency(self):
        for _ in range(2):
            chat(self.store, self.tid, self.emp(),
                 "عايز احجز معاينة شقة في الرياض", contact="0500",
                 idempotency_key="booking-1")
        self.assertEqual(len(self.store.list_leads(self.tid)), 1)

    def test_transaction_rolls_back(self):
        original = self.store.generate_invoice

        def boom(*a, **kw):
            raise RuntimeError("invoice failed")
        self.store.generate_invoice = boom
        try:
            with self.assertRaises(RuntimeError):
                self.store.create_subscription(
                    self.tid, {"plan_name": "x", "monthly_price": 10})
        finally:
            self.store.generate_invoice = original
        plans = [s["plan_name"] for s in self.store.list_subscriptions(self.tid)]
        self.assertNotIn("x", plans)

    def test_concurrent_chat_no_errors(self):
        errors = []

        def worker(n):
            try:
                r = chat(self.store, self.tid, self.emp(), "شقة في الرياض",
                         contact=str(n), idempotency_key=f"k-{n}")
                assert r["citations"]
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(20)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])

    def test_audit_sanitizes_secrets_and_channel_masked(self):
        self.store.audit(self.tid, "admin", "test",
                         {"api_key": "should-not-appear", "ok": 1})
        detail = self.store.list_audit(self.tid)[0]["detail"]
        self.assertEqual(detail["api_key"], "[redacted]")
        channel = self.store.create_channel(self.tid, {
            "phone_number_id": "12345", "verify_token": "verify-secret-1",
            "access_token_env": "WHATSAPP_ACCESS_TOKEN",
            "employee_id": self.employee["id"]})
        self.assertEqual(channel["verify_token"], "********")

    def test_pagination(self):
        for i in range(3):
            self.store.create_employee(self.tid, {"name": f"e{i}"})
        page = self.store.list_employees(self.tid, limit=2, offset=0)
        self.assertEqual(len(page), 2)
        page2 = self.store.list_employees(self.tid, limit=2, offset=2)
        self.assertTrue({e["id"] for e in page}.isdisjoint(
            {e["id"] for e in page2}))


class ApiHardeningTest(unittest.TestCase):
    def make_client(self, **env):
        from fastapi.testclient import TestClient
        os.environ["PLATFORM_DB"] = os.path.join(tempfile.mkdtemp(), "api.db")
        os.environ["ADMIN_API_KEY"] = "test-admin-key-long-enough"
        os.environ.pop("ALLOW_UNAUTHENTICATED_BOOTSTRAP", None)
        for k, v in env.items():
            os.environ[k] = v
        import importlib
        import app.main as main
        importlib.reload(main)
        return TestClient(main.app, raise_server_exceptions=False)

    def tearDown(self):
        for k in ("RATE_LIMIT_PER_MINUTE", "MAX_BODY_BYTES"):
            os.environ.pop(k, None)

    def test_bootstrap_gated_and_health_and_headers(self):
        client = self.make_client()
        self.assertEqual(client.post("/tenants", json={"name": "x"}).status_code,
                         401)
        ok = client.post("/tenants", json={"name": "x"},
                         headers={"X-Admin-Key": "test-admin-key-long-enough"})
        self.assertEqual(ok.status_code, 201)
        self.assertEqual(client.get("/healthz").status_code, 200)
        self.assertEqual(client.get("/readyz").json()["db"], True)
        headers = client.get("/healthz").headers
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertIn("x-request-id", headers)
        self.assertEqual(client.get("/docs").status_code, 404)

    def test_validation_strips_input_and_rejects_extra(self):
        client = self.make_client()
        r = client.post("/tenants", headers={
            "X-Admin-Key": "test-admin-key-long-enough"},
            json={"name": "x", "api_key": "super-secret-value"})
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("super-secret-value", r.text)

    def test_body_size_and_rate_limit(self):
        client = self.make_client(MAX_BODY_BYTES="1024",
                                  RATE_LIMIT_PER_MINUTE="3")
        big = client.post("/tenants", content=b"x" * 2048,
                          headers={"Content-Type": "application/json"})
        self.assertEqual(big.status_code, 413)
        codes = [client.get("/employees").status_code for _ in range(5)]
        self.assertIn(429, codes)

    def test_startup_config_validation(self):
        import app.main as main
        with patch.dict(os.environ, {"RATE_LIMIT_PER_MINUTE": "banana"}):
            with self.assertRaises(RuntimeError):
                main.validate_startup_config()


if __name__ == "__main__":
    unittest.main()
