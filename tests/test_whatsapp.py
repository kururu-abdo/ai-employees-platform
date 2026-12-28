import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.seed import MAPPING
from app.whatsapp import build_template_payload, verify_signature

PHONE_ID = "1234567890"
WA_ID = "966500000001"
APP_SECRET = "test-app-secret"


def webhook_payload(text="عندكم شقة في الرياض؟", msg_id="wamid.1",
                    phone_id=PHONE_ID, wa_id=WA_ID):
    return {"object": "whatsapp_business_account", "entry": [{
        "id": "WABA1", "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "966500000000",
                         "phone_number_id": phone_id},
            "contacts": [{"profile": {"name": "عميل"}, "wa_id": wa_id}],
            "messages": [{"from": wa_id, "id": msg_id, "timestamp": "1",
                          "type": "text", "text": {"body": text}}],
        }}]}]}


class FakeSender:
    def __init__(self):
        self.sent = []  # (channel, payload)

    def send(self, channel, payload):
        self.sent.append((channel, payload))
        return {"messages": [{"id": "wamid.out"}]}


class WhatsAppApiTest(unittest.TestCase):
    def setUp(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi not installed")
        os.environ["ALLOW_UNAUTHENTICATED_BOOTSTRAP"] = "1"  # dev bootstrap in tests
        os.environ["PLATFORM_DB"] = os.path.join(tempfile.mkdtemp(), "wa.db")
        os.environ["ADMIN_API_KEY"] = "integration-test"
        os.environ["WHATSAPP_APP_SECRET"] = APP_SECRET
        import importlib
        import app.main as main
        importlib.reload(main)
        self.main = main
        self.client = TestClient(main.app)
        self.sender = FakeSender()
        main.whatsapp_sender = self.sender

        t = self.client.post("/tenants", json={"name": "demo"}).json()
        self.h = {"X-API-Key": t["api_key"]}
        csv_path = os.path.join(os.path.dirname(__file__), "..",
                                "data", "listings.csv")
        conn = self.client.post("/connectors", headers={**self.h, "X-Admin-Key": "integration-test"}, json={
            "name": "c", "type": "csv", "config": {"path": csv_path},
            "mapping": MAPPING}).json()
        emp = self.client.post("/employees", headers=self.h, json={
            "name": "سارة", "connector_id": conn["id"],
            "channels": ["whatsapp"],
            "allowed_tools": ["search_records", "create_lead"],
            "allow_writes": True}).json()
        self.emp = emp
        ch = self.client.post("/channels", headers={**self.h, "X-Admin-Key": "integration-test"}, json={
            "name": "رقم المكتب", "phone_number_id": PHONE_ID,
            "waba_id": "WABA1", "verify_token": "verify-me",
            "access_token_env": "WHATSAPP_ACCESS_TOKEN",
            "employee_id": emp["id"], "template_name": "welcome_back"})
        self.assertEqual(ch.status_code, 201, ch.text)
        self.channel = ch.json()

    def post_webhook(self, payload, sign=True):
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if sign:
            sig = hmac.new(APP_SECRET.encode(), body,
                           hashlib.sha256).hexdigest()
            headers["X-Hub-Signature-256"] = f"sha256={sig}"
        return self.client.post("/webhooks/whatsapp", content=body,
                                headers=headers)

    def test_webhook_verify_ok_and_fail(self):
        ok = self.client.get("/webhooks/whatsapp", params={
            "hub.mode": "subscribe", "hub.verify_token": "verify-me",
            "hub.challenge": "CH123"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.text, "CH123")
        bad = self.client.get("/webhooks/whatsapp", params={
            "hub.mode": "subscribe", "hub.verify_token": "wrong",
            "hub.challenge": "CH123"})
        self.assertEqual(bad.status_code, 403)

    def test_signature_valid_and_invalid(self):
        self.assertTrue(verify_signature(
            APP_SECRET, b"{}", "sha256=" + hmac.new(
                APP_SECRET.encode(), b"{}", hashlib.sha256).hexdigest()))
        self.assertFalse(verify_signature(APP_SECRET, b"{}", "sha256=deadbeef"))
        r = self.post_webhook(webhook_payload(), sign=False)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.sender.sent, [])

    def test_inbound_text_grounded_reply(self):
        r = self.post_webhook(webhook_payload())
        self.assertEqual(r.status_code, 200)
        result = r.json()["results"][0]
        self.assertEqual(result["status"], "replied")
        self.assertIn("P-101", result["citations"])
        self.assertEqual(len(self.sender.sent), 1)
        channel, payload = self.sender.sent[0]
        self.assertEqual(channel["phone_number_id"], PHONE_ID)
        self.assertEqual(payload["to"], WA_ID)
        self.assertEqual(payload["type"], "text")
        self.assertIn("[P-101]", payload["text"]["body"])

    def test_dedupe_same_webhook_twice_one_reply(self):
        self.post_webhook(webhook_payload())
        r2 = self.post_webhook(webhook_payload())
        self.assertEqual(r2.json()["results"][0]["status"], "duplicate")
        self.assertEqual(len(self.sender.sent), 1)

    def test_unknown_phone_number_id_ignored(self):
        r = self.post_webhook(webhook_payload(phone_id="999999"))
        self.assertEqual(r.json()["results"][0]["status"], "unknown_channel")
        self.assertEqual(self.sender.sent, [])

    def test_statuses_ignored(self):
        payload = webhook_payload()
        value = payload["entry"][0]["changes"][0]["value"]
        value["statuses"] = [{"id": "wamid.1", "status": "delivered"}]
        del value["messages"]
        r = self.post_webhook(payload)
        self.assertEqual(r.json()["results"], [])
        self.assertEqual(self.sender.sent, [])

    def test_channel_tenant_isolation(self):
        other = self.client.post("/tenants", json={"name": "other"}).json()
        oh = {"X-API-Key": other["api_key"]}
        self.assertEqual(self.client.get("/channels", headers=oh).json(), [])
        self.assertEqual(self.client.get(
            f"/channels/{self.channel['id']}", headers=oh).status_code, 404)
        # cannot claim the same phone_number_id or use our employee
        r = self.client.post("/channels", headers={**oh, "X-Admin-Key": "integration-test"}, json={
            "phone_number_id": PHONE_ID, "verify_token": "x",
            "access_token_env": "T", "employee_id": self.emp["id"]})
        self.assertEqual(r.status_code, 422)

    def test_escalation_stops_replies_until_resume(self):
        r = self.post_webhook(webhook_payload(
            text="عندكم قصر في المريخ؟", msg_id="wamid.esc"))
        result = r.json()["results"][0]
        self.assertTrue(result["escalated"])
        conv_id = result["conversation_id"]
        sent_after_escalation = len(self.sender.sent)  # escalation reply sent

        r2 = self.post_webhook(webhook_payload(msg_id="wamid.after"))
        self.assertEqual(r2.json()["results"][0]["status"], "held_for_human")
        self.assertEqual(len(self.sender.sent), sent_after_escalation)

        convs = self.client.get("/conversations", headers=self.h).json()
        self.assertTrue(convs[0]["needs_human"])
        resumed = self.client.post(
            f"/conversations/{conv_id}/resume", headers=self.h)
        self.assertEqual(resumed.status_code, 200)
        self.assertFalse(resumed.json()["needs_human"])

        r3 = self.post_webhook(webhook_payload(msg_id="wamid.resumed"))
        self.assertEqual(r3.json()["results"][0]["status"], "replied")

    def test_booking_lead_via_whatsapp(self):
        r = self.post_webhook(webhook_payload(
            text="عايز احجز معاينة لشقة الرياض", msg_id="wamid.book"))
        self.assertEqual(r.json()["results"][0]["status"], "replied")
        leads = self.client.get("/leads", headers=self.h).json()
        self.assertEqual(leads[0]["contact"], WA_ID)

    def test_template_payload_shape_and_send(self):
        payload = build_template_payload(WA_ID, "welcome_back", "ar", ["سارة"])
        self.assertEqual(payload["type"], "template")
        self.assertEqual(payload["template"]["name"], "welcome_back")
        self.assertEqual(payload["template"]["language"], {"code": "ar"})
        self.assertEqual(
            payload["template"]["components"][0]["parameters"],
            [{"type": "text", "text": "سارة"}])

        r = self.client.post(
            f"/channels/{self.channel['id']}/send-template", headers=self.h,
            json={"to": WA_ID, "parameters": ["سارة"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.sender.sent[-1][1]["type"], "template")


if __name__ == "__main__":
    unittest.main()
