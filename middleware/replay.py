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


def frames(cls: str, seed: int, sensor_idx: list[int], sensors: list[str], start: datetime):
    rng = np.random.default_rng(seed)
    wn, lab = simulate.build(rng, None if cls == "normal" else cls)
    P, F = simulate._run(wn)
    p, f, _ = measure(P, F, sensor_idx, lab, np.random.default_rng(seed + 1))
    for t in range(len(p)):
        yield lab, {"district": "D1", "ts": (start + timedelta(seconds=t * TIMESTEP_S)).isoformat(),
                    "pressures": {n: round(float(v), 3) for n, v in zip(sensors, p[t])},
                    "flow_m3h": round(float(f[t]), 2)}


def iotda_messages(frame: dict) -> list[dict]:
    """Split one frame into the messages IoTDA would forward (one per device)."""
    ev = datetime.fromisoformat(frame["ts"]).strftime("%Y%m%dT%H%M%SZ")
    def msg(node_id, props):
        return {"resource": "device.property", "event": "report", "event_time": ev,
                "notify_data": {"header": {"node_id": node_id, "device_id": f"aqualeak_{node_id}",
                                           "product_id": "aqualeak_station"},
                                "body": {"services": [{"service_id": "Hydraulics", "properties": props,
                                                       "event_time": ev}]}}}
    out = [msg(f"AQ-{n}", {"pressure_m": v, "battery_v": 3.9, "rssi_dbm": -105}) for n, v in frame["pressures"].items()]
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
