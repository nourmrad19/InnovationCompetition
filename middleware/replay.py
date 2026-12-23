"""Play three simulated weeks (or recorded BattLeDIM days) into the API, as if stations were installed (demo + tests).

    python -m middleware.replay --cls burst --url http://localhost:8000          # whole frames
    python -m middleware.replay --cls burst --url http://localhost:8000 --iotda  # per-device IoTDA messages
    python -m middleware.replay --cls burst --speed 0                            # in-process, no server
    python -m middleware.replay --scada 2019-01-05 --days 40                     # recorded BattLeDIM data

--cls: normal | burst | growing_leak | background_leak | unusual_consumption |
       operational_change | sensor_fault
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta

import numpy as np

from dataset.config import LTOWN_INLETS, LTOWN_PRESSURE, LTOWN_PUMP, LTOWN_TANK, TIMESTEP_S


def _proximity(wn, lab: dict, sensors: list[str]) -> dict[str, float]:
    """1 at the leak, fading with pipe distance: how strongly each station 'hears' it."""
    if not lab.get("node"):
        return {n: 0.0 for n in sensors}
    import networkx as nx
    G = nx.Graph()
    for _, pp in wn.links():
        G.add_edge(pp.start_node_name, pp.end_node_name, length=float(getattr(pp, "length", 0) or 0))
    d = nx.single_source_dijkstra_path_length(G, lab["node"], weight="length")
    return {n: float(np.exp(-d.get(n, 1e9) / 700.0)) for n in sensors}


def telemetry(p_row, t: int, lab: dict, prox: dict, sensors: list[str], rng,
              big_leak: float = 25.0) -> dict:
    """Station-side statistics the ESP32 firmware reports besides the mean pressure
    (min/max/sd, fastest drop, vibration, battery, signal, temperature)."""
    leak = lab["cls"] in ("burst", "growing_leak", "background_leak") and lab.get("onset") is not None and t >= lab["onset"]
    size = (lab.get("size_m3h") or 0) / big_leak
    out = {}
    for i, n in enumerate(sensors):
        bar = float(p_row[i]) / 10.197
        sd = abs(rng.normal(0.012, 0.004))
        drop = -abs(rng.normal(0.02, 0.008))
        if lab["cls"] == "burst" and lab.get("onset") is not None and lab["onset"] <= t < lab["onset"] + 2:
            drop -= 1.8 * prox[n]                    # water-hammer wave of the burst
            sd += 0.15 * prox[n]
        vib = abs(rng.normal(0.05, 0.01)) + (0.6 * size * prox[n] if leak else 0.0)
        out[n] = {"pressure_min_bar": round(bar - 2 * sd + min(drop, 0) * 0.5, 3), "pressure_max_bar": round(bar + 2 * sd, 3),
                  "pressure_sd_bar": round(sd, 4), "max_drop_bar_s": round(drop, 3), "vibration": round(vib, 3),
                  "battery_v": round(4.05 - 0.0006 * min(t, 500) - 0.03 * (i % 3), 3), "rssi_dbm": -96 - 3 * (i % 6),
                  "temp_c": round(19 + 4 * np.sin(2 * np.pi * (t % 48) / 48) + rng.normal(0, 0.3), 1),
                  "msg_type": "event" if drop < -0.5 else "normal"}
    return out


def _ltown_frame(ts: datetime, x) -> dict:
    return {"district": "D1", "ts": ts.isoformat(), "pressures": {n: round(float(v), 3) for n, v in zip(LTOWN_PRESSURE, x)},
            "flow_m3h": round(float(x[33]), 2), "pump_m3h": round(float(x[34]), 2), "tank_m": round(float(x[35]), 3)}


def frames(cls: str, seed: int, start: datetime):
    """Three simulated weeks: 15 normal days, then the event."""
    from dataset import simulate_ltown as sim
    eng = sim.Engine()
    try:
        kw, lab = sim.build(np.random.default_rng(seed), eng, None if cls == "normal" else cls)
        x = sim.measure(eng.run(**kw), lab, np.random.default_rng(seed + 1))
    finally:
        eng.close()
    from middleware.service import get_service
    prox, trng = _proximity(get_service()._wn, lab, LTOWN_PRESSURE), np.random.default_rng(seed + 2)
    for t in range(len(x)):
        tel = telemetry(x[t, :33], t, lab, prox, LTOWN_PRESSURE, trng)
        yield lab, {**_ltown_frame(start + timedelta(seconds=t * TIMESTEP_S), x[t]), "telemetry": tel}


def scada_frames(start: datetime, days: int):
    """Recorded BattLeDIM data, exactly as the sensors reported it."""
    from dataset import battledim
    y = battledim.load(start.year)
    a = int(y.ts.searchsorted(start))
    for t in range(a, min(a + days * 48, len(y.ts))):
        yield None, _ltown_frame(y.ts[t].to_pydatetime(), np.concatenate([y.P[t], y.F[t]]))


def iotda_messages(frame: dict) -> list[dict]:
    """Split one frame into the messages IoTDA would forward (one per device)."""
    ev = datetime.fromisoformat(frame["ts"]).strftime("%Y%m%dT%H%M%SZ")
    def msg(node_id, props):
        return {"resource": "device.property", "event": "report", "event_time": ev,
                "notify_data": {"header": {"node_id": node_id, "device_id": f"aqualeak_{node_id}",
                                           "product_id": "aqualeak_station"},
                                "body": {"services": [{"service_id": "Hydraulics", "properties": props,
                                                       "event_time": ev}]}}}
    tel = frame.get("telemetry", {})
    out = [msg(f"AQ-{n}", {"pressure_m": v, **tel.get(n, {"battery_v": 3.9, "rssi_dbm": -105})})
           for n, v in frame["pressures"].items()]
    out += [msg(f"AQ-{m}", {"flow_m3h": frame["flow_m3h"] / 2}) for m in LTOWN_INLETS]
    out += [msg(f"AQ-{LTOWN_PUMP}", {"flow_m3h": frame["pump_m3h"]}), msg(f"AQ-{LTOWN_TANK}", {"level_m": frame["tank_m"]})]
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cls", default="burst")
    ap.add_argument("--seed", type=int, default=10)
    ap.add_argument("--url", default="", help="API base URL; empty = in-process")
    ap.add_argument("--iotda", action="store_true", help="send per-device IoTDA messages")
    ap.add_argument("--scada", metavar="YYYY-MM-DD", help="replay recorded data from this day (2018 or 2019)")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--speed", type=float, default=0.0, help="seconds between frames")
    args = ap.parse_args()

    start = datetime(2027, 1, 11)
    if args.url:
        import httpx
        client = httpx.Client(base_url=args.url, timeout=120)   # L-Town frames can take a while on a laptop
        post = lambda path, body: client.post(path, json=body).json()
    else:
        from fastapi.testclient import TestClient
        from middleware.app import app
        client = TestClient(app)
        post = lambda path, body: client.post(path, json=body).json()

    lab, shown = None, None
    source = (scada_frames(datetime.fromisoformat(args.scada), args.days) if args.scada else
              frames(args.cls, args.seed, start))
    for lab, fr in source:
        if args.iotda:                           # a frame is closed by the first message of the next slot
            got = [f for m in iotda_messages(fr) for f in post("/iot/iotda", m)["frames"]]
            r = got[0] if got else {}
        else:
            r = post("/api/readings", fr)
        if r.get("alert"):
            a = r["alert"]
            now = (a["id"], a["cls"], a["status"], a["details"].get("grown_at"))
            if now != shown:                     # print changes only
                shown = now
                c = (a["details"].get("candidates") or [{}])[0]
                where = f" near {c['node']}, ~{c['est_size_m3h']} m3/h" if c else ""
                grown = " (grew)" if a["details"].get("grown_at") else ""
                print(f"{fr['ts']}  ALERT #{a['id']} {a['cls']}{grown} ({a['priority']}, {a['confidence']:.0%}) {a['status']}{where}")
        if args.speed:
            time.sleep(args.speed)
    if lab:
        print("scenario truth:", json.dumps({k: lab[k] for k in ("cls", "onset", "node", "size_m3h")}),
              "onset time:", (start + timedelta(seconds=(lab["onset"] or 0) * TIMESTEP_S)).isoformat())


if __name__ == "__main__":
    main()
