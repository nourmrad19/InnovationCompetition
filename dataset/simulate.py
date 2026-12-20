"""Generate labelled leak scenarios with WNTR/EPANET on the Hanoi network.

    python -m dataset.simulate                 # default: 400 normal + 250 per event class
    python -m dataset.simulate --per-class 20  # quick run for tests

Outputs (dataset/data/, git-ignored):
  scenarios.npz   P[s, t, node] true pressures (m), F[s, t] inlet flow (m3/h)
  scenarios.json  one label record per scenario (class, onset step, leak node, size ...)
  sensitivity.npz pressure change at every node for a 100 m3/h leak at every node

The simulator stores *true* hydraulics. Sensor noise and sensor faults are measurement
effects, added later by dataset.measure.measure() for whatever sensor set is installed.
"""
from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

import numpy as np
import wntr

from dataset.config import (CLASSES, DATA_DIR, INLET_LINK, NETWORK_INP, REFERENCE_DAYS,
                            SIM_DAYS, STEPS_PER_DAY, TIMESTEP_S)

M3H = 1 / 3600.0  # m3/h -> m3/s
T = SIM_DAYS * STEPS_PER_DAY

# Typical residential daily profile (hourly multipliers), interpolated to 30 min.
_HOURLY = [.55, .5, .45, .45, .5, .7, 1.1, 1.45, 1.4, 1.2, 1.1, 1.05,
           1.1, 1.05, 1.0, .95, 1.0, 1.15, 1.3, 1.4, 1.3, 1.1, .85, .65]


def diurnal() -> np.ndarray:
    x = np.arange(STEPS_PER_DAY) * 24 / STEPS_PER_DAY
    prof = np.interp(x, np.arange(25), _HOURLY + _HOURLY[:1])
    return prof / prof.mean()


def load_network() -> wntr.network.WaterNetworkModel:
    wn = wntr.network.WaterNetworkModel(str(NETWORK_INP))
    o = wn.options.time
    o.hydraulic_timestep = o.pattern_timestep = o.report_timestep = TIMESTEP_S
    o.duration = (T - 1) * TIMESTEP_S
    return wn


def junction_names(wn) -> list[str]:
    return list(wn.junction_name_list)


def _run(wn) -> tuple[np.ndarray, np.ndarray]:
    with tempfile.TemporaryDirectory() as tmp:
        res = wntr.sim.EpanetSimulator(wn).run_sim(file_prefix=str(Path(tmp) / "run"))
    p = res.node["pressure"][wn.junction_name_list].to_numpy(np.float32)
    f = res.link["flowrate"][INLET_LINK].to_numpy(np.float32) * 3600.0
    return p, f


def build(rng: np.random.Generator, cls: str | None):
    """Build one scenario network. Returns (wn, label dict)."""
    wn = load_network()
    names = junction_names(wn)
    day = diurnal()
    level = rng.uniform(0.85, 1.10)                       # season / district demand level
    # day-to-day demand level drifts smoothly (no artificial jump at midnight)
    week = np.ones(SIM_DAYS + 1) + rng.normal(0, 0.03, SIM_DAYS + 1)
    drift = np.interp(np.arange(T) / STEPS_PER_DAY, np.arange(SIM_DAYS + 1), week)
    mult = np.tile(day, SIM_DAYS) * drift * level
    label = {"cls": cls or "normal", "onset": None, "node": None, "size_m3h": None, "detail": {}}

    onset = int(rng.integers(REFERENCE_DAYS * STEPS_PER_DAY + 4, (SIM_DAYS - 2) * STEPS_PER_DAY))
    t = np.arange(T)
    cluster = []
    if cls == "unusual_consumption":
        centre = names[rng.integers(len(names))]
        # nearest junctions by coordinates = one neighbourhood
        c = np.array(wn.get_node(centre).coordinates)
        d = [np.linalg.norm(np.array(wn.get_node(n).coordinates) - c) for n in names]
        cluster = [names[i] for i in np.argsort(d)[: rng.integers(3, 8)]]
        dur = int(rng.integers(6, 17))                    # 3 to 8 hours
        factor = rng.uniform(1.4, 2.2)
        label["detail"] = {"nodes": cluster, "duration_steps": dur, "factor": round(float(factor), 2)}

    for n in names:
        j = wn.get_node(n)
        base = j.demand_timeseries_list[0].base_value
        pat = mult * rng.normal(1.0, 0.05) * rng.normal(1.0, 0.03, T)
        if n in cluster:
            pat = pat.copy()
            pat[onset:onset + label["detail"]["duration_steps"]] *= label["detail"]["factor"]
        wn.add_pattern(f"p{n}", np.clip(pat, 0, None).tolist())
        j.demand_timeseries_list[0].base_value = base
        j.demand_timeseries_list[0].pattern_name = f"p{n}"

    if cls in ("burst", "growing_leak", "background_leak"):
        node = names[rng.integers(len(names))]
        if cls == "burst":
            size = rng.uniform(80, 600)
            shape = (t >= onset).astype(float)
        elif cls == "growing_leak":
            size = rng.uniform(80, 500)
            ramp = int(rng.integers(STEPS_PER_DAY // 2, 3 * STEPS_PER_DAY))
            shape = np.clip((t - onset) / ramp, 0, 1)
            label["detail"] = {"ramp_steps": ramp}
        else:
            size = rng.uniform(25, 90)
            shape = (t >= onset).astype(float)
        wn.add_pattern("leak", shape.tolist())
        wn.get_node(node).add_demand(size * M3H, "leak")
        label.update(node=node, size_m3h=round(float(size), 1))

    if cls == "operational_change":
        res = wn.get_node(wn.reservoir_name_list[0])
        delta = float(rng.choice([-1, 1]) * rng.uniform(3, 10))
        dur = int(rng.integers(4, 3 * STEPS_PER_DAY))
        hp = np.ones(T)
        hp[onset:onset + dur] = (res.base_head + delta) / res.base_head
        wn.add_pattern("head", hp.tolist())
        res.head_pattern_name = "head"
        label["detail"] = {"head_change_m": round(delta, 2), "duration_steps": dur}

    if cls == "sensor_fault":
        # applied at measurement time to an installed sensor; here we only draw its parameters
        label["detail"] = {"fault": str(rng.choice(["stuck", "drift", "dead", "spikes"])),
                           "slot": int(rng.integers(0, 1000)),
                           "drift_m_per_day": round(float(rng.uniform(1.5, 5) * rng.choice([-1, 1])), 2)}

    if cls is not None:
        label["onset"] = onset
    return wn, label


def sensitivity(size_m3h: float = 100.0) -> dict:
    """Mean pressure change at every node for a constant leak at every node (one day)."""
    names = junction_names(load_network())
    rng = np.random.default_rng(0)

    def one_day(leak_node=None):
        wn = load_network()
        wn.options.time.duration = (STEPS_PER_DAY - 1) * TIMESTEP_S
        if leak_node:
            wn.add_pattern("one", [1.0])
            wn.get_node(leak_node).add_demand(size_m3h * M3H, "one")
        day = diurnal()
        wn.add_pattern("day", day.tolist())
        for n in names:
            wn.get_node(n).demand_timeseries_list[0].pattern_name = "day"
        return _run(wn)

    p0, f0 = one_day()
    S = np.zeros((len(names), len(names)), np.float32)
    for i, n in enumerate(names):
        p, _ = one_day(n)
        S[i] = (p - p0).mean(axis=0)
    coords = np.array([load_network().get_node(n).coordinates for n in names], np.float32)
    return {"S": S, "nodes": np.array(names), "coords": coords, "size_m3h": size_m3h, "base_p": p0.mean(0)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--normal", type=int, default=400)
    ap.add_argument("--per-class", type=int, default=250)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", type=Path, default=DATA_DIR)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(args.seed)

    t0 = time.time()
    sens = sensitivity()
    np.savez_compressed(args.out / "sensitivity.npz", **sens)
    print(f"sensitivity matrix {sens['S'].shape} in {time.time() - t0:.1f}s")

    plan = [None] * args.normal + [c for c in CLASSES for _ in range(args.per_class)]
    P, F, labels = [], [], []
    for i, cls in enumerate(plan):
        wn, lab = build(rng, cls)
        p, f = _run(wn)
        P.append(p), F.append(f)
        lab["id"] = i
        labels.append(lab)
        if (i + 1) % 200 == 0:
            print(f"  {i + 1}/{len(plan)} scenarios ({time.time() - t0:.0f}s)")
    np.savez_compressed(args.out / "scenarios.npz", P=np.stack(P), F=np.stack(F),
                        nodes=np.array(junction_names(load_network())))
    (args.out / "scenarios.json").write_text(json.dumps(labels))
    P = np.stack(P)
    print(f"saved {len(plan)} scenarios, pressure range {P.min():.1f}..{P.max():.1f} m, "
          f"{time.time() - t0:.0f}s total")


if __name__ == "__main__":
    main()
