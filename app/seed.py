"""Seed demo: real-estate tenant, CSV listings, Arabic customer-service employee.
Run: python -m app.seed   (prints tenant API key + employee id once)"""
import os

from .store import Store

MAPPING = {"entity": "property", "fields": {
    "id": "listing_id", "title": "name_ar", "price": "price_sar",
    "city": "city_name", "rooms": "bedrooms", "description": "details"}}


def seed(db_path=None, csv_path="data/listings.csv"):
    store = Store(db_path) if db_path else Store()  # env: DATABASE_URL or SQLite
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
        "allow_writes": True, "connector_id": connector["id"],
        "tasks": [
            {"title": "الرد على استفسارات العقارات",
             "description": "الإجابة من بيانات العقارات فقط مع ذكر رقم العقار",
             "trigger_note": "عند كل رسالة واردة", "enabled": True},
            {"title": "حجز المعاينات",
             "description": "تسجيل طلب معاينة كعميل محتمل عند طلب العميل",
             "trigger_note": "عند طلب حجز صريح", "enabled": True},
            {"title": "متابعة العملاء المحتملين",
             "description": "رسالة متابعة بعد يوم من الحجز",
             "trigger_note": "يومياً", "enabled": False},
        ]})
    store.create_contract(tenant["id"], {
        "employee_id": employee["id"], "job_title": "موظفة خدمة عملاء",
        "role": "customer_service", "monthly_price": 499, "currency": "SAR",
        "status": "active", "terms": "عقد تجريبي — رد وحجز معاينات"})
    store.create_subscription(tenant["id"], {
        "plan_name": "الأساسية", "monthly_price": 499, "currency": "SAR",
        "status": "active"})
    return tenant, connector, employee


if __name__ == "__main__":
    t, c, e = seed()
    print(f"tenant_id={t['id']}\napi_key={t['api_key']}")
    print(f"connector_id={c['id']}\nemployee_id={e['id']}")
