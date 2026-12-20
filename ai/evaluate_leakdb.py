"""Independent test on the public LeakDB Hanoi benchmark (data never used for training).

    python -m dataset.fetch && python -m ai.evaluate_leakdb

Each LeakDB scenario is one year at 30 min. The live DistrictMonitor is replayed step by
step. The first 28 days are a commissioning period: the alarm threshold is calibrated on
the site itself (standard practice when a district is first equipped), then monitoring
starts. Writes ai/artifacts/leakdb_metrics.json.
"""
from __future__ import annotations

import json

import networkx as nx
import numpy as np

from ai.pipeline import ARTIFACTS, DistrictMonitor, LeakPipeline
from ai.train import pipe_graph
from dataset import leakdb
from dataset.config import STEPS_PER_DAY

COMMISSION_DAYS = 28


def evaluate_scenario(pipe: LeakPipeline, sid: int, G) -> dict:
    d = leakdb.load(sid, pipe.nodes)
    P, F, ts = d["P"][:, pipe.sensor_idx], d["F"], d["ts"]
    start = int((ts.iloc[0].hour * 60 + ts.iloc[0].minute) // 30)
    mon = DistrictMonitor(pipe, ref_days=7, start_step=start, threshold=1e9)
    calib, events, opened = [], [], {}
    n_comm = COMMISSION_DAYS * STEPS_PER_DAY
    for t in range(len(P)):
        ev = mon.push(P[t], F[t])
        if t < n_comm:
            calib.append(mon.last_score)
            if t == n_comm - 1:
                c = np.array(calib[8 * STEPS_PER_DAY:])
                mon.threshold = max(pipe.threshold, float(np.quantile(c, 0.999)) * 1.2)
            continue
        if ev and ev["start_step"] not in opened:
            opened[ev["start_step"]] = ev
        if ev and ev["start_step"] in opened and ev["step"] - ev["start_step"] == 7:
            opened[ev["start_step"]] = ev                         # keep the 4 h snapshot
    for s, ev in opened.items():
        events.append({"time": ts.iloc[s], "cls": ev.get("cls"), "cands": [c["node"] for c in ev.get("candidates", [])]})

    leaks = [l for l in d["leaks"] if l["start"] >= ts.iloc[n_comm]]
    res = {"scenario": sid, "leaks": [], "threshold": round(mon.threshold, 3)}
    used = set()
    for l in leaks:
        hits = [i for i, e in enumerate(events) if l["start"] <= e["time"] <= l["end"]]
        r = {"node": l["node"], "type": l["type"], "detected": bool(hits)}
        if hits:
            e = events[hits[0]]
            used.update(hits)
            r["delay_h"] = round((e["time"] - l["start"]).total_seconds() / 3600, 1)
            r["class"] = e["cls"]
            if e["cands"]:
                r["top3"] = l["node"] in e["cands"]
                r["dist_m"] = round(nx.shortest_path_length(G, e["cands"][0], l["node"], weight="length"))
        res["leaks"].append(r)
    in_leak = lambda e: any(l["start"] <= e["time"] <= l["end"] for l in d["leaks"])
    res["false_alarms"] = sum(1 for i, e in enumerate(events) if i not in used and not in_leak(e))
    res["monitored_days"] = round((len(P) - n_comm) / STEPS_PER_DAY, 1)
    return res


def main() -> None:
    pipe = LeakPipeline.load()
    G = pipe_graph()
    rows = []
    for sid in leakdb.available():
        r = evaluate_scenario(pipe, sid, G)
        rows.append(r)
        print(sid, r["leaks"], "false alarms:", r["false_alarms"])
    leaks = [l for r in rows for l in r["leaks"]]
    det = [l for l in leaks if l["detected"]]
    loc = [l for l in det if "top3" in l]
    days = sum(r["monitored_days"] for r in rows)
    summary = {
        "scenarios": len(rows), "leaks": len(leaks),
        "detection_rate": round(len(det) / max(len(leaks), 1), 3),
        "median_delay_h": float(np.median([l["delay_h"] for l in det])) if det else None,
        "false_alarms_per_day": round(sum(r["false_alarms"] for r in rows) / days, 4),
        "monitored_days": days,
        "localization_top3": round(float(np.mean([l["top3"] for l in loc])), 3) if loc else None,
        "median_pipe_distance_m": float(np.median([l["dist_m"] for l in loc])) if loc else None,
        "per_scenario": rows,
    }
    (ARTIFACTS / "leakdb_metrics.json").write_text(json.dumps(summary, indent=2, default=str))
    print(json.dumps({k: v for k, v in summary.items() if k != "per_scenario"}, indent=2))


if __name__ == "__main__":
    main()
