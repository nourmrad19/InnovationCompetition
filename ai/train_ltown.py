"""Train the L-Town models and write ai/artifacts/ltown/.

    python -m dataset.fetch && python -m dataset.simulate_ltown
    python -m ai.train_ltown

What is learnt from what (nothing here reads the 2019 data):
  simulation  leak signatures, autoencoder, event classifier, simulated test results
  2018        leak size correction, autoencoder alarm level, checks of the other levels (the year BattLeDIM gives to all participants for calibration)
Then: python -m ai.evaluate_battledim   (2018 for tuning, 2019 = final test)
"""
from __future__ import annotations

import argparse
import json
import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import joblib
import numpy as np
import xgboost as xgb
from sklearn.metrics import confusion_matrix, f1_score
from sklearn.neural_network import MLPRegressor

from ai.ltown import (ARTIFACTS, DEFAULTS, FAST, FEATURE_NAMES, SLOW, LTownMonitor, LTownPipeline, fit, signatures)
from ai.placement import place
from dataset.config import CLASSES, LEAK_CLASSES, LTOWN_DATA, LTOWN_PRESSURE, STEPS_PER_DAY
from dataset.simulate_ltown import measure

FA_PER_DAY = 1 / 60             # autoencoder budget: at most one false alarm in 60 days
FIRST_DAYS = 20                 # start of a year: the reference is still being built
_pipe: LTownPipeline | None = None


def _init(pipe):
    global _pipe
    _pipe = pipe


def replay(pipe: LTownPipeline, x: np.ndarray, lab: dict, **params) -> dict:
    """Play one scenario through the live monitor. Returns the events and what they looked like over time."""
    mon = LTownMonitor(pipe, **params)
    events, normal_z, final = [], [], []
    on = lab["onset"] if lab["onset"] is not None else len(x)
    for t in range(len(x)):
        ev = mon.push(x[t, :33], *x[t, 33:])
        if mon.event is None and mon.C is not None and t < on and t % FAST == 0 and t >= mon.base_from + SLOW:
            R = mon.residuals(SLOW)
            normal_z.append(np.concatenate([R.mean(0) * mon.w_slow, R[-FAST:].mean(0) * mon.w_fast]))
        if ev and ev.get("reason") == "settled":
            final.append({"start": ev["start_step"], **{k: ev.get(k) for k in ("cls", "kind", "candidates", "slow_drift")}})
        if ev is None or "features" not in ev:
            continue
        if not events or events[-1]["start"] != ev["start_step"]:
            events.append({"start": ev["start_step"], "steps": []})
        if "closed_step" not in ev:
            events[-1]["steps"].append({k: ev.get(k) for k in ("step", "features", "cls", "kind", "candidates", "score", "faulty_sensor")})
    return {"lab": lab, "events": events, "all": final, "z": np.array(normal_z, np.float32)}


def _job(a):
    x, lab, params = a
    return replay(_pipe, measure(x, lab, np.random.default_rng(10_000 + lab["id"])), lab, **params)


def run_all(pipe, X, labels, workers, **params) -> list[dict]:
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(pipe,)) as ex:
        return list(ex.map(_job, [(X[l["id"]], l, params) for l in labels], chunksize=8))


def hit(r: dict) -> dict | None:
    """First event raised by the scenario's own event (within 4 days of its start)."""
    on = r["lab"]["onset"]
    return next((e for e in r["events"] if on <= e["start"] <= on + 4 * STEPS_PER_DAY), None)


def calibrate(pipe: LTownPipeline) -> tuple[float, float]:
    """Two corrections from the real 2018 data, because simulations are cleaner than reality.

    size factor  real / simulated leak size: median over the sudden 2018 leaks (true flows are published)
    AE level     autoencoder error that real quiet periods stay below
    """
    from dataset import battledim
    y = battledim.load(2018)
    G = battledim.graph()
    dist = {p: battledim.distance_to_pipe(G, p) for p in y.leaks}
    mon, ratios, err = LTownMonitor(pipe, size_factor=1.0, ae_level=1e7), [], []      # 1e7: computed, never alarms
    for t in range(len(y.P)):
        ev = mon.push(y.P[t], *y.F[t])
        err.append(mon.last_raw[2] if ev is None and mon.t >= mon.base_from + SLOW else np.nan)
        if ev and ev.get("reason") == "settled" and ev["kind"] == "new" and ev["candidates"]:
            c = ev["candidates"][0]
            for p in y.leaks:
                flow = y.leaks[p].to_numpy()
                before = flow[max(ev["start_step"] - 2 * STEPS_PER_DAY, 0)]
                if flow[t] - before > 10 and dist[p][c["node"]] < 300:
                    ratios.append((flow[t - SLOW:t].mean() - before) / c["est_size_m3h"])
    err = np.array(err)[FIRST_DAYS * STEPS_PER_DAY:]
    level = 1.5 * float(np.nanquantile(err, 0.999))
    print("size ratios on 2018:", np.round(ratios, 2), "| autoencoder level on 2018:", round(level, 2))
    return round(float(np.median(ratios)), 3), level


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=LTOWN_DATA)
    ap.add_argument("--out", type=Path, default=ARTIFACTS)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) * 3 // 4))
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    say = lambda *m: print(f"[{time.time() - t0:4.0f}s]", *m, flush=True)

    # 1. leak signatures ---------------------------------------------------------------
    d = np.load(a.data / "sensitivity.npz")
    base, XS = d["base"].astype(np.float64), d["X"].astype(np.float64)
    prior = fit(base[:, :33], base[:, 33:])
    S = signatures(base, XS)
    nodes = [str(n) for n in d["nodes"]]
    pipe = LTownPipeline(LTOWN_PRESSURE, nodes, d["coords"], S, float(d["size_m3h"]), prior)
    # Placement algorithm of the project, for comparison with the 33 sensors that really exist.
    # Candidates are the installed positions: which of them matter most?
    order, curve = place(S, 33, min_dp=0.05)
    say("signatures", S.shape, "| nodes seen (15 m3/h leak, >= 5 cm):", f"{curve[-1]:.0%}")

    # 2. split, by whole scenario --------------------------------------------------------
    X = np.load(a.data / "scenarios.npz")["X"]
    labels = json.loads((a.data / "scenarios.json").read_text())
    rng, split = np.random.default_rng(7), {}
    for cls in ["normal", *CLASSES]:
        ids = [l["id"] for l in labels if l["cls"] == cls]
        rng.shuffle(ids)
        for i, sid in enumerate(ids):
            split[sid] = "train" if i < 0.6 * len(ids) else "val" if i < 0.8 * len(ids) else "test"
    part = {k: [l for l in labels if split[l["id"]] == k] for k in ("train", "val", "test")}

    # 3. autoencoder: normal behaviour of all channels together --------------------------
    first = {k: run_all(pipe, X, part[k], a.workers) for k in ("train", "val")}
    Z = np.concatenate([r["z"] for r in first["train"] if len(r["z"])])
    ae = MLPRegressor(hidden_layer_sizes=(32, 8, 32), max_iter=120, early_stopping=True, random_state=0,
                      learning_rate_init=2e-3, batch_size=256).fit(Z, Z)
    pipe.ae = {"model": ae}
    say(f"autoencoder trained on {len(Z)} normal windows")
    zv = np.concatenate([r["z"] for r in first["val"] if len(r["z"])])
    err = np.sort(((ae.predict(zv) - zv) ** 2).mean(1))
    level = 1.5 * float(err[-max(1, int(len(err) / (STEPS_PER_DAY / FAST) * FA_PER_DAY))])
    factor, real_level = calibrate(pipe)
    params = {**DEFAULTS, "ae_level": round(max(level, real_level), 3)}
    pipe.meta["params"] = params                     # size factor stays 1 here: this is the simulated world
    say(f"autoencoder alarm level: simulation {level:.2f}, 2018 {real_level:.2f}; size factor {factor}")

    # 4. classifier: replay through the live monitor, learn from what it sees ------------
    runs = {k: run_all(pipe, X, part[k], a.workers) for k in ("train", "val")}
    def table(rs):
        Xc, yc = [], []
        for r in rs:
            e = hit(r) if r["lab"]["cls"] != "normal" else None
            for s in (e["steps"] if e else []):
                Xc.append(s["features"])
                yc.append(CLASSES.index(r["lab"]["cls"]))
        return np.array(Xc), np.array(yc)
    (Xt, yt), (Xv, yv) = table(runs["train"]), table(runs["val"])
    w = (len(yt) / (len(CLASSES) * np.bincount(yt, minlength=len(CLASSES)).clip(1)))[yt]
    clf = xgb.XGBClassifier(n_estimators=400, max_depth=4, learning_rate=0.06, subsample=0.8, colsample_bytree=0.8,
                            min_child_weight=5, eval_metric="mlogloss", early_stopping_rounds=30, random_state=0)
    clf.fit(Xt, yt, sample_weight=w, eval_set=[(Xv, yv)], verbose=False)
    pipe.clf = clf
    say(f"classifier: {len(Xt)} samples, validation macro-F1 {f1_score(yv, clf.predict(Xv), average='macro'):.3f}")

    # 5. save, with the size correction for the real network -------------------------------
    joblib.dump(pipe.ae, a.out / "detector.joblib")
    clf.save_model(a.out / "classifier.json")
    np.savez_compressed(a.out / "sensitivity.npz", S=S.astype(np.float32), nodes=np.array(nodes), coords=d["coords"],
                        size_m3h=d["size_m3h"], prior=prior)
    meta = {"trained_on": os.environ.get("AQUALEAK_TRAINED_ON", "local"), "trained_at": time.strftime("%Y-%m-%d %H:%M"),
            "network": "L-Town (BattLeDIM)", "sensors": LTOWN_PRESSURE, "classes": CLASSES, "feature_names": FEATURE_NAMES,
            "params": {**params, "size_factor": factor}, "timestep_min": 30, "sensor_ranking": [LTOWN_PRESSURE[i] for i in order],
            "coverage_curve": [round(c, 3) for c in curve]}
    (a.out / "pipeline.json").write_text(json.dumps(meta, indent=2))

    # 6. simulated test set through the saved pipeline -------------------------------------
    from dataset.battledim import graph
    import networkx as nx
    pipe = LTownPipeline.load(a.out)
    G = graph()
    test = run_all(pipe, X, part["test"], a.workers, size_factor=1.0)
    det = {c: {"n": 0, "delay_h": [], "sized": []} for c in CLASSES}
    yt_, y1, y12, loc, fa, days = [], [], [], [], 0, 0.0
    for r in test:
        lab = r["lab"]
        on = lab["onset"] if lab["onset"] is not None else len(X[0])
        fa += sum(e["start"] < on for e in r["events"])
        days += (on - 8 * STEPS_PER_DAY) / STEPS_PER_DAY           # the first 8 days build the reference
        if lab["cls"] == "normal":
            continue
        q, e = det[lab["cls"]], hit(r)
        q["n"] += 1
        if lab["size_m3h"]:
            q["sized"].append((lab["size_m3h"], e is not None))
        if e is None:
            continue
        q["delay_h"].append((e["start"] - on) * 0.5)
        yt_.append(lab["cls"])
        y1.append(e["steps"][min(1, len(e["steps"]) - 1)]["cls"])
        last = e["steps"][min(24, len(e["steps"]) - 1)]
        y12.append(last["cls"])
        if lab["cls"] in LEAK_CLASSES and last["candidates"]:
            m = [nx.shortest_path_length(G, c["node"], lab["node"], weight="length") for c in last["candidates"]]
            loc.append((m[0], min(m), last["candidates"][0]["est_size_m3h"] / lab["size_m3h"]))
    loc = np.array(loc)
    bins = [(3, 8), (8, 15), (15, 25), (25, 36)]
    # slow leaks: 90-day scenarios; even ids were used to choose the drift level, odd ids are the test
    X = np.load(a.data / "slow.npz")["X"]
    slow = {"n": 0, "found": 0, "wrong_place": 0, "false_alarms": 0, "days": 0, "delay": [], "by": {"5-10": [], "10-20": []}}
    for r in run_all(pipe, X, [l for l in json.loads((a.data / "slow.json").read_text()) if l["id"] % 2], a.workers, size_factor=1.0):
        lab, ok = r["lab"], False
        on = lab["onset"] if lab["onset"] is not None else X.shape[1]
        slow["days"] += on / STEPS_PER_DAY - 8
        for e in r["all"]:
            if e["kind"] != "new" or e["cls"] not in LEAK_CLASSES:
                continue
            if e["start"] < on:
                slow["false_alarms"] += 1
            elif min(nx.shortest_path_length(G, c["node"], lab["node"], weight="length") for c in e["candidates"]) > 300:
                slow["wrong_place"] += 1
            elif not ok:
                ok = True
                slow["delay"].append((e["start"] - on) / STEPS_PER_DAY)
        if lab["onset"] is not None:
            slow["n"] += 1
            slow["found"] += ok
            slow["by"]["5-10" if lab["size_m3h"] < 10 else "10-20"].append(ok)
    metrics = {
        "slow_leaks": {"scenarios": slow["n"], "detection_rate": round(slow["found"] / slow["n"], 3), "wrong_place": slow["wrong_place"],
                       "false_alarms": slow["false_alarms"], "normal_days": round(slow["days"]),
                       "median_delay_days": round(float(np.median(slow["delay"])), 1) if slow["delay"] else None,
                       "by_size_m3h": {k: {"n": len(v), "rate": round(float(np.mean(v)), 2)} for k, v in slow["by"].items() if v}},
        "false_alarms_per_day": round(fa / days, 4), "normal_test_days": round(days),
        "detection": {c: {"scenarios": v["n"], "detection_rate": round(len(v["delay_h"]) / v["n"], 3),
                          "median_delay_h": float(np.median(v["delay_h"])) if v["delay_h"] else None,
                          "by_size_m3h": {f"{lo}-{hi}": {"n": len(h), "rate": round(float(np.mean(h)), 2)} for lo, hi in bins
                                          if (h := [ok for s, ok in v["sized"] if lo <= s < hi])} or None}
                      for c, v in det.items()},
        "classification": {"n_events": len(yt_),
                           "accuracy_1h": round(float(np.mean(np.array(yt_) == np.array(y1))), 3),
                           "accuracy_12h": round(float(np.mean(np.array(yt_) == np.array(y12))), 3),
                           "macro_f1_12h": round(f1_score(yt_, y12, average="macro"), 3),
                           "leak_or_not_12h": round(float(np.mean([(p in LEAK_CLASSES) == (q in LEAK_CLASSES) for p, q in zip(yt_, y12)])), 3),
                           "confusion_12h": {"labels": CLASSES, "matrix": confusion_matrix(yt_, y12, labels=CLASSES).tolist()}},
        "localization": {"n_leaks": len(loc), "median_first_m": round(float(np.median(loc[:, 0]))),
                         "median_top3_m": round(float(np.median(loc[:, 1]))),
                         "within_300m_first": round(float((loc[:, 0] <= 300).mean()), 3),
                         "within_300m_top3": round(float((loc[:, 1] <= 300).mean()), 3)},
        "train_seconds": round(time.time() - t0)}
    (a.out / "metrics.json").write_text(json.dumps(metrics, indent=2))
    say("done")
    print(json.dumps(metrics))


if __name__ == "__main__":
    main()
