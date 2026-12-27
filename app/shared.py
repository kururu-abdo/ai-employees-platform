"""Shared state for scale-out: rate limits, config cache, webhook dedupe.

Default is in-process memory (single replica / local dev). Set REDIS_URL and
every app replica shares one Redis: rate-limit counters, employee/connector
config cache, connector-cache invalidation version, and message dedupe claims
become fleet-wide instead of per-process. redis-py is optional and lazy.
All methods fail soft in callers: a Redis outage degrades to local behaviour,
never to wrong answers.
"""
import json
import os
import threading
import time


class InMemorySharedStore:
    backend = "memory"

    def __init__(self):
        self._data = {}
        self._lock = threading.Lock()
        self._buckets = {}

    def ping(self):
        return True

    def get_json(self, key):
        with self._lock:
            hit = self._data.get(key)
            if hit and (hit[1] is None or time.monotonic() < hit[1]):
                return json.loads(hit[0])
            self._data.pop(key, None)
            return None

    def set_json(self, key, value, ttl=5.0):
        with self._lock:
            self._data[key] = (json.dumps(value),
                               time.monotonic() + ttl if ttl else None)

    def delete_prefix(self, prefix):
        with self._lock:
            for key in [k for k in self._data if k.startswith(prefix)]:
                del self._data[key]

    def claim(self, key, ttl=86400):
        """True for the first caller fleet-wide, False on redelivery."""
        with self._lock:
            hit = self._data.get(key)
            if hit and (hit[1] is None or time.monotonic() < hit[1]):
                return False
            self._data[key] = ("1", time.monotonic() + ttl)
            return True

    def allow(self, key, per_minute):
        """Token bucket (same semantics the single-process limiter had)."""
        now = time.monotonic()
        with self._lock:
            tokens, updated = self._buckets.get(key, (float(per_minute), now))
            tokens = min(float(per_minute),
                         tokens + (now - updated) * per_minute / 60.0)
            if tokens < 1:
                self._buckets[key] = (tokens, now)
                return False
            self._buckets[key] = (tokens - 1, now)
            if len(self._buckets) > 10000:
                self._buckets = {k: v for k, v in self._buckets.items()
                                 if now - v[1] < 120}
            return True

    def bump_version(self, key):
        with self._lock:
            current = self._data.get(key)
            version = (int(current[0]) + 1) if current else 1
            self._data[key] = (str(version), None)
            return version

    def version(self, key):
        with self._lock:
            hit = self._data.get(key)
            return int(hit[0]) if hit else 0


class RedisSharedStore:
    backend = "redis"

    def __init__(self, client):
        self.client = client

    @classmethod
    def from_url(cls, url):
        try:
            import redis
        except ImportError as e:
            raise RuntimeError(
                "REDIS_URL is set but redis-py is not installed; "
                "pip install redis") from e
        return cls(redis.Redis.from_url(url, decode_responses=True,
                                        socket_timeout=2))

    def ping(self):
        return bool(self.client.ping())

    def get_json(self, key):
        raw = self.client.get(key)
        return json.loads(raw) if raw is not None else None

    def set_json(self, key, value, ttl=5.0):
        self.client.set(key, json.dumps(value),
                        ex=int(ttl) if ttl else None)

    def delete_prefix(self, prefix):
        keys = list(self.client.scan_iter(match=prefix + "*", count=200))
        if keys:
            self.client.delete(*keys)

    def claim(self, key, ttl=86400):
        return bool(self.client.set(key, "1", nx=True, ex=int(ttl)))

    def allow(self, key, per_minute):
        """Fixed-window counter per minute (atomic INCR + EXPIRE)."""
        window = int(time.time() // 60)
        redis_key = f"ratelimit:{key}:{window}"
        count = self.client.incr(redis_key)
        if count == 1:
            self.client.expire(redis_key, 70)
        return count <= per_minute

    def bump_version(self, key):
        return int(self.client.incr(key))

    def version(self, key):
        raw = self.client.get(key)
        return int(raw) if raw is not None else 0


_shared = None
_shared_lock = threading.Lock()


def get_shared_store():
    """Process-wide shared store from REDIS_URL (memory when unset)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            url = os.environ.get("REDIS_URL")
            _shared = RedisSharedStore.from_url(url) if url \
                else InMemorySharedStore()
        return _shared


def set_shared_store(store):
    """Test hook / explicit wiring."""
    global _shared
    with _shared_lock:
        _shared = store
    return store
