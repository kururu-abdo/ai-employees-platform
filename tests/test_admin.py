import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.runtime import build_instructions, chat
from app.seed import seed
from app.store import Store


class AdminStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "platform.db")
        csv_path = os.path.join(os.path.dirname(__file__), "..",
                                "data", "listings.csv")
        self.tenant, self.connector, self.employee = seed(self.db, csv_path)
        self.store = Store(self.db)
        self.tid = self.tenant["id"]
        self.eid = self.employee["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def emp(self):
        return self.store.get_employee(self.tid, self.eid)

    def test_company_profile_and_suspend_blocks_replies(self):
        company = self.store.update_company(
            self.tid, {"sector": "عقارات", "contact": "ops@example.com"})
        self.assertEqual(company["sector"], "عقارات")
        self.assertNotIn("api_key_hash", company)
        r = chat(self.store, self.tid, self.emp(), "شقة في الرياض")
        self.assertFalse(r["escalated"])
        self.store.update_company(self.tid, {"status": "suspended"})
        r = chat(self.store, self.tid, self.emp(), "شقة في الرياض")
        self.assertTrue(r["escalated"])
        self.assertEqual(r["blocked"], "suspended")
        self.assertEqual(r["citations"], [])
        actions = [a["action"] for a in self.store.list_audit(self.tid)]
        self.assertIn("company.updated", actions)
        self.assertIn("reply.blocked", actions)
        self.store.update_company(self.tid, {"status": "active"})
        r = chat(self.store, self.tid, self.emp(), "شقة في الرياض")
        self.assertFalse(r["escalated"])

    def test_tasks_crud_and_runtime_inclusion(self):
        seeded = self.store.list_tasks(self.tid, self.eid)
        self.assertEqual(len(seeded), 3)  # demo tasks from seed
        task = self.store.create_task(self.tid, self.eid, {
            "title": "إرسال عروض الأسبوع", "description": "عرض أحدث العقارات",
            "trigger_note": "كل خميس", "enabled": True})
        self.assertIsNotNone(task)
        r = chat(self.store, self.tid, self.emp(), "شقة في الرياض")
        self.assertIn("إرسال عروض الأسبوع", r["active_tasks"])
        self.assertNotIn("متابعة العملاء المحتملين", r["active_tasks"])  # disabled
        text = build_instructions(self.emp(),
                                  self.store.list_tasks(self.tid, self.eid))
        self.assertIn("إرسال عروض الأسبوع", text)
        self.assertNotIn("متابعة العملاء المحتملين", text)
        self.store.update_task(self.tid, self.eid, task["id"],
                               {"enabled": False})
        r = chat(self.store, self.tid, self.emp(), "شقة في الرياض")
        self.assertNotIn("إرسال عروض الأسبوع", r["active_tasks"])
        other = self.store.create_tenant("other")
        self.assertIsNone(self.store.create_task(
            other["id"], self.eid, {"title": "x"}))
        self.assertTrue(self.store.delete_task(self.tid, self.eid, task["id"]))

    def test_employee_create_with_tasks_replace_all(self):
        emp = self.store.create_employee(self.tid, {
            "name": "موظف تسويق", "role": "marketing",
            "tasks": [{"title": "منشور يومي", "enabled": True}]})
        self.assertEqual([t["title"] for t in emp["tasks"]], ["منشور يومي"])
        emp = self.store.update_employee(self.tid, emp["id"], {
            "tasks": [{"title": "حملة أسبوعية", "enabled": True},
                      {"title": "تقرير شهري", "enabled": False}]})
        self.assertEqual([t["title"] for t in emp["tasks"]],
                         ["حملة أسبوعية", "تقرير شهري"])

    def test_contracts_crud(self):
        contract = self.store.create_contract(self.tid, {
            "employee_id": self.eid, "job_title": "موظفة خدمة عملاء",
            "role": "customer_service", "start_date": "2026-12-01",
            "end_date": "2027-11-30", "monthly_price": 499,
            "status": "active", "terms": "رد وحجز"})
        self.assertEqual(contract["status"], "active")
        listed = self.store.list_contracts()
        self.assertTrue(any(c["id"] == contract["id"]
                            and c["company_name"] for c in listed))
        updated = self.store.update_contract(
            self.tid, contract["id"], {"status": "paused",
                                       "monthly_price": 599})
        self.assertEqual(updated["status"], "paused")
        self.assertEqual(updated["monthly_price"], 599)
        with self.assertRaises(ValueError):
            self.store.create_contract(self.tid, {
                "job_title": "x", "status": "bogus"})
        other = self.store.create_tenant("other")
        self.assertIsNone(self.store.get_contract(other["id"], contract["id"]))
        self.assertTrue(self.store.delete_contract(self.tid, contract["id"]))
        actions = [a["action"] for a in self.store.list_audit(self.tid)]
        self.assertIn("contract.created", actions)
        self.assertIn("contract.updated", actions)

    def test_subscription_invoice_and_mark_paid(self):
        # Seed already created an active 499 subscription + invoice.
        subs = self.store.list_subscriptions(self.tid)
        self.assertEqual(len(subs), 1)
        invoices = self.store.list_invoices(self.tid)
        self.assertEqual(len(invoices), 1)
        self.assertEqual(invoices[0]["status"], "unpaid")
        self.assertEqual(invoices[0]["amount"], 499)
        again = self.store.generate_invoice(self.tid, subs[0]["id"])
        self.assertEqual(again["id"], invoices[0]["id"])  # idempotent
        paid = self.store.mark_invoice_paid(self.tid, invoices[0]["id"])
        self.assertEqual(paid["status"], "paid")
        self.assertIsNotNone(paid["paid_at"])

    def test_inactive_subscription_blocks_replies(self):
        sub = self.store.list_subscriptions(self.tid)[0]
        self.store.update_subscription(self.tid, sub["id"],
                                       {"status": "cancelled"})
        r = chat(self.store, self.tid, self.emp(), "شقة في الرياض")
        self.assertTrue(r["escalated"])
        self.assertEqual(r["blocked"], "subscription_inactive")
        self.store.update_subscription(self.tid, sub["id"],
                                       {"status": "active"})
        r = chat(self.store, self.tid, self.emp(), "شقة في الرياض")
        self.assertFalse(r["escalated"])

    def test_mrr_and_overview(self):
        other = self.store.create_tenant("شركة ثانية")
        self.store.create_subscription(other["id"], {
            "plan_name": "الاحترافية", "monthly_price": 999,
            "status": "active"})
        self.store.create_subscription(other["id"], {
            "plan_name": "ملغية", "monthly_price": 5000,
            "status": "cancelled"})
        overview = self.store.admin_overview()
        self.assertEqual(overview["mrr"], 499 + 999)
        self.assertEqual(overview["companies"], 2)
        self.assertGreaterEqual(overview["active_employees"], 1)
        self.assertEqual(overview["unpaid_invoices"], 2)


class AdminApiTest(unittest.TestCase):
    def test_admin_auth_and_dashboard_flow(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi not installed")
        os.environ["ALLOW_UNAUTHENTICATED_BOOTSTRAP"] = "1"  # dev bootstrap in tests
        os.environ["PLATFORM_DB"] = os.path.join(tempfile.mkdtemp(), "api.db")
        os.environ["ADMIN_API_KEY"] = "test-admin-key"
        import importlib
        import app.main as main
        importlib.reload(main)
        client = TestClient(main.app)

        # Dashboard page is public HTML; data APIs are not.
        page = client.get("/admin")
        self.assertEqual(page.status_code, 200)
        self.assertIn("لوحة المطور", page.text)
        self.assertEqual(client.get("/admin/overview").status_code, 401)
        self.assertEqual(client.get(
            "/admin/overview",
            headers={"X-Admin-Key": "wrong"}).status_code, 401)

        tenant = client.post("/tenants", json={"name": "شركة اختبار"}).json()
        tenant_h = {"X-API-Key": tenant["api_key"]}
        # Tenant key cannot reach developer scope, even as admin header.
        self.assertEqual(client.get(
            "/admin/companies",
            headers={"X-Admin-Key": tenant["api_key"]}).status_code, 401)
        self.assertEqual(client.get(
            "/admin/companies", headers=tenant_h).status_code, 401)

        admin_h = {"X-Admin-Key": "test-admin-key"}
        company = client.post("/admin/companies", headers=admin_h, json={
            "name": "مكتب عقاري", "sector": "عقارات"}).json()
        self.assertIn("api_key", company)
        emp = client.post(
            f"/admin/companies/{company['id']}/employees", headers=admin_h,
            json={"name": "سارة", "role": "customer_service",
                  "tasks": [{"title": "الرد على الاستفسارات",
                             "description": "من البيانات فقط",
                             "enabled": True}]}).json()
        self.assertEqual(emp["tasks"][0]["title"], "الرد على الاستفسارات")
        task = client.post(f"/admin/employees/{emp['id']}/tasks",
                           headers=admin_h,
                           json={"title": "حجز المعاينات"}).json()
        self.assertTrue(task["enabled"])
        contract = client.post("/admin/contracts", headers=admin_h, json={
            "tenant_id": company["id"], "employee_id": emp["id"],
            "job_title": "موظفة خدمة عملاء", "monthly_price": 499,
            "status": "active"}).json()
        self.assertEqual(contract["status"], "active")
        sub = client.post("/admin/subscriptions", headers=admin_h, json={
            "tenant_id": company["id"], "plan_name": "الأساسية",
            "monthly_price": 499}).json()
        invoices = client.get("/admin/invoices", headers=admin_h).json()
        self.assertEqual(len(invoices), 1)
        paid = client.post(f"/admin/invoices/{invoices[0]['id']}/mark-paid",
                           headers=admin_h).json()
        self.assertEqual(paid["status"], "paid")
        overview = client.get("/admin/overview", headers=admin_h).json()
        self.assertEqual(overview["mrr"], 499)
        # Tenant sees own contracts/subscriptions only.
        own_h = {"X-API-Key": company["api_key"]}
        self.assertEqual(len(client.get("/contracts", headers=own_h).json()), 1)
        self.assertEqual(
            len(client.get("/subscriptions", headers=own_h).json()), 1)
        self.assertEqual(sub["status"], "active")


if __name__ == "__main__":
    unittest.main()
