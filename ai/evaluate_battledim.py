"""Test on the BattLeDIM SCADA data (L-Town, 2018 and 2019), replayed through the live monitor.

    python -m dataset.fetch && python -m ai.evaluate_battledim

2018 was used to choose the alarm levels. 2019 is the test year. The first blind 2019 run is kept in
battledim_first_run.json; the slow-drift check was added after it, so quote that file for a strict test result. The two years are played
as one stream, as a real system would see them. Rules (same idea as the competition):
  found         a new leak alert is raised while the leak runs and one of its 3 candidates is
                within 300 m (along the pipes) of the leaking pipe
                (two leaks close together: the one that grew most in the last 4 weeks)
  false alarm   a new leak alert that points at no running leak
  duplicate     a new leak alert for a leak that already had one
Writes ai/artifacts/ltown/battledim_metrics.json.
"""
from __future__ import annotations

import json
import time

import numpy as np
import pandas as pd

from ai.ltown import ARTIFACTS, LTownMonitor, LTownPipeline
from dataset import battledim
from dataset.config import LEAK_CLASSES

NEAR_M = 300


def stream() -> battledim.Year:
    a, b = battledim.load(2018), battledim.load(2019)
    leaks = pd.concat([a.leaks, b.leaks]).fillna(0.0)
    return battledim.Year(a.ts.append(b.ts), np.vstack([a.P, b.P]), np.vstack([a.F, b.F]), leaks)


def replay(pipe: LTownPipeline, y: battledim.Year, **params) -> list[dict]:
    """All events; each one as the operator saw it last, plus the class at the start."""
    mon, events = LTownMonitor(pipe, **params), []
    for t in range(len(y.P)):
        ev = mon.push(y.P[t], *y.F[t])
        if ev is None:
            continue
        ev.pop("features", None)
        if not events or events[-1]["start_step"] != ev["start_step"]:
            events.append({**ev, "first_cls": ev["cls"], "was_leak": False})
        events[-1].update(ev)
        events[-1]["was_leak"] |= ev.get("kind") == "new" and ev.get("cls") in LEAK_CLASSES
    return events


def judge(events: list[dict], y: battledim.Year, dist: dict) -> tuple[dict, list[dict]]:
    """Compare events with the true leaks."""
    flow = {p: y.leaks[p].to_numpy() for p in y.leaks}
    span = {p: (int(np.argmax(v > 0)), len(v) - int(np.argmax(v[::-1] > 0))) for p, v in flow.items()}
    found, rows = {}, []
    for e in events:
        s = e["start_step"]
        row = {"time": str(y.ts[s])[:16], "step": s, "cls": e.get("cls"), "first_cls": e.get("first_cls"),
               "kind": e.get("kind"), "slow_drift": e.get("slow_drift", False), "reason": e.get("reason"), "result": ""}
        if e["candidates"]:
            row["node"], row["est_size_m3h"] = e["candidates"][0]["node"], e["candidates"][0]["est_size_m3h"]
        running = [p for p, (a, b) in span.items() if a - 2 <= s < b]
        ended = [p for p, (a, b) in span.items() if -4 <= s - b < 96]
        if e.get("kind") == "new" and e.get("cls") in LEAK_CLASSES:
            d = sorted((min(dist[p][c["node"]] for c in e["candidates"]), p) for p in running)
            near = [x for x in d if x[0] <= NEAR_M]
            # two leaks can lie close together: the alarm belongs to the one that grew most in the last 4 weeks
            grown = {p: flow[p][s] - (flow[p][s - 28 * 48] if s >= 28 * 48 else 0) for _, p in near}
            near.sort(key=lambda x: -grown[x[1]])
            if near and near[0][1] not in found:
                m, p = near[0]
                found[p] = {"step": s, "distance_m": round(m), "first_m": round(dist[p][e["candidates"][0]["node"]]),
                            "delay_h": round((s - span[p][0]) / 2, 1), "size_m3h": round(float(flow[p].max()), 1),
                            "est_size_m3h": row["est_size_m3h"], "cls": e["cls"],
                            "flow_at_alarm": round(float(flow[p][s]), 1)}
                row["result"] = f"found {p}"
            else:
                row["result"] = f"duplicate {near[0][1]}" if near else "false alarm"
                if not near and d:
                    row["nearest"] = f"{d[0][1]} at {d[0][0]:.0f} m"
        elif e.get("kind") == "repair":
            row["result"] = f"repair {ended[0]}" if ended else "false repair"
        rows.append(row)
    return {"found": found, "span": span}, rows


def summary(res: dict, rows: list[dict], y: battledim.Year, a: int, b: int) -> dict:
    """Numbers for steps a..b-1; a leak belongs to the period in which it starts."""
    span, found = res["span"], res["found"]
    mine = [p for p, (s, _) in span.items() if a <= s < b]
    hit = [found[p] for p in mine if p in found]
    r = [x for x in rows if a <= x["step"] < b]
    n = lambda k: sum(x["result"].startswith(k) for x in r)
    fixed = [p for p, (_, e) in span.items() if a <= e < b and e < len(y.ts) - 1]
    peak = {p: float(y.leaks[p].max()) for p in mine}
    return {"leaks": len(mine), "found": len(hit), "detection_rate": round(len(hit) / max(len(mine), 1), 3),
            "by_size_m3h": {f"{lo}-{hi}": {"n": len(k), "found": sum(p in found for p in k)} for lo, hi in [(0, 8), (8, 15), (15, 40)]
                            if (k := [p for p in mine if lo <= peak[p] < hi])},
            "false_alarms": n("false alarm"), "duplicates": n("duplicate"),
            "false_alarms_per_month": round(n("false alarm") / ((b - a) / 48 / 30.4), 2),
            "median_delay_h": float(np.median([h["delay_h"] for h in hit])) if hit else None,
            "median_first_m": float(np.median([h["first_m"] for h in hit])) if hit else None,
            "median_top3_m": float(np.median([h["distance_m"] for h in hit])) if hit else None,
            "median_size_error": round(float(np.median([abs(h["est_size_m3h"] / h["size_m3h"] - 1) for h in hit])), 2) if hit else None,
            "repairs": len(fixed), "repairs_recognised": n("repair"), "false_repairs": n("false repair"),
            "missed": {p: round(peak[p], 1) for p in mine if p not in found}}


def main() -> None:
    t0 = time.time()
    pipe, y = LTownPipeline.load(), stream()
    G = battledim.graph()
    dist = {p: battledim.distance_to_pipe(G, p) for p in y.leaks}
    res, rows = judge(replay(pipe, y), y, dist)
    half = int(np.argmax(y.ts.year == 2019))
    out = {"2018": summary(res, rows, y, 0, half), "2019": summary(res, rows, y, half, len(y.ts)),
           "starts": {p: str(y.ts[a]) for p, (a, _) in res["span"].items()}, "found": res["found"], "events": rows, "seconds": round(time.time() - t0)}
    (ARTIFACTS / "battledim_metrics.json").write_text(json.dumps(out, indent=1))
    for k in ("2018", "2019"):
        print(k, json.dumps(out[k]))


if __name__ == "__main__":
    main()
