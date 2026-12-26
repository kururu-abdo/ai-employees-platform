"""Local load smoke test for the chat runtime (no network, no LLM).

Usage: .venv/bin/python scripts/load_smoke.py [--requests 200] [--workers 20]
Seeds a throwaway DB, fires concurrent grounded chat requests, and reports
latency percentiles + throughput. Numbers are LOCAL smoke numbers only —
see docs/PERFORMANCE.md for interpretation and limits.
"""
import argparse
import os
import statistics
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--workers", type=int, default=20)
    args = parser.parse_args()

    from app.runtime import chat
    from app.seed import seed
    from app.store import Store

    db = os.path.join(tempfile.mkdtemp(), "load.db")
    csv_path = os.path.join(os.path.dirname(__file__), "..", "data",
                            "listings.csv")
    tenant, _connector, employee = seed(db, csv_path)
    store = Store(db)
    emp = store.get_employee(tenant["id"], employee["id"])

    latencies, errors = [], []
    lock = threading.Lock()
    per_worker = max(1, args.requests // args.workers)

    def worker(n):
        for i in range(per_worker):
            started = time.perf_counter()
            try:
                result = chat(store, tenant["id"], emp, "شقة في الرياض",
                              contact=str(n),
                              idempotency_key=f"load-{n}-{i}")
                assert result["citations"], "expected grounded citations"
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(repr(exc))
            with lock:
                latencies.append((time.perf_counter() - started) * 1000)

    threads = [threading.Thread(target=worker, args=(n,))
               for n in range(args.workers)]
    started = time.perf_counter()
    [t.start() for t in threads]
    [t.join() for t in threads]
    elapsed = time.perf_counter() - started

    latencies.sort()
    def pct(p):
        return latencies[min(len(latencies) - 1, int(len(latencies) * p))]
    print(f"requests={len(latencies)} workers={args.workers} "
          f"errors={len(errors)} elapsed={elapsed:.2f}s "
          f"throughput={len(latencies) / elapsed:.1f} req/s")
    print(f"latency ms: p50={pct(0.50):.2f} p95={pct(0.95):.2f} "
          f"p99={pct(0.99):.2f} mean={statistics.mean(latencies):.2f} "
          f"max={latencies[-1]:.2f}")
    if errors:
        print("first errors:", errors[:3])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
