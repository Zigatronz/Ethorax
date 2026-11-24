from __future__ import annotations

import os
import threading
import time

try:
    import redis as redis_lib
except ImportError:
    redis_lib = None


class RedisCacheService:
    """
    Redis cache-aside service supporting real Redis via REDIS_URL (redis-py),
    with a thread-safe, API-compatible in-memory fallback (TTL expiration,
    MGET/MSET pipelining, and Sorted Sets / ZSET) when Redis is unavailable.
    """

    def __init__(self, redis_url=None):
        self._lock = threading.RLock()
        # key -> (value_str, expires_at | None)
        self._strings = {}
        # key -> (dict[member, score], expires_at | None)
        self._zsets = {}

        self._hits = 0
        self._misses = 0
        self._total_ops = 0
        self._total_latency_ms = 0.0

        self._redis_url = (redis_url or os.environ.get("REDIS_URL") or "").strip()
        self._redis_url_configured = bool(self._redis_url)
        self._client = None
        self._mode = "memory-fallback"

        if self._redis_url and redis_lib is None:
            try:
                from core.dependencies import notify_missing_dependency

                notify_missing_dependency("redis", "MediaForge Studio Redis Cache")
            except Exception as dep_exc:
                _ = dep_exc

        if self._redis_url and redis_lib is not None:
            try:
                client = redis_lib.Redis.from_url(
                    self._redis_url,
                    decode_responses=True,
                    socket_connect_timeout=1.0,
                    socket_timeout=1.0,
                )
                client.ping()
                self._client = client
                self._mode = "redis"
            except Exception:
                self._client = None
                self._mode = "memory-fallback"

    def _record_metric(self, duration_ms, hit=None):
        with self._lock:
            self._total_ops += 1
            self._total_latency_ms += duration_ms
            if hit is True:
                self._hits += 1
            elif hit is False:
                self._misses += 1

    def _prune_expired_unlocked(self, key):
        now = time.time()
        entry = self._strings.get(key)
        if entry is not None:
            _, expires_at = entry
            if expires_at is not None and now > expires_at:
                del self._strings[key]

        zentry = self._zsets.get(key)
        if zentry is not None:
            _, expires_at = zentry
            if expires_at is not None and now > expires_at:
                del self._zsets[key]

    def get(self, key):
        t0 = time.perf_counter()
        if self._mode == "redis" and self._client is not None:
            try:
                val = self._client.get(key)
                self._record_metric((time.perf_counter() - t0) * 1000.0, hit=(val is not None))
                return val
            except Exception:
                self._mode = "memory-fallback"

        with self._lock:
            self._prune_expired_unlocked(key)
            entry = self._strings.get(key)
            val = entry[0] if entry is not None else None
        self._record_metric((time.perf_counter() - t0) * 1000.0, hit=(val is not None))
        return val

    def set(self, key, value, ttl_seconds=None):
        t0 = time.perf_counter()
        if self._mode == "redis" and self._client is not None:
            try:
                if ttl_seconds and ttl_seconds > 0:
                    self._client.set(key, value, ex=int(ttl_seconds))
                else:
                    self._client.set(key, value)
                self._record_metric((time.perf_counter() - t0) * 1000.0)
                return
            except Exception:
                self._mode = "memory-fallback"

        expires_at = time.time() + ttl_seconds if ttl_seconds and ttl_seconds > 0 else None
        with self._lock:
            self._strings[key] = (value, expires_at)
        self._record_metric((time.perf_counter() - t0) * 1000.0)

    def mget(self, keys):
        if not keys:
            return []
        t0 = time.perf_counter()

        if self._mode == "redis" and self._client is not None:
            try:
                values = self._client.mget(keys)
                dt = (time.perf_counter() - t0) * 1000.0
                with self._lock:
                    for v in values:
                        if v is not None:
                            self._hits += 1
                        else:
                            self._misses += 1
                    self._total_ops += 1
                    self._total_latency_ms += dt
                return values
            except Exception:
                self._mode = "memory-fallback"

        results = []
        with self._lock:
            for k in keys:
                self._prune_expired_unlocked(k)
                entry = self._strings.get(k)
                if entry is not None:
                    self._hits += 1
                    results.append(entry[0])
                else:
                    self._misses += 1
                    results.append(None)
            self._total_ops += 1
            self._total_latency_ms += (time.perf_counter() - t0) * 1000.0
        return results

    def mset_with_ttl(self, entries):
        """
        entries: list of (key, value, ttl_seconds)
        """
        if not entries:
            return
        t0 = time.perf_counter()

        if self._mode == "redis" and self._client is not None:
            try:
                pipe = self._client.pipeline()
                for key, value, ttl_seconds in entries:
                    if ttl_seconds and ttl_seconds > 0:
                        pipe.set(key, value, ex=int(ttl_seconds))
                    else:
                        pipe.set(key, value)
                pipe.execute()
                self._record_metric((time.perf_counter() - t0) * 1000.0)
                return
            except Exception:
                self._mode = "memory-fallback"

        now = time.time()
        with self._lock:
            for key, value, ttl_seconds in entries:
                expires_at = now + ttl_seconds if ttl_seconds and ttl_seconds > 0 else None
                self._strings[key] = (value, expires_at)
        self._record_metric((time.perf_counter() - t0) * 1000.0)

    def delete(self, *keys):
        if not keys:
            return 0
        t0 = time.perf_counter()

        if self._mode == "redis" and self._client is not None:
            try:
                deleted = self._client.delete(*keys)
                self._record_metric((time.perf_counter() - t0) * 1000.0)
                return deleted
            except Exception:
                self._mode = "memory-fallback"

        deleted = 0
        with self._lock:
            for k in keys:
                if k in self._strings:
                    del self._strings[k]
                    deleted += 1
                if k in self._zsets:
                    del self._zsets[k]
                    deleted += 1
        self._record_metric((time.perf_counter() - t0) * 1000.0)
        return deleted

    def zreplace_all(self, key, member_score_map, ttl_seconds=None):
        t0 = time.perf_counter()
        if self._mode == "redis" and self._client is not None:
            try:
                pipe = self._client.pipeline()
                pipe.delete(key)
                if member_score_map:
                    pipe.zadd(key, member_score_map)
                    if ttl_seconds and ttl_seconds > 0:
                        pipe.expire(key, int(ttl_seconds))
                pipe.execute()
                self._record_metric((time.perf_counter() - t0) * 1000.0)
                return
            except Exception:
                self._mode = "memory-fallback"

        expires_at = time.time() + ttl_seconds if ttl_seconds and ttl_seconds > 0 else None
        with self._lock:
            self._zsets[key] = (dict(member_score_map), expires_at)
        self._record_metric((time.perf_counter() - t0) * 1000.0)

    def zadd_batch(self, key, member_score_map):
        if not member_score_map:
            return
        t0 = time.perf_counter()
        if self._mode == "redis" and self._client is not None:
            try:
                self._client.zadd(key, member_score_map)
                self._record_metric((time.perf_counter() - t0) * 1000.0)
                return
            except Exception:
                self._mode = "memory-fallback"

        with self._lock:
            self._prune_expired_unlocked(key)
            zentry = self._zsets.get(key)
            if zentry is None:
                self._zsets[key] = (dict(member_score_map), None)
            else:
                zentry[0].update(member_score_map)
        self._record_metric((time.perf_counter() - t0) * 1000.0)

    def zrevrange(self, key, start, stop):
        t0 = time.perf_counter()
        if self._mode == "redis" and self._client is not None:
            try:
                if not self._client.exists(key):
                    self._record_metric((time.perf_counter() - t0) * 1000.0, hit=False)
                    return None
                members = self._client.zrevrange(key, start, stop)
                self._record_metric((time.perf_counter() - t0) * 1000.0, hit=True)
                return members
            except Exception:
                self._mode = "memory-fallback"

        with self._lock:
            self._prune_expired_unlocked(key)
            zentry = self._zsets.get(key)
            if zentry is None:
                self._record_metric((time.perf_counter() - t0) * 1000.0, hit=False)
                return None

            sorted_members = [
                m for m, _ in sorted(zentry[0].items(), key=lambda kv: (-kv[1], kv[0]))
            ]
            if stop < 0:
                end_idx = len(sorted_members) + stop + 1
            else:
                end_idx = stop + 1
            sliced = sorted_members[start:end_idx]

        self._record_metric((time.perf_counter() - t0) * 1000.0, hit=True)
        return sliced

    def zcard(self, key):
        if self._mode == "redis" and self._client is not None:
            try:
                return int(self._client.zcard(key))
            except Exception:
                self._mode = "memory-fallback"

        with self._lock:
            self._prune_expired_unlocked(key)
            zentry = self._zsets.get(key)
            return len(zentry[0]) if zentry is not None else 0

    def zrem(self, key, *members):
        if not members:
            return 0
        t0 = time.perf_counter()
        if self._mode == "redis" and self._client is not None:
            try:
                removed = int(self._client.zrem(key, *members))
                self._record_metric((time.perf_counter() - t0) * 1000.0)
                return removed
            except Exception:
                self._mode = "memory-fallback"

        removed = 0
        with self._lock:
            self._prune_expired_unlocked(key)
            zentry = self._zsets.get(key)
            if zentry is not None:
                for m in members:
                    if m in zentry[0]:
                        del zentry[0][m]
                        removed += 1
        self._record_metric((time.perf_counter() - t0) * 1000.0)
        return removed

    def flush_all(self):
        if self._mode == "redis" and self._client is not None:
            try:
                self._client.flushdb()
            except Exception as exc:
                _ = exc
        with self._lock:
            self._strings.clear()
            self._zsets.clear()

    def get_telemetry(self):
        now = time.time()
        with self._lock:
            for k in list(self._strings.keys()):
                self._prune_expired_unlocked(k)
            for k in list(self._zsets.keys()):
                self._prune_expired_unlocked(k)

            total_lookups = self._hits + self._misses
            hit_rate = round((self._hits / total_lookups) * 100.0, 1) if total_lookups > 0 else 0.0
            avg_latency = round(self._total_latency_ms / self._total_ops, 3) if self._total_ops > 0 else 0.0

            if self._mode == "redis" and self._client is not None:
                try:
                    keys = self._client.keys("*")
                    sample_keys = []
                    zset_count = 0
                    for k in keys[:14]:
                        ktype = self._client.type(k)
                        ttl = self._client.ttl(k)
                        if ktype == "zset":
                            zset_count += 1
                        sample_keys.append({
                            "key": k,
                            "type": "zset" if ktype == "zset" else "string",
                            "ttlSeconds": ttl if ttl >= 0 else None,
                            "sizeBytes": len(k.encode("utf-8")) + 128,
                        })
                    return {
                        "mode": "redis",
                        "connected": True,
                        "redisUrlConfigured": self._redis_url_configured,
                        "hits": self._hits,
                        "misses": self._misses,
                        "hitRatePercent": hit_rate,
                        "totalOps": self._total_ops,
                        "avgLatencyMs": avg_latency,
                        "keyCount": len(keys),
                        "zsetCount": zset_count,
                        "estimatedMemoryBytes": sum(s["sizeBytes"] for s in sample_keys),
                        "sampleKeys": sample_keys,
                    }
                except Exception:
                    self._mode = "memory-fallback"

            est_bytes = 0
            sample_keys = []
            for k, (val, exp) in self._strings.items():
                sz = len(k.encode("utf-8")) + len(val.encode("utf-8"))
                est_bytes += sz
                if len(sample_keys) < 14:
                    sample_keys.append({
                        "key": k,
                        "type": "string",
                        "ttlSeconds": max(0, round(exp - now)) if exp is not None else None,
                        "sizeBytes": sz,
                    })

            for k, (members, exp) in self._zsets.items():
                sz = len(k.encode("utf-8")) + sum(len(m.encode("utf-8")) + 8 for m in members.keys())
                est_bytes += sz
                if len(sample_keys) < 14:
                    sample_keys.append({
                        "key": k,
                        "type": "zset",
                        "ttlSeconds": max(0, round(exp - now)) if exp is not None else None,
                        "sizeBytes": sz,
                    })

            return {
                "mode": "memory-fallback",
                "connected": True,
                "redisUrlConfigured": self._redis_url_configured,
                "hits": self._hits,
                "misses": self._misses,
                "hitRatePercent": hit_rate,
                "totalOps": self._total_ops,
                "avgLatencyMs": avg_latency,
                "keyCount": len(self._strings) + len(self._zsets),
                "zsetCount": len(self._zsets),
                "estimatedMemoryBytes": est_bytes,
                "sampleKeys": sample_keys,
            }
