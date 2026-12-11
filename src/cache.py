"""Small in-memory cache with a time-to-live (TTL).

It also shares one in-flight request between callers, so two users searching
the same stock at the same moment trigger only one API call. The JS version
relied on a shared promise; here a per-key lock plus a re-check does the same
job for threaded Flask workers.
"""

import threading
import time

_store = {}
_locks = {}
_guard = threading.Lock()


def _lock_for(key):
    with _guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


def _fresh(entry, ttl_ms):
    return entry is not None and (time.time() - entry["at"]) * 1000 < ttl_ms


def cached(key, ttl_ms, loader):
    """Return (value, from_cache). `loader` is a zero-argument callable."""
    entry = _store.get(key)
    if _fresh(entry, ttl_ms):
        return entry["value"], True

    lock = _lock_for(key)
    with lock:
        # Another thread may have filled the cache while we waited for the lock.
        entry = _store.get(key)
        if _fresh(entry, ttl_ms):
            return entry["value"], True

        value = loader()
        _store[key] = {"value": value, "at": time.time()}
        return value, False


def clear_cache():
    _store.clear()