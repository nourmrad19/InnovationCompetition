"""Demo: drive a team to the leak, as if the technician's phone sent its GPS.

    python -m middleware.drive 1                      # work order 1, about 1 minute of driving
    python -m middleware.drive 1 --seconds 120 --url http://localhost:8000

Real teams do not need this: the technician opens the mission link on the phone (/tech/<id>?t=...).
"""
from __future__ import annotations

import argparse
import math
import time

import httpx


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("work_order", type=int)
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--seconds", type=float, default=60, help="duration of the drive")
    args = ap.parse_args()
    c = httpx.Client(base_url=args.url, timeout=60)
    m = c.get(f"/api/missions/{args.work_order}").json()
    if m["work_order"]["status"] == "done":
        raise SystemExit(f"Mission {args.work_order} is already finished. Use the number shown in the mission window.")
    tok = m["tech_url"].split("t=", 1)[1]
    route = c.get(f"/api/missions/{args.work_order}/route").json()
    # start at the team's base, then follow the pipes (the streets above them) to the leak
    pts = [{"lat": m["team"]["base_lat"], "lon": m["team"]["base_lon"]}, *route]
    steps = []
    for a, b in zip(pts, pts[1:]):                       # one point every ~25 m
        d = math.hypot((b["lat"] - a["lat"]) * 111_000, (b["lon"] - a["lon"]) * 90_000)
        n = max(1, int(d // 25))
        steps += [{"lat": a["lat"] + (b["lat"] - a["lat"]) * i / n, "lon": a["lon"] + (b["lon"] - a["lon"]) * i / n} for i in range(n)]
    steps.append(pts[-1])
    pause = args.seconds / max(len(steps), 1)
    print(f"{m['team']['name']} -> node {m['leak']['node']}: {len(steps)} GPS points over {args.seconds:.0f} s")
    for p in steps:
        r = c.post(f"/api/missions/{args.work_order}/position", json={**p, "accuracy": 8, "t": tok}).json()
        print(f"  {r['status']:9s} {r['distance_m']:>6} m to the leak", end="\r")
        if r["status"] == "on_site":
            break
        time.sleep(pause)
    print(f"\n{r['status']} - now click 'Mission terminée' on the dashboard (or on the technician page)")


if __name__ == "__main__":
    main()
