"""Train AquaLeak models and write ai/artifacts/ + docs/metrics.md.

    python -m ai.train                 # full training (about 2-4 min on 2 CPUs)
    python -m ai.train --sensors 5     # change the number of stations

Steps: sensor placement -> autoencoder detector -> false-alarm-budget threshold ->
XGBoost event classifier -> end-to-end test through DistrictMonitor (the live code path).
Runs as-is in a ModelArts notebook or training job (see docs/huawei-migration.md).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import joblib
import networkx as nx
import numpy as np
import xgboost as xgb
from sklearn.metrics import confusion_matrix, f1_score
from sklearn.neural_network import MLPRegressor

from ai.features import FEATURE_NAMES, event_features, reference, residuals, windows
from ai.pipeline import ARTIFACTS, DistrictMonitor, LeakPipeline
from ai.placement import place
from dataset import simulate
from dataset.config import (CLASSES, DATA_DIR, LEAK_CLASSES, REFERENCE_DAYS, STEPS_PER_DAY)
from dataset.measure import measure

REF = REFERENCE_DAYS * STEPS_PER_DAY
HORIZONS = [1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48]
DETECT_WITHIN = 2 * STEPS_PER_DAY
FA_BUDGET_PER_DAY = 1 / 30          # at most ~1 false alarm per district per month


def pipe_graph():
    wn = simulate.load_network()
    G = nx.Graph()
    for _, p in wn.pipes():
        G.add_edge(p.start_node_name, p.end_node_name, length=p.length)
    return G


def prepare(P, F, labels, sensor_idx):
    """Measured readings, residuals and z-scores for every scenario (batch path)."""
    out = []
    for lab in labels:
        rng = np.random.default_rng(10_000 + lab["id"])
        p, f, _ = measure(P[lab["id"]], F[lab["id"]], sensor_idx, lab, rng)
        ref = reference(p[:REF], f[:REF], 0)
        rp, rf, z = residuals(p, f, ref, 0)
        out.append({"lab": lab, "p": p, "f": f, "rp": rp, "rf": rf, "z": z})
    return out


def fa_per_day(pipe, items, thr):
    n_alarm = sum(len(pipe.alarms(pipe.scores(it["z"][REF:]), thr)) for it in items)
    days = sum(len(it["z"]) - REF for it in items) / STEPS_PER_DAY
    return n_alarm / days


def _by_size(rows):
    out = {}
    for lo, hi in [(0, 100), (100, 200), (200, 300), (300, 700)]:
        hits = [h for size, h in rows if lo <= size < hi]
        if hits:
            out[f"{lo}-{hi}"] = {"n": len(hits), "rate": round(float(np.mean(hits)), 2)}
    return out or None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sensors", type=int, default=6)
    ap.add_argument("--data", type=Path, default=DATA_DIR)
    ap.add_argument("--out", type=Path, default=ARTIFACTS)
    ap.add_argument("--max-test", type=int, default=0, help="limit test scenarios (quick runs)")
    args = ap.parse_args()
    t0 = time.time()
    args.out.mkdir(parents=True, exist_ok=True)

    d = np.load(args.data / "scenarios.npz")
    P, F, nodes = d["P"], d["F"], list(d["nodes"])
    labels = json.loads((args.data / "scenarios.json").read_text())
    sens = dict(np.load(args.data / "sensitivity.npz"))

    # 1. sensor placement ---------------------------------------------------------
    sensor_idx, curve = place(sens["S"], args.sensors)
    sensors = [nodes[i] for i in sensor_idx]
    print("stations at nodes", sensors, "coverage curve", [round(c, 2) for c in curve])

    # 2. split ----------------------------------------------------------------------
    rng = np.random.default_rng(7)
    split = {}
    for cls in ["normal", *CLASSES]:
        ids = [l["id"] for l in labels if l["cls"] == cls]
        rng.shuffle(ids)
        n = len(ids)
        for i, sid in enumerate(ids):
            split[sid] = "train" if i < 0.6 * n else "val" if i < 0.8 * n else "test"
    data = prepare(P, F, labels, sensor_idx)
    part = {k: [it for it in data if split[it["lab"]["id"]] == k] for k in ("train", "val", "test")}

    # 3. autoencoder on normal behaviour ---------------------------------------------
    X = []
    for it in part["train"]:
        end = it["lab"]["onset"] if it["lab"]["onset"] else len(it["z"])
        X.append(windows(it["z"][REF:end]))
    X = np.concatenate(X)
    ae = MLPRegressor(hidden_layer_sizes=(32, 8, 32), max_iter=80, early_stopping=True,
                      random_state=0, learning_rate_init=2e-3, batch_size=256)
    ae.fit(X, X)
    print(f"autoencoder trained on {len(X)} normal windows ({time.time() - t0:.0f}s)")

    # temporary pipeline object to reuse scoring code
    proto = LeakPipeline(sensors, sensor_idx, nodes, sens["coords"], sens["S"][:, sensor_idx],
                         ae, 0.0, 2, None)
    tr_norm = [it for it in part["train"] if it["lab"]["cls"] == "normal"]
    raw = np.concatenate([proto.raw_scores(it["z"][REF:]) for it in tr_norm])
    scales = [float(np.quantile(raw[:, i], 0.9999)) for i in range(3)]
    proto.meta["score_scales"] = scales
    print("score scales (AE, flow step, pressure step):", [round(x, 3) for x in scales])
    val_norm = [it for it in part["val"] if it["lab"]["cls"] == "normal"]
    all_s = np.concatenate([proto.scores(it["z"][REF:]) for it in val_norm])
    thr = None
    for q in np.linspace(0.99, 0.999999, 400):
        cand = float(np.quantile(all_s, q))
        if fa_per_day(proto, val_norm, cand) <= FA_BUDGET_PER_DAY:
            thr = cand
            break
    thr = thr or float(all_s.max() * 1.1)
    proto.threshold = thr
    print(f"threshold {thr:.3f} -> val false alarms/day {fa_per_day(proto, val_norm, thr):.3f}")

    # 4. classifier ------------------------------------------------------------------
    def samples(items):
        Xc, yc = [], []
        for it in items:
            lab = it["lab"]
            if lab["cls"] == "normal":
                continue
            on = lab["onset"]
            al = [a + REF for a in proto.alarms(proto.scores(it["z"][REF:])) if a + REF >= on - 1]
            anchor = al[0] if al and al[0] - on < DETECT_WITHIN else on + 1
            for H in HORIZONS:
                if anchor + H > len(it["z"]):
                    break
                w, pv = slice(anchor, anchor + H), slice(anchor - 2, anchor)
                Xc.append(event_features(it["rp"][w], it["rf"][w], it["p"][w], it["rp"][pv], it["rf"][pv]))
                yc.append(CLASSES.index(lab["cls"]))
        return np.array(Xc), np.array(yc)

    Xtr, ytr = samples(part["train"])
    Xva, yva = samples(part["val"])
    clf = xgb.XGBClassifier(n_estimators=300, max_depth=5, learning_rate=0.08, subsample=0.9,
                            colsample_bytree=0.9, eval_metric="mlogloss", early_stopping_rounds=30)
    clf.fit(Xtr, ytr, eval_set=[(Xva, yva)], verbose=False)
    print(f"classifier: train {len(Xtr)} / val {len(Xva)} samples, val macro-F1 "
          f"{f1_score(yva, clf.predict(Xva), average='macro'):.3f} ({time.time() - t0:.0f}s)")

    # 5. save artifacts --------------------------------------------------------------
    joblib.dump({"ae": ae, "threshold": thr}, args.out / "detector.joblib")
    clf.save_model(args.out / "classifier.json")
    np.savez_compressed(args.out / "sensitivity.npz", S=sens["S"], nodes=np.array(nodes), coords=sens["coords"])
    meta = {"trained_on": os.environ.get("AQUALEAK_TRAINED_ON", "local"),
            "trained_at": time.strftime("%Y-%m-%d %H:%M"), "score_scales": scales, "sensors": sensors, "sensor_idx": [int(i) for i in sensor_idx], "consecutive": 2,
            "coverage_curve": curve, "feature_names": FEATURE_NAMES, "classes": CLASSES,
            "timestep_min": 30, "reference_days": REFERENCE_DAYS, "network": "Hanoi_CMH (LeakDB)"}
    (args.out / "pipeline.json").write_text(json.dumps(meta, indent=2))

    # 6. end-to-end test through the live monitor -------------------------------------
    pipe = LeakPipeline.load(args.out)
    G = pipe_graph()
    test = list(part["test"])
    np.random.default_rng(1).shuffle(test)
    test = test[: args.max_test] if args.max_test else test
    res = {c: {"n": 0, "det": 0, "delay_h": [], "sized": []} for c in CLASSES}
    y_true, y_1h, y_4h, loc = [], [], [], []
    fa, norm_days = 0, 0.0
    for it in test:
        lab = it["lab"]
        mon = DistrictMonitor(pipe, ref_days=REFERENCE_DAYS)
        events, snap = [], {}
        for t in range(len(it["p"])):
            ev = mon.push(it["p"][t], it["f"][t])
            if ev and ev["step"] == ev["start_step"]:
                events.append(ev["start_step"])
            if ev and lab["onset"] is not None and ev["start_step"] >= lab["onset"] - 1:
                k = ev["step"] - ev["start_step"]
                if k in (1, 7):                        # 1 h and 4 h after the alarm (30-min steps)
                    snap.setdefault(k, ev)
        if lab["cls"] == "normal":
            fa += len(events)
            norm_days += (len(it["p"]) - REF) / STEPS_PER_DAY
            continue
        r = res[lab["cls"]]
        r["n"] += 1
        hit = [s for s in events if lab["onset"] - 1 <= s <= lab["onset"] + DETECT_WITHIN]
        if lab["size_m3h"]:
            r["sized"].append((lab["size_m3h"], bool(hit)))
        if hit:
            r["det"] += 1
            r["delay_h"].append((hit[0] - lab["onset"]) * 0.5)
        if 1 in snap and 7 in snap:
            y_true.append(lab["cls"]), y_1h.append(snap[1]["cls"]), y_4h.append(snap[7]["cls"])
            if lab["cls"] in LEAK_CLASSES and snap[7]["candidates"]:
                cands = [c["node"] for c in snap[7]["candidates"]]
                dist = nx.shortest_path_length(G, cands[0], lab["node"], weight="length")
                loc.append({"top1": cands[0] == lab["node"], "top3": lab["node"] in cands, "dist_m": dist})

    metrics = {
        "sensors": sensors, "coverage_curve": [round(c, 3) for c in curve],
        "threshold": round(thr, 4),
        "false_alarms_per_day": round(fa / max(norm_days, 1e-9), 4),
        "normal_test_days": round(norm_days, 1),
        "detection": {c: {"scenarios": v["n"], "detection_rate": round(v["det"] / max(v["n"], 1), 3),
                          "median_delay_h": float(np.median(v["delay_h"])) if v["delay_h"] else None,
                          "by_size_m3h": _by_size(v["sized"])}
                      for c, v in res.items()},
        "classification": {
            "n_events": len(y_true),
            "macro_f1_1h": round(f1_score(y_true, y_1h, average="macro"), 3) if y_true else None,
            "macro_f1_4h": round(f1_score(y_true, y_4h, average="macro"), 3) if y_true else None,
            "accuracy_4h": round(float(np.mean(np.array(y_true) == np.array(y_4h))), 3) if y_true else None,
            "confusion_4h": {"labels": CLASSES,
                             "matrix": confusion_matrix(y_true, y_4h, labels=CLASSES).tolist() if y_true else []},
        },
        "localization": {
            "n_leaks": len(loc),
            "top1": round(float(np.mean([l["top1"] for l in loc])), 3) if loc else None,
            "top3": round(float(np.mean([l["top3"] for l in loc])), 3) if loc else None,
            "median_pipe_distance_m": round(float(np.median([l["dist_m"] for l in loc])), 0) if loc else None,
        },
        "train_seconds": round(time.time() - t0),
    }
    (args.out / "metrics.json").write_text(json.dumps(metrics, indent=2))
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
