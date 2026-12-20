"""AquaLeak runtime pipeline: detect -> classify -> locate.

Used unchanged by training/evaluation, by the API (middleware) and on Huawei Cloud
(ModelArts real-time service or an ECS/CCE container). Artifacts live in ai/artifacts/.

    from ai.pipeline import LeakPipeline, DistrictMonitor
    pipe = LeakPipeline.load()
    mon = DistrictMonitor(pipe)
    for p_row, flow in readings:            # one row every 30 min
        event = mon.push(p_row, flow)       # None, or the open event (dict)
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import joblib
import numpy as np
import xgboost as xgb

from ai.features import WINDOW, event_features, reference, residuals, step2, windows
from dataset.config import CLASSES, LEAK_CLASSES, PRIORITY, STEPS_PER_DAY

ARTIFACTS = Path(__file__).resolve().parent / "artifacts"


@dataclass
class LeakPipeline:
    sensors: list[str]               # node ids where stations are installed
    sensor_idx: list[int]            # their column in the full node list
    nodes: list[str]                 # all junctions of the network
    coords: np.ndarray               # [N, 2] network coordinates
    S: np.ndarray                    # sensitivity [leak node, sensor] metres per 100 m3/h
    ae: object                       # sklearn autoencoder (MLPRegressor)
    threshold: float
    consecutive: int
    clf: xgb.XGBClassifier
    meta: dict = field(default_factory=dict)

    # ---------- persistence ----------
    @classmethod
    def load(cls, path: Path = ARTIFACTS) -> "LeakPipeline":
        meta = json.loads((path / "pipeline.json").read_text())
        det = joblib.load(path / "detector.joblib")
        clf = xgb.XGBClassifier()
        clf.load_model(path / "classifier.json")
        sens = np.load(path / "sensitivity.npz")
        return cls(meta["sensors"], meta["sensor_idx"], list(sens["nodes"]), sens["coords"],
                   sens["S"][:, meta["sensor_idx"]], det["ae"], det["threshold"],
                   meta["consecutive"], clf, meta)

    # ---------- stage 1: detection ----------
    def raw_scores(self, z: np.ndarray) -> np.ndarray:
        """[T, 3]: autoencoder error, flow step rule, pressure step rule (uncalibrated)."""
        K = len(self.sensors)
        out = np.zeros((len(z), 3), np.float32)
        if len(z) >= WINDOW:
            w = windows(z)
            out[WINDOW - 1:, 0] = ((self.ae.predict(w) - w) ** 2).mean(1)
        out[:, 1] = np.abs(step2(z[:, K]))                       # inlet flow level jump
        out[:, 2] = np.abs(step2(z[:, :K].mean(1)))             # town-wide pressure jump
        return out

    def scores(self, z: np.ndarray) -> np.ndarray:
        """One anomaly score per step: the strongest of the ML model and the step rules,
        each divided by its 99.99 % level on normal data (so 1.0 = 'very unusual')."""
        scale = np.asarray(self.meta.get("score_scales", [1.0, 1e9, 1e9]), np.float32)
        return (self.raw_scores(z) / scale).max(1)

    def alarms(self, s: np.ndarray, threshold: float | None = None) -> list[int]:
        """Steps where an alarm is raised (score above threshold for N consecutive steps)."""
        thr = self.threshold if threshold is None else threshold
        hot, run, out = s > thr, 0, []
        for t, h in enumerate(hot):
            run = run + 1 if h else 0
            if run == self.consecutive:
                out.append(t)
        return out

    # ---------- stage 2: classification ----------
    def classify(self, feats: np.ndarray) -> dict:
        proba = self.clf.predict_proba(feats[None, :])[0]
        i = int(proba.argmax())
        return {"cls": CLASSES[i], "confidence": float(proba[i]),
                "proba": {c: round(float(p), 3) for c, p in zip(CLASSES, proba)}}

    # ---------- stage 3: localisation ----------
    def localize(self, rp_window: np.ndarray, top: int = 3) -> list[dict]:
        """Rank leak nodes by how well their simulated signature matches the observed one."""
        sig = rp_window.mean(0)
        size = 100 * (self.S @ sig) / ((self.S * self.S).sum(1) + 1e-9)  # least-squares size, m3/h
        # Remove the "whole town uses more water today" direction from both the observation
        # and the leak signatures, so day-to-day demand swings do not pull the ranking.
        g = self.S.sum(0)
        g = g / (np.linalg.norm(g) + 1e-9)
        S = self.S - np.outer(self.S @ g, g)
        sig = sig - (sig @ g) * g
        cos = (S @ sig) / (np.linalg.norm(S, axis=1) * np.linalg.norm(sig) + 1e-9)
        w = np.exp(20 * (cos - cos.max()))
        prob = w / w.sum()
        order = np.argsort(-cos)[:top]
        return [{"node": self.nodes[i], "score": round(float(prob[i]), 3),
                 "est_size_m3h": round(float(max(size[i], 0)), 1),
                 "x": float(self.coords[i][0]), "y": float(self.coords[i][1])} for i in order]


class DistrictMonitor:
    """Online state for one district (one inlet meter + K stations)."""

    def __init__(self, pipe: LeakPipeline, ref_days: int = 3, start_step: int = 0,
                 threshold: float | None = None, close_after: int = 6, max_window: int = 48):
        self.pipe, self.ref_days, self.start = pipe, ref_days, start_step
        self.threshold = pipe.threshold if threshold is None else threshold
        self.close_after, self.max_window = close_after, max_window
        self.P: list[np.ndarray] = []
        self.F: list[float] = []
        self.ref = None
        self.ref_frozen_until = -1
        self.run = self.quiet = 0
        self.event: dict | None = None
        self.last_score = 0.0

    def _maybe_update_reference(self, t: int) -> None:
        need = self.ref_days * STEPS_PER_DAY
        if (t + self.start) % STEPS_PER_DAY != 0 or t < need:
            return
        if self.event is not None or t < self.ref_frozen_until:
            return                                      # never learn "normal" from an anomaly
        hp = np.array(self.P[t - need:t])               # the `need` steps before the current one
        hf = np.array(self.F[t - need:t])
        self.ref = reference(hp, hf, self.start + t - need)

    def push(self, p_row, flow: float) -> dict | None:
        self.P.append(np.asarray(p_row, np.float32))
        self.F.append(float(flow))
        t = len(self.P) - 1
        self._maybe_update_reference(t)
        if self.ref is None or len(self.P) < WINDOW + 2:
            return None
        lo = max(0, t - self.max_window - 2)
        if self.event is not None:
            lo = min(lo, self.event["start_step"] - 2)
        p = np.array(self.P[lo:])
        f = np.array(self.F[lo:])
        rp, rf, z = residuals(p, f, self.ref, self.start + lo)
        s = float(self.pipe.scores(z[-max(WINDOW, 6):])[-1])
        self.last_score = s
        hot = s > self.threshold
        self.run = self.run + 1 if hot else 0
        self.quiet = 0 if hot else self.quiet + 1

        if self.event is None and self.run >= self.pipe.consecutive:
            self.event = {"start_step": t, "opened_step": t}
        if self.event is None:
            return None
        if self.quiet >= self.close_after:              # back to normal -> close
            ev, self.event = self.event, None
            ev["closed_step"] = t
            self.ref_frozen_until = t + STEPS_PER_DAY
            return ev
        a = self.event["start_step"] - lo
        H = min(t - (a + lo) + 1, self.max_window)
        win = slice(a, a + H)
        prev = slice(max(a - 2, 0), a)
        feats = event_features(rp[win], rf[win], p[win], rp[prev], rf[prev])
        out = self.pipe.classify(feats)
        self.event.update(out, step=t, window_steps=H, score=round(s, 3),
                          priority=PRIORITY[out["cls"]],
                          # first 4 h after the alarm: what an operator wants to know
                          flow_change_pct=round(float(rf[a:a + min(H, 8)].mean()), 1),
                          pressure_change_m=round(float(rp[a:a + min(H, 8)].mean()), 2))
        self.event["candidates"] = self.pipe.localize(rp[win]) if out["cls"] in LEAK_CLASSES else []
        if out["cls"] == "sensor_fault":
            k = int(np.abs(rp[win].mean(0)).argmax())
            self.event["faulty_sensor"] = self.pipe.sensors[k]
        return dict(self.event)
