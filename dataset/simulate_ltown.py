"""Generate labelled L-Town scenarios with EPANET: normal operation and the six event classes.

    python -m dataset.simulate_ltown                              # 240 normal + 160 per class
    python -m dataset.simulate_ltown --normal 8 --per-class 4     # quick run

EPANET is driven step by step in memory (no result files), so a scenario takes seconds.
Every scenario gets its own pipe roughness and demand errors (+-10 %, the uncertainty stated by
the BattLeDIM organisers): models must not rely on a perfect network model.

Outputs (dataset/data/ltown/, git-ignored):
  scenarios.npz    X[s, t, 36] = 33 pressures (m), inlet flow, pump flow (m3/h), tank level (m)
  scenarios.json   labels
  slow.npz, .json  the same for 90-day scenarios with leaks that grow over 1-2 months
  sensitivity.npz  the same channels for a constant leak at each of the 782 nodes
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import shutil
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import networkx as nx
import numpy as np
import wntr
from wntr.epanet.toolkit import ENepanet

from dataset.config import (CLASSES, LTOWN_DATA, LTOWN_FLOW_NOISE_REL, LTOWN_INLETS, LTOWN_INP, LTOWN_PRESSURE,
                            LTOWN_PRESSURE_NOISE_M, LTOWN_PUMP, LTOWN_TANK, STEPS_PER_DAY, TIMESTEP_S)

DAYS = 21                 # 14+ normal days, then the event
SLOW_DAYS = 90            # slow-leak scenarios
SENS_LEAK_M3H = 15.0
SENS_DAYS = 4
# EPANET toolkit codes
_BASE, _PRESSURE, _ROUGH, _FLOW, _INITSETTING, _SETTING = 1, 11, 2, 8, 5, 12


class Engine:
    """EPANET with one demand value per junction and step."""

    def __init__(self):
        wn = wntr.network.WaterNetworkModel(str(LTOWN_INP))
        self.nodes = list(wn.junction_name_list)
        self.base = np.array([[d.base_value * 3600 for d in wn.get_node(n).demand_timeseries_list] for n in self.nodes])
        self.pat = [np.asarray(wn.get_pattern(k).multipliers).reshape(-1, 6).mean(1)     # 5 min -> 30 min
                    for k in ("P-Residential", "P-Commercial")]
        self.pipes = list(wn.pipe_name_list)
        self.valves = list(wn.valve_name_list)
        self.xy = {n: wn.get_node(n).coordinates for n in self.nodes}
        self.G = nx.Graph()
        for _, p in wn.links():
            self.G.add_edge(p.start_node_name, p.end_node_name, length=getattr(p, "length", 1.0) or 1.0)
        for n in self.nodes:
            d = wn.get_node(n).demand_timeseries_list
            while len(d) > 1:
                d.pop()
            d[0].base_value, d[0].pattern_name = 0, None
        wn.options.hydraulic.pattern = None
        o = wn.options.time
        o.hydraulic_timestep = o.pattern_timestep = o.report_timestep = TIMESTEP_S
        o.duration = 400 * 86400
        self._dir = tempfile.mkdtemp(prefix="aqualeak_")
        inp = os.path.join(self._dir, "m.inp")
        wntr.network.write_inpfile(wn, inp, units="CMH")
        self.en = ENepanet()
        self.en.ENopen(inp, os.path.join(self._dir, "m.rpt"), os.path.join(self._dir, "m.bin"))
        self.en.ENlib.EN_setstatusreport(self.en._project, 0)                   # no log of pump switches: it slows everything down
        self.en.ENlib.EN_setreport(self.en._project, b"MESSAGES NO")
        atexit.register(self.close)
        node, link = self.en.ENgetnodeindex, self.en.ENgetlinkindex
        self.i_nodes = [node(n) for n in self.nodes]
        self.i_press = [node(n) for n in LTOWN_PRESSURE]
        self.i_tank = node(LTOWN_TANK)
        self.i_flow = [link(l) for l in (*LTOWN_INLETS, LTOWN_PUMP)]
        self.i_pipes = [link(l) for l in self.pipes]
        self.rough0 = np.array([self.en.ENgetlinkvalue(i, _ROUGH) for i in self.i_pipes])
        self.i_valves = {v: link(v) for v in self.valves}
        self.set0 = {v: self.en.ENgetlinkvalue(i, _INITSETTING) for v, i in self.i_valves.items()}

    def close(self) -> None:
        atexit.unregister(self.close)
        self.en.ENclose()
        shutil.rmtree(self._dir, ignore_errors=True)

    def demand(self, steps: int, res=1.0, com=1.0) -> np.ndarray:
        """Nominal demand [steps, nodes] in m3/h; res/com scale the two customer types."""
        k = np.arange(steps) % len(self.pat[0])
        prof = np.stack([self.pat[0][k] * res, self.pat[1][k] * com, np.ones(steps)])
        return (self.base @ prof).T

    def run(self, D: np.ndarray, rough=1.0, valve: dict | None = None) -> np.ndarray:
        """Simulate; returns 30-min means [T, 36]. valve: {name: setting[T]}."""
        en, T = self.en, len(D)
        for i, r in zip(self.i_pipes, self.rough0 * rough):
            en.ENsetlinkvalue(i, _ROUGH, float(r))
        acc, wt = np.zeros((T, 37)), np.zeros(T)
        en.ENopenH()
        en.ENinitH(0)
        t, cur = 0, -1
        try:
            while t < T * TIMESTEP_S:
                k = t // TIMESTEP_S
                if k != cur:
                    for i, v in zip(self.i_nodes, D[k]):
                        en.ENsetnodevalue(i, _BASE, float(v))
                    for v, s in (valve or {}).items():
                        en.ENsetlinkvalue(self.i_valves[v], _SETTING, float(s[k]))
                    cur = k
                en.ENrunH()
                # a large leak can empty the tank: EPANET then returns -10^7 m for the dry zone, a gauge shows 0
                row = [max(en.ENgetnodevalue(i, _PRESSURE), 0.0) for i in self.i_press]
                row += [en.ENgetlinkvalue(i, _FLOW) for i in self.i_flow]
                row.append(en.ENgetnodevalue(self.i_tank, _PRESSURE))
                dt = en.ENnextH()
                if dt <= 0:
                    break
                acc[k] += np.array(row) * dt
                wt[k] += dt
                t += dt
        finally:
            en.ENcloseH()
            for v, i in self.i_valves.items():
                en.ENsetlinkvalue(i, _SETTING, self.set0[v])
        x = acc / wt[:, None]
        return np.column_stack([x[:, :33], x[:, 33] + x[:, 34], x[:, 35], x[:, 36]])


def build(rng: np.random.Generator, eng: Engine, cls: str | None, days: int = DAYS) -> tuple[dict, dict]:
    """Draw one scenario. Returns (arguments of Engine.run, label)."""
    T = days * STEPS_PER_DAY
    t = np.arange(T)
    N = len(eng.nodes)
    # residential and commercial use drift separately from day to day (season, weather, holidays)
    def level():
        week = rng.uniform(0.85, 1.15) * np.cumprod(1 + rng.normal(0, 0.012, days + 1))
        return np.interp(t / STEPS_PER_DAY, np.arange(days + 1), week)
    D = eng.demand(T, level(), level())
    D *= rng.uniform(0.9, 1.1, N)
    D *= np.clip(1 + rng.normal(0, 0.10, (T, N)), 0, None)
    kw = {"rough": rng.uniform(0.9, 1.1, len(eng.pipes))}
    lab = {"cls": cls or "normal", "onset": None, "node": None, "size_m3h": None, "detail": {}}
    if cls is None:
        return {"D": D, **kw}, lab
    on = int(rng.integers(15 * STEPS_PER_DAY, 17 * STEPS_PER_DAY))
    lab["onset"] = on
    if cls in ("burst", "growing_leak", "background_leak"):
        i = int(rng.integers(N))
        size = float(rng.uniform(3, 8) if cls == "background_leak" else rng.uniform(8, 35))
        shape = (t >= on).astype(float)
        if cls == "growing_leak":
            ramp = int(rng.integers(STEPS_PER_DAY, 5 * STEPS_PER_DAY))
            shape = np.clip((t - on) / ramp, 0, 1)
            lab["detail"] = {"ramp_steps": ramp}
        D[:, i] += size * shape
        lab.update(node=eng.nodes[i], size_m3h=round(size, 1))
    elif cls == "unusual_consumption":
        centre = eng.nodes[int(rng.integers(N))]
        d = nx.single_source_dijkstra_path_length(eng.G, centre, weight="length")
        near = [n for n in sorted(d, key=d.get) if n in eng.xy][: int(rng.integers(25, 90))]
        dur, factor = int(rng.integers(6, 25)), float(rng.uniform(1.6, 3.0))     # 3 to 12 h
        cols = [eng.nodes.index(n) for n in near]
        D[np.ix_(np.arange(on, on + dur), cols)] *= factor
        lab["detail"] = {"centre": centre, "nodes": len(near), "duration_steps": dur, "factor": round(factor, 2)}
    elif cls == "operational_change":
        delta = float(rng.choice([-1, 1]) * rng.uniform(1.5, 6))
        dur = int(rng.integers(6, 4 * STEPS_PER_DAY))
        on_now = (t >= on) & (t < on + dur)
        # Reservoir level changes are not simulated: the pressure valves absorb them completely.
        what = str(rng.choice(eng.valves))
        kw["valve"] = {what: eng.set0[what] + delta * on_now}
        lab["detail"] = {"what": what, "change_m": round(delta, 2), "duration_steps": dur}
    elif cls == "sensor_fault":       # applied by measure(): the water itself is normal
        lab["detail"] = {"fault": str(rng.choice(["stuck", "drift", "dead", "spikes"])),
                         "slot": int(rng.integers(0, 1000)),
                         "drift_m_per_day": round(float(rng.uniform(0.3, 2) * rng.choice([-1, 1])), 2)}
    return {"D": D, **kw}, lab


def build_slow(rng: np.random.Generator, eng: Engine, leak: bool, days: int = SLOW_DAYS) -> tuple[dict, dict]:
    """A leak that grows over 1-2 months (the most frequent kind in BattLeDIM), or a long normal period."""
    kw, lab = build(rng, eng, None, days)
    if leak:
        on, ramp = int(rng.integers(30, 41) * STEPS_PER_DAY), int(rng.integers(30, 61) * STEPS_PER_DAY)
        i, size = int(rng.integers(len(eng.nodes))), float(rng.uniform(5, 20))
        kw["D"][:, i] += size * np.clip((np.arange(len(kw["D"])) - on) / ramp, 0, 1)
        lab.update(cls="growing_leak", onset=on, node=eng.nodes[i], size_m3h=round(size, 1), detail={"ramp_steps": ramp})
    return kw, lab


def measure(x: np.ndarray, lab: dict, rng: np.random.Generator) -> np.ndarray:
    """True values -> what the sensors report (noise, and the fault for sensor_fault)."""
    x = x.astype(np.float64).copy()
    x[:, :33] += rng.normal(0, LTOWN_PRESSURE_NOISE_M, (len(x), 33))
    x[:, 33:35] *= 1 + rng.normal(0, LTOWN_FLOW_NOISE_REL, (len(x), 2))
    if lab["cls"] == "sensor_fault":
        d, on = lab["detail"], lab["onset"]
        k, n = d["slot"] % 33, len(x) - on
        if d["fault"] == "stuck":
            x[on:, k] = x[on, k]
        elif d["fault"] == "drift":
            x[on:, k] += d["drift_m_per_day"] * np.arange(n) / STEPS_PER_DAY
        elif d["fault"] == "dead":
            x[on:, k] = 0.0
        else:
            hit = np.arange(on, len(x))[rng.random(n) < 0.25]
            x[hit, k] += rng.choice([-1, 1], len(hit)) * rng.uniform(3, 15, len(hit))
    return x


_eng: Engine | None = None


def _engine() -> Engine:
    global _eng
    if _eng is None:
        _eng = Engine()
    return _eng


def _scenario(job):
    sid, cls, seed = job
    kw, lab = build(np.random.default_rng([seed, sid]), _engine(), cls)
    return _engine().run(**kw).astype(np.float32), {**lab, "id": sid}


def _slow(job):
    sid, leak, seed = job
    kw, lab = build_slow(np.random.default_rng([seed, 1_000_000 + sid]), _engine(), leak)
    return _engine().run(**kw).astype(np.float32), {**lab, "id": sid}


def _save(path: Path, X: list, labels: list) -> None:
    X = np.stack(X)
    if not np.isfinite(X).all() or X[..., :33].min() < 0 or X[..., :33].max() > 150:
        raise RuntimeError("simulation produced invalid values")
    np.savez_compressed(path.with_suffix(".npz"), X=X)
    path.with_suffix(".json").write_text(json.dumps(labels))
    print(f"{path.stem}: {len(X)} scenarios, pressures {X[..., :33].min():.1f}..{X[..., :33].max():.1f} m", flush=True)


def _sens(i: int):
    e = _engine()
    D = e.demand(SENS_DAYS * STEPS_PER_DAY)
    if i >= 0:
        D[:, i] += SENS_LEAK_M3H
    return e.run(D).astype(np.float32)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--normal", type=int, default=240)
    ap.add_argument("--per-class", type=int, default=160)
    ap.add_argument("--slow", type=int, default=56, help="90-day scenarios with a slow leak (plus half as many without)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) * 3 // 4))
    ap.add_argument("--out", type=Path, default=LTOWN_DATA)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    e, t0 = _engine(), time.time()
    plan = [None] * a.normal + [c for c in CLASSES for _ in range(a.per_class)]
    with ProcessPoolExecutor(a.workers) as ex:
        sens = np.stack(list(ex.map(_sens, range(-1, len(e.nodes)), chunksize=8)))
        np.savez_compressed(a.out / "sensitivity.npz", base=sens[0], X=sens[1:], nodes=np.array(e.nodes),
                            coords=np.array([e.xy[n] for n in e.nodes], np.float32), size_m3h=SENS_LEAK_M3H)
        print(f"leak signatures of {len(e.nodes)} nodes ({time.time() - t0:.0f}s)", flush=True)
        X, labels = [], []
        for x, lab in ex.map(_scenario, [(i, c, a.seed) for i, c in enumerate(plan)], chunksize=2):
            X.append(x)
            labels.append(lab)
            if len(X) % 200 == 0:
                print(f"  {len(X)}/{len(plan)} scenarios ({time.time() - t0:.0f}s)", flush=True)
        _save(a.out / "scenarios", X, labels)
        slow = list(ex.map(_slow, [(i, i < a.slow, a.seed) for i in range(a.slow + a.slow // 2)]))
        _save(a.out / "slow", [x for x, _ in slow], [l for _, l in slow])
    print(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
