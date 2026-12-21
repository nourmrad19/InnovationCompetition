"""Station messages -> district frames.

Each AquaLeak station (and each meter) reports on its own, typically every minute. Huawei Cloud
IoTDA forwards every property report to POST /iot/iotda (IoTDA "data forwarding" rule, HTTP push).
This module averages the reports of each 30-minute slot into ONE frame per district for the AI.

A slot is closed by the first report of a later slot. So:
  * many reports per slot give one frame, not many;
  * a silent station does not stop the others: it is listed in frame["missing"];
  * reports for a slot that is already closed are ignored.

Device naming convention (set as node_id when registering devices in IoTDA):
  AQ-<node>       pressure station, property  pressure_m  (or pressure_bar)
  AQ-p227, AQ-p235, AQ-PUMP_1   inlet and pump meters, property flow_m3h
  AQ-T1           tank level, property level_m
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from dataset.config import LTOWN_INLETS, LTOWN_METERS, LTOWN_PUMP, LTOWN_TANK
from middleware.cache import cache
from middleware.settings import settings

METERS = LTOWN_METERS
NEW_RUN = timedelta(days=1)
_lock = threading.Lock()          # the API handles requests in parallel threads


def parse_iotda(msg: dict) -> list[dict]:
    """Extract readings from an IoTDA forwarded message (device.property / report)."""
    data = msg.get("notify_data", msg)
    header = data.get("header", {})
    device = header.get("node_id") or header.get("device_id", "")
    out = []
    for svc in data.get("body", {}).get("services", []):
        props = svc.get("properties", {})
        ts = _parse_time(svc.get("event_time") or msg.get("event_time"))
        out.append({"device": device, "ts": ts, **props})
    return out


def _parse_time(s: str | None) -> datetime:
    if not s:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return datetime.fromisoformat(s.replace("Z", ""))


def slot_of(ts: datetime) -> datetime:
    ts = ts.replace(tzinfo=None)
    return ts.replace(minute=ts.minute // 30 * 30, second=0, microsecond=0)


def _value(dev: str, r: dict) -> float | None:
    """The measurement that matters for this device, in metres or m3/h."""
    if dev == LTOWN_TANK and "level_m" in r:
        return float(r["level_m"])
    if dev in METERS:
        return float(r["flow_m3h"]) if r.get("flow_m3h") is not None else None
    if r.get("pressure_m") is not None:
        return float(r["pressure_m"])
    return float(r["pressure_bar"]) * 10.197 if r.get("pressure_bar") is not None else None


def add_reading(reading: dict, stations: list[str], district: str | None = None) -> dict | None:
    """Add one report to its slot. Returns the frame of the previous slot when this report closes it."""
    district = district or settings.district
    dev = reading["device"].removeprefix("AQ-")
    _status(reading)
    value = _value(dev, reading)
    if value is None or (dev not in stations and dev not in METERS):
        return None
    slot, key = slot_of(reading["ts"]).isoformat(), f"slot:{district}"
    with _lock:
        cur = cache.get(key)
        done = None
        if cur and slot < cur["slot"]:
            if datetime.fromisoformat(cur["slot"]) - datetime.fromisoformat(slot) < NEW_RUN:
                return None                               # too late: that slot is closed
            cur = None                                    # a new replay starts again at an earlier date
        if cur and slot > cur["slot"]:
            done, cur = cur, None
        cur = cur or {"slot": slot, "values": {}}
        s, n = cur["values"].get(dev, (0.0, 0))
        cur["values"][dev] = (s + value, n + 1)
        cache.set(key, cur)
    return _frame(done, stations, district) if done else None


def _frame(slot: dict, stations: list[str], district: str) -> dict:
    mean = {d: s / n for d, (s, n) in slot["values"].items()}
    frame = {"district": district, "ts": datetime.fromisoformat(slot["slot"]),
             "pressures": {s: mean[s] for s in stations if s in mean},
             "missing": [d for d in [*stations, *METERS] if d not in mean]}
    inlets = [mean.get(d) for d in LTOWN_INLETS]
    return frame | {"flow_m3h": None if None in inlets else sum(inlets),     # the two inlets = total inflow
                    "pump_m3h": mean.get(LTOWN_PUMP), "tank_m": mean.get(LTOWN_TANK)}


TELEMETRY = ("pressure_m", "pressure_min_bar", "pressure_max_bar", "pressure_sd_bar", "max_drop_bar_s",
             "flow_m3h", "level_m", "vibration", "battery_v", "rssi_dbm", "temp_c", "msg_type")
HISTORY = 336           # half-hours kept per device (7 days) - enough to cover an event from its start


def _status(r: dict) -> None:
    """Latest telemetry of each device + a short history (cache: memory or DCS for Redis).
    The history has one entry per half-hour with the strongest drop and vibration, whatever the report rate."""
    props = {k: r[k] for k in TELEMETRY if k in r}
    with _lock:
        st = cache.get("stations", {})
        st[r["device"]] = {**st.get(r["device"], {}), "last_seen": r["ts"], "source": "iotda", **props}
        cache.set("stations", st)
        key = f"telemetry:{r['device']}"
        hist = cache.get(key, [])
        when = lambda h: datetime.fromisoformat(str(h["ts"]).replace(" ", "T"))
        if hist and when(hist[-1]) > r["ts"]:                # clock went back (new replay): restart the history
            hist = []
        new = {"ts": r["ts"], **props}
        if hist and slot_of(when(hist[-1])) == slot_of(r["ts"]):
            old = hist.pop()
            for k, worst in (("max_drop_bar_s", min), ("pressure_min_bar", min), ("pressure_max_bar", max), ("vibration", max)):
                if old.get(k) is not None and new.get(k) is not None:
                    new[k] = worst(old[k], new[k])
        hist.append(new)
        cache.set(key, hist[-HISTORY:])


def touch(pressures: dict, ts: datetime, source: str = "api") -> None:
    """Whole frames posted to /api/readings: mark each station as seen (no health data)."""
    with _lock:
        st = cache.get("stations", {})
        for n in pressures:
            dev = f"AQ-{n}"
            st[dev] = {**st.get(dev, {}), "last_seen": ts, "source": source}
        cache.set("stations", st)
