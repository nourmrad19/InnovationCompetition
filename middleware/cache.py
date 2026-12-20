"""Hot data for the dashboard (latest values, station status). In-memory locally,
DCS for Redis on Huawei Cloud - set REDIS_URL. Same interface either way."""
from __future__ import annotations

import json
from typing import Any

from middleware.settings import settings


class MemoryCache:
    def __init__(self):
        self._d: dict[str, str] = {}

    def set(self, key: str, value: Any) -> None:
        self._d[key] = json.dumps(value, default=str)

    def get(self, key: str, default: Any = None) -> Any:
        v = self._d.get(key)
        return json.loads(v) if v is not None else default


class RedisCache(MemoryCache):
    def __init__(self, url: str):
        import redis  # pip install redis (only needed on the cloud)
        self._r = redis.Redis.from_url(url, decode_responses=True)

    def set(self, key, value):
        self._r.set(key, json.dumps(value, default=str))

    def get(self, key, default=None):
        v = self._r.get(key)
        return json.loads(v) if v is not None else default


cache = RedisCache(settings.redis_url) if settings.redis_url else MemoryCache()
