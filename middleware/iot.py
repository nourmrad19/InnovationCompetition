"""Station messages -> district frames.

Each AquaLeak station (and the inlet flow meter) reports on its own. Huawei Cloud IoTDA
forwards every property report to POST /iot/iotda (IoTDA "data forwarding" rule, HTTP push).
This module turns those messages into one 30-minute frame per district, which the AI needs.

Device naming convention (set as node_id when registering devices in IoTDA):
  AQ-<network node>   pressure station, property  pressure_m  (or pressure_bar)
  AQ-INLET            district inlet meter, property flow_m3h
"""
from __future__ import annotations

from datetime import datetime, timezone

from middleware.cache import cache
from middleware.settings import settings

SLOT_S = 1800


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


def add_reading(reading: dict, stations: list[str], district: str | None = None) -> dict | None:
    """Store one station reading in its slot; return the full frame once complete."""
    district = district or settings.district
    slot = slot_of(reading["ts"])
    key = f"slot:{district}:{slot.isoformat()}"
    frame = cache.get(key, {"pressures": {}, "flow_m3h": None})
    if frame.get("sent"):                 # slot already analysed: these are new readings (replay, resend)
        frame = {"pressures": {}, "flow_m3h": None}
    dev = reading["device"].replace("AQ-", "")
    if dev.upper() == "INLET":
        frame["flow_m3h"] = float(reading["flow_m3h"])
    else:
        p = reading.get("pressure_m")
        if p is None and "pressure_bar" in reading:
            p = float(reading["pressure_bar"]) * 10.197
        frame["pressures"][dev] = float(p)
    _status(reading)
    cache.set(key, frame)
    if frame["flow_m3h"] is not None and all(s in frame["pressures"] for s in stations):
        cache.set(key, {**frame, "sent": True})
        return {"district": district, "ts": slot, "pressures": frame["pressures"], "flow_m3h": frame["flow_m3h"]}
    return None


TELEMETRY = ("pressure_m", "pressure_min_bar", "pressure_max_bar", "pressure_sd_bar", "max_drop_bar_s",
             "flow_m3h", "vibration", "battery_v", "rssi_dbm", "temp_c", "msg_type")
HISTORY = 336           # readings kept per device (7 days at 30 min) - enough to cover an event from its start


def _status(r: dict) -> None:
    """Latest telemetry of each device + a short history (cache: memory or DCS for Redis)."""
    props = {k: r[k] for k in TELEMETRY if k in r}
    st = cache.get("stations", {})
    st[r["device"]] = {**st.get(r["device"], {}), "last_seen": r["ts"], "source": "iotda", **props}
    cache.set("stations", st)
    key = f"telemetry:{r['device']}"
    hist = cache.get(key, [])
    if hist and str(hist[-1]["ts"]) > str(r["ts"]):      # clock went back (new replay): restart the history
        hist = []
    hist.append({"ts": r["ts"], **props})
    cache.set(key, hist[-HISTORY:])


def touch(pressures: dict, ts: datetime, source: str = "api") -> None:
    """Whole frames posted to /api/readings: mark each station as seen (no health data)."""
    st = cache.get("stations", {})
    for n in pressures:
        dev = f"AQ-{n}"
        st[dev] = {**st.get(dev, {}), "last_seen": ts, "source": source}
    cache.set("stations", st)
