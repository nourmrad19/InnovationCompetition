"""Live events for the dashboard (new alert, escalation) -> Server-Sent Events at /api/stream.

Events are kept in the shared cache: in memory locally, **DCS for Redis** on Huawei Cloud.
With Redis every API instance (several ECS or CCE pods behind ELB) sees the same events, so a
dashboard connected to any instance hears the siren.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

from middleware.cache import cache

KEEP = 100
_lock = threading.Lock()


def publish(kind: str, payload: dict) -> dict:
    with _lock:
        seq = int(cache.get("events:seq", 0)) + 1
        ev = {"seq": seq, "type": kind, "at": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds"),
              **payload}
        events = cache.get("events", [])
        events.append(ev)
        cache.set("events", events[-KEEP:])
        cache.set("events:seq", seq)
        return ev


def last_seq() -> int:
    return int(cache.get("events:seq", 0))


def since(seq: int) -> list[dict]:
    return [e for e in cache.get("events", []) if e["seq"] > seq]
