"""Write synthetic data only to the isolated CI Postgres and Redis services."""
import os
from concurrent.futures import ThreadPoolExecutor

from app import accounts
from app.store import Store


def main():
    if (os.environ.get("CI_DISPOSABLE_DB") != "yes"
            or not os.environ["DATABASE_URL"].endswith("/platform_ci")
            or os.environ.get("DB_AUTO_MIGRATE") != "0"
            or not os.environ.get("REDIS_URL")):
        raise SystemExit("Requires explicit disposable platform_ci database and Redis")
    a, b = Store(), Store()
    try:
        assert a.dialect == "postgres" and a.shared.backend == "redis" and a.shared.ping()
        tenant = a.create_tenant("CI company")
        tid = tenant["id"]
        emp = a.create_employee(tid, {"name": "CI", "allowed_tools": ["rag", "create_lead"],
                                     "allow_writes": True})
        eid = emp["id"]
        token = a.web_link(tid, eid, "enable")["token"]
        assert b.guest_employee(token)["id"] == eid
        a.web_policy(tid, eid, {"login_required": True, "topics": "service"})
        assert b.web_policy(tid, eid)["login_required"]
        realm = "customer:" + tid
        email, password = "customer@example.org", "ci-only-credentials"
        assert accounts.enroll(a, realm, tid, email, password)
        session = accounts.login(b, realm, email, password, token)
        customer = accounts.resolve(a, session, realm, token)
        assert customer["tenant_id"] == tid
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = set(pool.map(lambda i: (a if i % 2 else b).submit_request(
                emp, customer, "service", "ci"), range(12)))
        assert len(ids) == len(b.my_requests(emp, customer)) == 1
        assert a.shared.claim("ci:" + tid) and not b.shared.claim("ci:" + tid)
        accounts.logout(b, session)
        assert not accounts.resolve(a, session, realm, token)
        b.web_link(tid, eid, "disable")
        assert a.guest_employee(token) is None
        print("Shared state, sessions, channel and concurrent order checks passed.")
    finally:
        a.close()
        b.close()


if __name__ == "__main__":
    main()
