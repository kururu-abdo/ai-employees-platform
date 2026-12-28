#!/usr/bin/env python3
"""Migrate the platform DB from SQLite to Postgres.

Dry-run by default: reports per-table row counts and writes nothing.
  python scripts/migrate_sqlite_to_postgres.py --source platform.db \
      --target "$DATABASE_URL"            # dry run
  python scripts/migrate_sqlite_to_postgres.py --source platform.db \
      --target "$DATABASE_URL" --apply    # copy + verify counts

The target schema must already exist (start the app once against
DATABASE_URL, or apply the schema); rows are copied in FK order with
ON CONFLICT DO NOTHING so re-running is safe. Target may also be a
sqlite:// URL (used by tests). Never prints the target DSN.
"""
import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# FK-safe copy order (parents before children).
TABLES = ["tenants", "employees", "connectors", "channels", "employee_tasks", "employee_knowledge", "web_links",
          "contracts", "subscriptions", "invoices", "conversations",
          "conversation_messages", "processed_messages", "leads",
          "messages", "audit_log", "login_accounts", "web_policies", "customer_requests"]


def _connect(url):
    if url.startswith(("postgresql://", "postgres://")):
        import psycopg
        from psycopg.rows import dict_row
        return psycopg.connect(url, row_factory=dict_row), "postgres"
    path = url[len("sqlite:///"):] if url.startswith("sqlite:///") else url
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn, "sqlite"


def _columns(conn, dialect, table):
    if dialect == "postgres":
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name=%s", (table,)).fetchall()
        return [r["column_name"] for r in rows]
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _count(conn, table):
    row = conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()
    return row["n"] if isinstance(row, dict) else row[0]


def migrate(source_url, target_url, apply=False):
    source, _ = _connect(source_url)
    target, dialect = _connect(target_url)
    report = {}
    try:
        for table in TABLES:
            src_cols = _columns(source, "sqlite", table)
            if not src_cols:
                continue
            rows = [dict(r) for r in
                    source.execute(f"SELECT * FROM {table}").fetchall()]
            entry = {"source_rows": len(rows), "copied": 0}
            if apply and rows:
                tgt_cols = set(_columns(target, dialect, table))
                cols = [c for c in src_cols if c in tgt_cols]
                marks = ",".join(["%s" if dialect == "postgres" else "?"]
                                 * len(cols))
                verb = "INSERT OR IGNORE" if dialect == "sqlite" else "INSERT"
                suffix = "" if dialect == "sqlite" \
                    else " ON CONFLICT DO NOTHING"
                sql = (f"{verb} INTO {table} ({','.join(cols)}) "
                       f"VALUES ({marks}){suffix}")
                for row in rows:
                    cur = target.execute(sql, [row[c] for c in cols])
                    entry["copied"] += cur.rowcount if cur.rowcount > 0 else 0
            if apply:
                entry["target_rows"] = _count(target, table)
                entry["verified"] = entry["target_rows"] >= entry["source_rows"]
            report[table] = entry
        if apply:
            target.commit()
    except Exception:
        if apply:
            target.rollback()
        raise
    finally:
        source.close()
        target.close()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=os.environ.get(
        "PLATFORM_DB", "platform.db"))
    parser.add_argument("--target", default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--apply", action="store_true",
                        help="actually copy (default: dry run)")
    args = parser.parse_args()
    if not args.target:
        parser.error("--target or DATABASE_URL is required")
    report = migrate(args.source, args.target, apply=args.apply)
    mode = "APPLY" if args.apply else "DRY RUN (nothing written)"
    print(mode)
    ok = True
    for table, entry in report.items():
        line = f"  {table}: source={entry['source_rows']}"
        if args.apply:
            line += (f" copied={entry['copied']} "
                     f"target={entry['target_rows']} "
                     f"verified={entry['verified']}")
            ok = ok and entry["verified"]
        print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
