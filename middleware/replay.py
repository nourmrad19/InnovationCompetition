"""Play a simulated week into the API, as if stations were installed (demo + tests).

    python -m middleware.replay --cls burst --url http://localhost:8000          # whole frames
    python -m middleware.replay --cls burst --url http://localhost:8000 --iotda  # per-device IoTDA messages
    python -m middleware.replay --cls burst --speed 0                            # in-process, no server

--cls: normal | burst | growing_leak | background_leak | unusual_consumption |
       operational_change | sensor_fault
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta

import numpy as np

from dataset import simulate
from dataset.config import TIMESTEP_S
from dataset.measure import measure


def _proximity(wn, lab: dict, sensors: list[str]) -> dict[str, float]:
    """1 at the leak, fading with pipe distance: how strongly each station 'hears' it."""
    if not lab.get("node"):
        return {n: 0.0 for n in sensors}
    import networkx as nx
    G = nx.Graph()
    for _, pp in wn.pipes():
        G.add_edge(pp.start_node_name, pp.end_node_name, length=float(pp.length))
    d = nx.single_source_dijkstra_path_length(G, lab["node"], weight="length")
    return {n: float(np.exp(-d.get(n, 1e9) / 700.0)) for n in sensors}


def telemetry(p_row, p_prev, t: int, lab: dict, prox: dict, sensors: list[str], rng) -> dict:
    """Station-side statistics the ESP32 firmware reports besides the mean pressure
    (min/max/sd, fastest drop, vibration, battery, signal, temperature)."""
    leak = lab["cls"] in ("burst", "growing_leak", "background_leak") and lab.get("onset") is not None and t >= lab["onset"]
    size = (lab.get("size_m3h") or 0) / 300.0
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
                  "battery_v": round(4.05 - 0.0006 * t - 0.03 * (i % 3), 3), "rssi_dbm": -96 - 3 * i,
                  "temp_c": round(19 + 4 * np.sin(2 * np.pi * (t % 48) / 48) + rng.normal(0, 0.3), 1),
                  "msg_type": "event" if drop < -0.5 else "normal"}
    return out


def frames(cls: str, seed: int, sensor_idx: list[int], sensors: list[str], start: datetime):
    rng = np.random.default_rng(seed)
    wn, lab = simulate.build(rng, None if cls == "normal" else cls)
    P, F = simulate._run(wn)
    p, f, _ = measure(P, F, sensor_idx, lab, np.random.default_rng(seed + 1))
    prox = _proximity(wn, lab, sensors)
    trng = np.random.default_rng(seed + 2)
    for t in range(len(p)):
        yield lab, {"district": "D1", "ts": (start + timedelta(seconds=t * TIMESTEP_S)).isoformat(),
                    "pressures": {n: round(float(v), 3) for n, v in zip(sensors, p[t])},
                    "flow_m3h": round(float(f[t]), 2),
                    "telemetry": telemetry(p[t], p[t - 1] if t else p[t], t, lab, prox, sensors, trng)}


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
    out.append(msg("AQ-INLET", {"flow_m3h": frame["flow_m3h"]}))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cls", default="burst")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--url", default="", help="API base URL; empty = in-process")
    ap.add_argument("--iotda", action="store_true", help="send per-device IoTDA messages")
    ap.add_argument("--speed", type=float, default=0.0, help="seconds between frames")
    args = ap.parse_args()

    from ai.pipeline import LeakPipeline
    pipe = LeakPipeline.load()
    start = datetime(2027, 1, 11)
    if args.url:
        import httpx
        client = httpx.Client(base_url=args.url, timeout=30)
        post = lambda path, body: client.post(path, json=body).json()
    else:
        from fastapi.testclient import TestClient
        from middleware.app import app
        client = TestClient(app)
        post = lambda path, body: client.post(path, json=body).json()

    lab = None
    for lab, fr in frames(args.cls, args.seed, pipe.sensor_idx, pipe.sensors, start):
        if args.iotda:
            for m in iotda_messages(fr):
                r = post("/iot/iotda", m)
            r = (r.get("frames") or [{}])[0]
        else:
            r = post("/api/readings", fr)
        if r.get("alert"):
            a = r["alert"]
            print(f"{fr['ts']}  ALERT #{a['id']} {a['cls']} ({a['priority']}, {a['confidence']:.0%})")
        if args.speed:
            time.sleep(args.speed)
    print("scenario truth:", json.dumps({k: lab[k] for k in ("cls", "onset", "node", "size_m3h")}),
          "onset time:", (start + timedelta(seconds=(lab["onset"] or 0) * TIMESTEP_S)).isoformat())


if __name__ == "__main__":
    main()
