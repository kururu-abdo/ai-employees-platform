import csv
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.connectors import build_connector
from app.runtime import chat
from app.seed import MAPPING, seed
from app.store import Store


class PlatformTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "platform.db")
        csv_path = os.path.join(os.path.dirname(__file__), "..", "data", "listings.csv")
        self.tenant, self.connector, self.employee = seed(self.db, csv_path)
        self.store = Store(self.db)
        self.tid = self.tenant["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def emp(self):
        return self.store.get_employee(self.tid, self.employee["id"])

    def test_grounded_answer_with_citation(self):
        r = chat(self.store, self.tid, self.emp(), "عندكم شقة في الرياض؟")
        self.assertEqual(["P-101"], r["citations"])
        self.assertFalse(r["escalated"])
        self.assertEqual(r["record_source"], self.connector["name"])
        self.assertEqual(r["knowledge_titles"], [])

    def test_dashboard_sources(self):
        self.store.add_knowledge(self.tid, self.employee["id"], "FAQ", "Opening times")
        for page in (self.store.list_employees(self.tid), self.store.list_all_employees()):
            self.assertEqual(page[0]["knowledge_count"], 1)
            self.assertEqual(page[0]["source_type"], "csv")
            self.assertEqual(page[0]["source_name"], self.connector["name"])
            self.assertNotIn("source_config", page[0])

    def test_refusal_without_evidence(self):
        r = chat(self.store, self.tid, self.emp(), "عندكم قصر في المريخ؟")
        self.assertTrue(r["escalated"])
        self.assertEqual(r["citations"], [])

    def test_price_filter(self):
        r = chat(self.store, self.tid, self.emp(),
                 "شقة في جدة بسعر أقل من 500000")
        self.assertEqual(r["citations"], ["P-103"])

    def test_tenant_isolation(self):
        other = self.store.create_tenant("other")
        self.assertIsNone(self.store.get_employee(other["id"], self.employee["id"]))
        self.assertIsNone(self.store.get_connector(other["id"], self.connector["id"]))
        self.assertEqual(self.store.list_employees(other["id"]), [])
        self.assertIsNone(self.store.update_employee(
            other["id"], self.employee["id"], {"active": False}))
        self.assertTrue(self.emp()["active"])  # untouched

    def test_config_change_effective_immediately(self):
        self.store.update_employee(self.tid, self.employee["id"], {"active": False})
        r = chat(self.store, self.tid, self.emp(), "شقة في الرياض")
        self.assertTrue(r["escalated"])
        self.store.update_employee(self.tid, self.employee["id"],
                                   {"active": True, "model": "gpt-x",
                                    "instructions": "new instructions"})
        emp = self.emp()
        self.assertEqual(emp["model"], "gpt-x")
        self.assertEqual(emp["instructions"], "new instructions")

    def test_field_remapping_changes_data_path(self):
        # Remap canonical price -> bedrooms column: price filter now behaves
        # on bedrooms values, proving mapping (not code) drives the data path.
        mapping = {"entity": "property", "fields": dict(MAPPING["fields"], price="bedrooms")}
        self.store.update_connector(self.tid, self.connector["id"], {"mapping": mapping})
        r = chat(self.store, self.tid, self.emp(), "شقة بسعر أقل من 3")
        self.assertIn("P-103", r["citations"])  # 2 bedrooms < 3
        self.assertNotIn("P-102", r["citations"])  # 5 bedrooms

    def test_write_allowed_creates_lead_and_audit(self):
        r = chat(self.store, self.tid, self.emp(),
                 "عايز احجز معاينة لشقة الرياض", contact="0500000000")
        self.assertIsNotNone(r["lead"])
        actions = [a["action"] for a in self.store.list_audit(self.tid)]
        self.assertIn("lead.created", actions)

    def test_write_denied_without_permission(self):
        self.store.update_employee(self.tid, self.employee["id"],
                                   {"allow_writes": False})
        r = chat(self.store, self.tid, self.emp(), "عايز احجز معاينة")
        self.assertIsNone(r["lead"])
        actions = [a["action"] for a in self.store.list_audit(self.tid)]
        self.assertIn("lead.denied", actions)

    def test_auth_key(self):
        self.assertIsNotNone(self.store.tenant_for_key(self.tenant["api_key"]))
        self.assertIsNone(self.store.tenant_for_key("wrong"))
        self.assertIsNone(self.store.tenant_for_key(""))

    def test_sql_connector_readonly_and_mapping(self):
        os.environ["CONNECTOR_ALLOWED_DIRS"] = self.tmp.name
        client_db = os.path.join(self.tmp.name, "client.db")
        conn = sqlite3.connect(client_db)
        conn.execute("CREATE TABLE listings (listing_id TEXT, name_ar TEXT, "
                     "price_sar INT, city_name TEXT, bedrooms INT, details TEXT)")
        conn.execute("INSERT INTO listings VALUES ('X1','شقة اختبار',100,'الرياض',2,'')")
        conn.commit(); conn.close()
        c = build_connector({"type": "sql",
                             "config": {"path": client_db, "table": "listings"},
                             "mapping": MAPPING})
        hits = c.search(["اختبار"])
        self.assertEqual(hits[0]["id"], "X1")
        self.assertEqual(hits[0]["price"], 100)

    def test_rest_connector_mapping(self):
        import json
        from unittest.mock import patch
        payload = json.dumps({"data": {"items": [
            {"listing_id": "R1", "name_ar": "شقة رست", "price_sar": 5,
             "city_name": "جدة", "bedrooms": 1, "details": ""}]}}).encode()

        class Resp:
            def read(self): return payload
            def __enter__(self): return self
            def __exit__(self, *a): pass

        c = build_connector({"type": "rest",
                             "config": {"url": "https://client.example.com/api",
                                        "items_path": "data.items"},
                             "mapping": MAPPING})
        public = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with patch("app.connectors.socket.getaddrinfo", return_value=public), \
                patch("app.connectors.urllib.request.urlopen", return_value=Resp()):
            hits = c.search(["رست"])
        self.assertEqual(hits[0]["id"], "R1")


class ApiTest(unittest.TestCase):
    def test_api_auth_and_chat(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi not installed")
        os.environ["ALLOW_UNAUTHENTICATED_BOOTSTRAP"] = "1"  # dev bootstrap in tests
        os.environ["ADMIN_API_KEY"] = "integration-test"
        os.environ["PLATFORM_DB"] = os.path.join(tempfile.mkdtemp(), "api.db")
        import importlib
        import app.main as main
        importlib.reload(main)
        client = TestClient(main.app)
        self.assertEqual(client.get("/employees").status_code, 401)
        t = client.post("/tenants", json={"name": "demo"}).json()
        h = {"X-API-Key": t["api_key"]}
        csv_path = os.path.join(os.path.dirname(__file__), "..", "data", "listings.csv")
        conn = client.post("/connectors", headers={**h, "X-Admin-Key": "integration-test"}, json={
            "name": "c", "type": "csv", "config": {"path": csv_path},
            "mapping": MAPPING}).json()
        emp = client.post("/employees", headers=h, json={
            "name": "سارة", "connector_id": conn["id"]}).json()
        r = client.post(f"/employees/{emp['id']}/chat", headers=h,
                        json={"question": "شقة في بريدة"}).json()
        self.assertIn("P-105", r["citations"])


if __name__ == "__main__":
    unittest.main()
