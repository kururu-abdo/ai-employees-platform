"""Seed demo: real-estate tenant, CSV listings, Arabic customer-service employee.
Run: python -m app.seed   (prints tenant API key + employee id once)"""
import os

from .store import Store

MAPPING = {"entity": "property", "fields": {
    "id": "listing_id", "title": "name_ar", "price": "price_sar",
    "city": "city_name", "rooms": "bedrooms", "description": "details"}}


def seed(db_path=None, csv_path="data/listings.csv"):
    store = Store(db_path or os.environ.get("PLATFORM_DB", "platform.db"))
    tenant = store.create_tenant("مكتب الأفق العقاري (demo)")
    connector = store.create_connector(tenant["id"], {
        "name": "قائمة العقارات", "type": "csv",
        "config": {"path": csv_path}, "mapping": MAPPING})
    employee = store.create_employee(tenant["id"], {
        "name": "سارة — خدمة العملاء", "role": "customer_service",
        "instructions": "أنت موظفة خدمة عملاء لمكتب عقاري. أجيبي فقط من بيانات "
                        "العقارات المتاحة، واذكري رقم العقار، وصعّدي ما لا تعرفينه.",
        "channels": ["web", "whatsapp"],
        "allowed_tools": ["search_records", "create_lead"],
        "allow_writes": True, "connector_id": connector["id"]})
    return tenant, connector, employee


if __name__ == "__main__":
    t, c, e = seed()
    print(f"tenant_id={t['id']}\napi_key={t['api_key']}")
    print(f"connector_id={c['id']}\nemployee_id={e['id']}")
