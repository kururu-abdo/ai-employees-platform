"""Run once per release with a direct PostgreSQL schema-owner connection."""
import os

from app.store import Store


def main():
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith(("postgres://", "postgresql://")):
        raise SystemExit("A PostgreSQL DATABASE_URL is required")
    os.environ["DB_AUTO_MIGRATE"] = "1"
    os.environ.pop("DATABASE_REPLICA_URLS", None)
    os.environ.pop("REDIS_URL", None)
    db = Store()
    try:
        db.ping()
        print("PostgreSQL schema initialized")
    finally:
        db.close()


if __name__ == "__main__":
    main()
