"""AquaLeak runtime pipeline for L-Town (BattLeDIM): detect -> classify -> locate -> keep watching.

How it works, and why:
  * Reference. L-Town leaks are small (5-35 m3/h) and would drown in daily demand changes if a reading
    were compared with the usual value at that time of day, so the expected pressure is computed from the measured inflow, pump flow and tank level (a regression on recent days).
  * Detection. The residuals of the 33 sensors are matched with the simulated signature of a leak at
    each node, over 2 h (bursts) and 24 h (slow leaks). An autoencoder covers other patterns.
  * Slow leaks. A leak that grows over 1-3 months hides in any reference that follows the last days. Once a
    day the last 3 days are therefore also compared with the 4 weeks that ended 6 weeks ago.
  * Several leaks at once. After an event has settled its effect becomes part of the reference, so the
    next leak is still visible. Known leaks are remembered: growth updates the same alert, and a
    mirrored signature means that the leak was repaired.

    pipe = LTownPipeline.load()
    mon = LTownMonitor(pipe)
    for pressures, (inflow, pump, tank) in readings:       # one row every 30 min
        event = mon.push(pressures, inflow, pump, tank)    # None, or the open event (dict)
"""
from __future__ import annotations

import io
import json
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import joblib
import networkx as nx
import numpy as np
import xgboost as xgb

from dataset.battledim import graph
from dataset.config import CLASSES, LEAK_CLASSES, PRIORITY, STEPS_PER_DAY

ARTIFACTS = Path(__file__).resolve().parent / "artifacts" / "ltown"

FAST, SLOW = 4, STEPS_PER_DAY         # windows: 2 h and 24 h
FEATURE_NAMES = [
    "leak_size", "leak_match_24h", "leak_match_2h", "energy", "spread", "single", "flat", "zero", "spiky",
    "p_mean", "p_min", "p_max", "fast_vs_slow", "trend", "recovery", "step_ratio", "hours",
    "zone_uniform", "ae_error",
]


def _nan(fn, x: np.ndarray, axis: int = 0) -> np.ndarray:
    """nanmean / nanstd that returns 0 for a channel without any value."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nan_to_num(fn(x, axis))


def drivers(F: np.ndarray) -> np.ndarray:
    """Regression inputs: what normally explains pressure. F = [inflow, pump, tank level]."""
    q = F[:, 0] / 100.0
    return np.column_stack([np.ones(len(F)), np.abs(q) ** 1.852, q, q * q, F[:, 1] / 40.0, F[:, 2]])


def fit(P: np.ndarray, F: np.ndarray, prior: np.ndarray | None = None, strength: float = 5.0,
        group: np.ndarray | None = None, rows0: np.ndarray | None = None) -> np.ndarray:
    """Regression of every pressure on the drivers. Returns coefficients [6, sensors].

    group  stable period of each row. Every period gets its own offset (a running leak shifts the
           pressures), while the slopes are learnt from all periods together.
    rows0  rows that define the final offset (default: all).
    prior  coefficients of the hydraulic model; they decide what the data cannot. Example: when the
           pump runs without a break for a week, its effect cannot be learnt and a plain regression
           would go wild as soon as the pump stops.
    """
    X = drivers(F)
    if prior is None:
        return np.linalg.lstsq(X, P, rcond=None)[0]
    A, Y = X[:, 1:].copy(), P.copy()
    group = np.zeros(len(P), int) if group is None else group
    for g in np.unique(group):
        i = group == g
        A[i] -= A[i].mean(0)
        Y[i] -= Y[i].mean(0)
    C0 = prior[1:]
    B = C0 + np.linalg.solve(A.T @ A + strength * np.eye(A.shape[1]), A.T @ (Y - A @ C0))
    r = np.ones(len(P), bool) if rows0 is None else rows0
    return np.vstack([(P[r] - X[r][:, 1:] @ B).mean(0), B])


def signatures(base: np.ndarray, X: np.ndarray) -> np.ndarray:
    """Mean residual [node, sensor] that a leak at each node causes, seen through the regression."""
    C = fit(base[:, :33], base[:, 33:])
    r0 = base[:, :33] - drivers(base[:, 33:]) @ C
    return np.stack([(x[:, :33] - drivers(x[:, 33:]) @ C - r0).mean(0) for x in X]).astype(np.float64)


@dataclass
class LTownPipeline:
    sensors: list[str]
    nodes: list[str]
    coords: np.ndarray
    S: np.ndarray                 # [782, 33] signature of a `size`-m3/h leak (m)
    size: float
    prior: np.ndarray             # [6, 33] regression coefficients of the hydraulic model
    ae: object = None
    clf: xgb.XGBClassifier | None = None
    meta: dict = field(default_factory=dict)
    _graph: object = None

    def distance(self, a: str, b: str) -> float:
        """Metres along the pipes between two nodes."""
        if self._graph is None:
            self._graph = graph()
        return nx.shortest_path_length(self._graph, a, b, weight="length")

    @property
    def threshold(self) -> float:
        return 1.0                # scores are already divided by their alarm level

    @classmethod
    def load(cls, path: Path = ARTIFACTS) -> "LTownPipeline":
        meta = json.loads((path / "pipeline.json").read_text())
        s = np.load(path / "sensitivity.npz")
        clf = xgb.XGBClassifier()
        clf.load_model(path / "classifier.json")
        return cls(meta["sensors"], [str(n) for n in s["nodes"]], s["coords"], s["S"].astype(np.float64),
                   float(s["size_m3h"]), s["prior"].astype(np.float64), joblib.load(path / "detector.joblib"), clf, meta)

    def classify(self, feats: np.ndarray, impossible: tuple = ()) -> dict:
        p = self.clf.predict_proba(feats[None, :].astype(np.float32))[0].astype(float)
        p[[CLASSES.index(c) for c in impossible]] = 0
        p = p / p.sum() if p.sum() > 1e-9 else np.array([float(c == "operational_change") for c in CLASSES])
        i = int(p.argmax())
        return {"cls": CLASSES[i], "confidence": float(p[i]), "proba": {c: round(float(v), 3) for c, v in zip(CLASSES, p)}}


DEFAULTS = {
    "slow_level": 5.0, "fast_level": 12.0, "ae_level": 1e9,   # alarm levels, chosen in ai.train_ltown
    "floor_m": 0.03,             # smallest pressure change that is trusted (model error)
    "settle": 48,                # steps before an open event becomes part of the reference
    "hold": 2,                   # consecutive steps above the level
    "fit_days": 14, "min_days": 7, "gap_days": 2, "offset_days": 3,
    "min_leak_m3h": 1.5,         # half of the smallest leak that was simulated
    "same_place_m": 300.0, "same_shape": 0.95,
    # slow leaks: the last 3 days against 4 weeks that ended 6 weeks ago
    "drift_level": 4.5, "drift_match": 0.95, "drift_days": 28, "drift_gap": 42, "drift_test": 3,
    "drift_max_share": 0.2,      # a slow leak above 20 % of the inflow would not go unnoticed: seasonal effect
    "size_factor": 1.0,          # real / simulated leak size, measured on the 2018 leaks
}


class LTownMonitor:
    """Online state of the district. Readings may contain NaN (silent sensor or missing step)."""

    def __init__(self, pipe: LTownPipeline, start_step: int = 0, **params):
        self.pipe, self.start = pipe, start_step
        self.p = {**DEFAULTS, **pipe.meta.get("params", {}), **params}
        self.K = len(pipe.sensors)
        self.keep = max(self.p["fit_days"] + self.p["gap_days"] + 8,
                        self.p["drift_days"] + self.p["drift_gap"] + self.p["drift_test"]) * STEPS_PER_DAY
        self.P = np.empty((0, self.K))
        self.H = np.empty((0, self.K))               # P as it would look today: known changes removed from the past
        self.F = np.empty((0, 3))
        self.drift_days = 0                          # consecutive days with a slow drift
        self.t = -1                                  # absolute step of the last reading
        self.base_from = 0                           # first step that belongs to the current normal
        self.seg = np.empty(0, int)                  # stable period of each reading, -1 = not normal
        self.seg_id = 0
        self.C = None
        self.off = np.zeros(self.K)
        self.known: list[dict] = []                  # leaks that are still running
        self.faulty: dict[str, int] = {}             # sensor -> step since which it is ignored
        self.event: dict | None = None
        self.hot = self.quiet = 0
        self.last_score = 0.0
        self.last_raw = (0.0, 0.0, 0.0)
        self._ids = 0
        self._cache: dict = {}

    # ------------------------------------------------------------------ data access
    def _rows(self, a: int, b: int):
        """Readings of steps a..b-1."""
        first = self.t - len(self.P) + 1
        s = slice(max(a - first, 0), max(b - first, 0))
        return self.P[s], self.F[s]

    @property
    def threshold(self) -> float:
        return self.pipe.threshold

    @property
    def ready(self) -> bool:
        return self.C is not None

    # ------------------------------------------------------------------ reference
    def _fit(self) -> None:
        """Refresh the reference from the last `fit_days` of stable readings."""
        p, D = self.p, STEPS_PER_DAY
        n = len(self.P)
        step = np.arange(self.t - n + 1, self.t + 1)
        ok = (self.seg >= 0) & np.isfinite(self.F).all(1) & (step < self.t)
        cur = ok & (self.seg == self.seg_id)
        old = cur & (step < self.t - p["gap_days"] * D)
        if old.sum() >= p["offset_days"] * D * 0.8:
            ok &= step < self.t - p["gap_days"] * D  # a leak that grows slowly must not hide in its own reference
            cur = old
        ok &= step >= step[ok].max(initial=0) - p["fit_days"] * D
        cur &= ok
        if ok.sum() < p["min_days"] * D * 0.8 or cur.sum() < D * 0.8:
            return
        P, F, seg, cur = self.P[ok], self.F[ok], self.seg[ok], cur[ok]
        C, fin = np.zeros((6, self.K)), np.isfinite(P)
        good = (fin.mean(0) > 0.8) & (fin[cur].mean(0) > 0.5)
        full = good & fin.all(0)
        for cols in [full] + [np.arange(self.K) == k for k in np.where(good & ~full)[0]]:
            if cols.any():
                r = fin[:, cols].all(1)
                C[:, cols] = fit(P[r][:, cols], F[r], self.pipe.prior[:, cols], group=seg[r], rows0=cur[r])
        R = P - drivers(F) @ C
        for g in np.unique(seg):
            R[seg == g] -= _nan(np.nanmean, R[seg == g])

        def sd(w):
            m = len(R) // w * w
            return _nan(np.nanstd, _nan(np.nanmean, R[-m:].reshape(-1, w, self.K), 1))
        s_slow, s_fast = sd(SLOW), sd(FAST)
        self.C, self.off = C, np.zeros(self.K)
        self.w_slow = np.where(good, 1 / np.sqrt(s_slow ** 2 + p["floor_m"] ** 2), 0)
        self.w_fast = np.where(good, 1 / np.sqrt(s_fast ** 2 + p["floor_m"] ** 2), 0)
        tod = (step[ok] + self.start) % D            # usual inflow by time of day, for the operator
        self.q_ref = float(np.mean(F[:, 0]))
        self.q_tod = np.array([np.median(F[tod == h, 0]) if (tod == h).any() else self.q_ref for h in range(D)])

    def _exclude(self, a: int, b: int) -> None:
        """Steps a..b-1 are not normal: never learn from them."""
        first = self.t - len(self.seg) + 1
        self.seg[max(a - first, 0):max(b - first, 0)] = -1

    def _weights(self, w: np.ndarray) -> np.ndarray:
        if not self.faulty:
            return w
        w = w.copy()
        w[[self.pipe.sensors.index(s) for s in self.faulty]] = 0
        return w

    def _match(self, y: np.ndarray, w: np.ndarray):
        """Matched filter: response of every node's leak signature to residual y."""
        key = w.tobytes()
        if key not in self._cache:
            if len(self._cache) > 7:
                self._cache.clear()
            A = self.pipe.S * w
            self._cache[key] = (A, np.linalg.norm(A, axis=1) + 1e-12)
        A, n = self._cache[key]
        return A @ (y * w) / n, n

    def residuals(self, steps: int) -> np.ndarray:
        """Residuals (m) of the last `steps` readings of the current normal; silent sensors count as 0."""
        P, F = self._rows(max(self.base_from, self.t - steps + 1), self.t + 1)
        with np.errstate(invalid="ignore"):
            return P - drivers(F) @ self.C - self.off

    # ------------------------------------------------------------------ one step
    def push(self, p_row, flow: float, pump: float, tank: float) -> dict | None:
        self.P = np.vstack([self.P, np.asarray(p_row, float)])[-self.keep:]
        self.H = np.vstack([self.H, self.P[-1]])[-self.keep:]
        self.F = np.vstack([self.F, [flow, pump, tank]])[-self.keep:]
        self.seg = np.append(self.seg, self.seg_id)[-self.keep:]
        self.t += 1
        self.last_score, self.last_raw = 0.0, (0.0, 0.0, 0.0)
        if self.event is None and (self.C is None or (self.t + self.start) % STEPS_PER_DAY == 0):
            self._fit()
        if self.C is None or self.t < self.base_from + SLOW:
            return None
        R = self.residuals(SLOW)
        slow, fast = _nan(np.nanmean, R), _nan(np.nanmean, R[-FAST:])
        ws, wf = self._weights(self.w_slow), self._weights(self.w_fast)
        ms, _ = self._match(slow, ws)
        mf, _ = self._match(fast, wf)
        ae = self._ae(slow * ws, fast * wf)
        self.last_raw = (float(np.abs(ms).max()), float(np.abs(mf).max()), ae)
        s = max(self.last_raw[0] / self.p["slow_level"], self.last_raw[1] / self.p["fast_level"], ae / self.p["ae_level"])
        self.last_score = float(s)

        if self.event is None:
            self.hot = self.hot + 1 if s > 1 else 0
            if self.hot == 0 and (self.t + self.start) % STEPS_PER_DAY == 0:
                return self._drift()
            if self.hot < self.p["hold"]:
                return None
            self.event = {"start_step": self.t, "opened_step": self.t}
            self.quiet = 0
        self.quiet = self.quiet + 1 if s < 0.7 else 0
        ev = self.event
        if self.quiet >= 12:                         # 6 h back to normal: the event is over
            ev["closed_step"] = self.t
            ev["reason"] = "back_to_normal"
            self._exclude(ev["start_step"] - FAST, self.t)
            self.event, self.hot = None, 0
            return dict(ev)
        self._describe(ev, R, slow, fast, ws, wf, s, ae)
        if self.t - ev["start_step"] >= self.p["settle"]:
            self._settle(ev, slow, ws)
        return dict(ev)

    # ------------------------------------------------------------------ slow leaks
    def _long(self):
        """Old reference: (coefficients, weights, offsets of the last `drift_test` days) or None if too little data."""
        p, D, n = self.p, STEPS_PER_DAY, len(self.H)
        age = np.arange(n)[::-1]
        ok = (self.seg >= 0) & np.isfinite(self.F).all(1)
        ref = ok & (age >= p["drift_gap"] * D)
        now = ok & (age < p["drift_test"] * D)
        if ref.sum() < 10 * D or now.sum() < D:
            return None
        fin = np.isfinite(self.H)
        good = (fin[ref].mean(0) > 0.8) & (fin[now].mean(0) > 0.5)
        ref &= fin[:, good].all(1)
        if ref.sum() < 10 * D or not good.any():
            return None
        C = np.zeros((6, self.K))
        C[:, good] = fit(self.H[ref][:, good], self.F[ref], self.pipe.prior[:, good])
        with np.errstate(invalid="ignore"):
            R = self.H - drivers(self.F) @ C
        m = ref.sum() // D * D
        w = np.where(good, 1 / np.sqrt(R[ref][-m:].reshape(-1, D, self.K).mean(1).std(0) ** 2 + p["floor_m"] ** 2), 0)
        return R, self._weights(w), _nan(np.nanmean, R[now])

    def _drift(self) -> dict | None:
        """Daily check for a leak that has been growing for weeks."""
        long = self._long()
        if long is None:
            return None
        R, w, sig = long
        m, _ = self._match(sig, w)
        k = int(np.argmax(np.abs(m)))
        match = float(m[k] / (np.linalg.norm(sig * w) + 1e-12))
        size = self.pipe.size * m[k] / (np.linalg.norm(self.pipe.S[k] * w) + 1e-12) * self.p["size_factor"]
        if m[k] < self.p["drift_level"] or match < self.p["drift_match"] or size > self.p["drift_max_share"] * self.q_ref:
            self.drift_days = 0
            return None
        self.drift_days += 1
        if self.drift_days < self.p["hold"]:
            return None
        self.drift_days = 0
        flow = self.F[-STEPS_PER_DAY:, 0]
        ev = {"start_step": self.t, "opened_step": self.t, "step": self.t, "window_steps": self.p["drift_gap"] * STEPS_PER_DAY,
              "score": round(float(m[k] / self.p["drift_level"]), 3), "cls": "growing_leak", "confidence": round(match, 3),
              "proba": {"growing_leak": round(match, 3)}, "priority": PRIORITY["growing_leak"], "kind": "new", "leak_id": None,
              "flow_change_pct": round(float((_nan(np.nanmean, flow) / self.q_ref - 1) * 100), 1), "slow_drift": True,
              "pressure_change_m": round(float(sig[np.abs(sig * w).argmax()]), 2), "candidates": self._candidates(sig, w),
              "settled_step": self.t, "reason": "settled"}
        self._relate(ev, sig, w, 1, k, reach=2.0)     # weeks of drift: the position is less exact
        self._remember(ev, sig)
        self._rewrite(sig, w, R, sig)
        return ev

    def _rewrite(self, change: np.ndarray, w: np.ndarray, R: np.ndarray, now: np.ndarray) -> None:
        """Remove `change` from the past (self.H), each day as much as it was not there yet. Without this a leak
        that grew unnoticed and was then repaired would leave a false step in the history."""
        D, n = STEPS_PER_DAY, len(self.H)
        c = change * w
        with np.errstate(invalid="ignore"):
            part = np.nan_to_num((now - R) * w) @ c / (c @ c + 1e-12)          # 1 = change completely missing in this row
        day = np.convolve(np.pad(part, D, mode="edge"), np.ones(D) / D, "same")[D:-D]
        day = np.where(day > 0.8, 1.0, np.clip(day, 0, 1))
        self.H = self.H + change * day[:, None]

    # ------------------------------------------------------------------ describe the open event
    def _ae(self, zs: np.ndarray, zf: np.ndarray) -> float:
        """Reconstruction error of the autoencoder (0 when it is not installed)."""
        if self.pipe.ae is None or self.p["ae_level"] > 1e8:
            return 0.0
        z = np.clip(np.concatenate([zs, zf]), -30, 30)[None, :]
        return float(((self.pipe.ae["model"].predict(z) - z) ** 2).mean())

    def signature(self, age: int, R: np.ndarray, slow: np.ndarray, fast: np.ndarray) -> np.ndarray:
        """Best current estimate of the event's effect: only readings since it started."""
        n = min(max(age + self.p["hold"], FAST), SLOW)
        if n <= FAST:
            return fast
        return _nan(np.nanmean, R[-n:])

    def _describe(self, ev, R, slow, fast, ws, wf, s, ae) -> None:
        age = self.t - ev["start_step"]
        sig = self.signature(age, R, slow, fast)
        w = ws if age >= 12 else wf
        m, n = self._match(sig, w)
        y = np.linalg.norm(sig * w) + 1e-12
        order = np.argsort(-np.abs(m))
        k = int(order[0])
        sign = 1 if m[k] > 0 else -1
        feats = self._features(ev, R, sig, slow, fast, m, n, y, k, ae, age)
        ev["features"] = feats
        _, F = self._rows(self.t - min(age + 1, 8) + 1, self.t + 1)
        tod = (np.arange(self.t - len(F) + 1, self.t + 1) + self.start) % STEPS_PER_DAY
        flow = float(_nan(np.nanmean, (F[:, 0] / self.q_tod[tod] - 1) * 100))
        ev.update(step=self.t, window_steps=age + 1, score=round(float(s), 3), flow_change_pct=round(flow, 1),
                  pressure_change_m=round(float(sig[np.abs(sig * w).argmax()]), 2))
        match = float(abs(m[k]) / y)
        out = (self.pipe.classify(feats, self._impossible(sign, match, feats, age, fast, w, k, m[k]))
               if self.pipe.clf is not None else {"cls": "burst", "confidence": 0.0, "proba": {}})
        ev.update(out, priority=PRIORITY[out["cls"]])
        ev["kind"], ev["leak_id"] = "new", None
        ev.pop("faulty_sensor", None)
        ev["candidates"] = []
        if out["cls"] == "sensor_fault":
            ev["faulty_sensor"] = self.pipe.sensors[int(np.abs(sig * w).argmax())]
        else:
            self._relate(ev, sig, w, sign, k)
        if ev["kind"] == "new" and ev["cls"] in LEAK_CLASSES:
            if sign < 0:                             # only without a classifier: pressures rose, not a new leak
                ev.update(cls="operational_change", priority=PRIORITY["operational_change"])
            else:
                ev["candidates"] = self._candidates(sig, w)

    def _impossible(self, sign, match, feats, age, fast, w, k, m_k) -> tuple:
        """Classes that physics excludes, whatever the classifier thinks. It was trained on simulations only,
        and never saw a leak being repaired."""
        out = []
        if sign < 0 or feats[0] < self.p["min_leak_m3h"]:
            out += LEAK_CLASSES                      # pressures rose, or far too little water for a leak
        if match > 0.95 or feats[FEATURE_NAMES.index("single")] < 5:
            out.append("sensor_fault")               # all sensors agree with one water flow, or many moved together
        if age >= 24:                                # 12 h: more water use for a few hours would be over
            still = float(self._match(fast, w)[0][k])
            if sign * still > 0.5 * abs(m_k):
                out.append("unusual_consumption")
        return tuple(out)

    def _candidates(self, sig, w, top: int = 3) -> list[dict]:
        """Best nodes. Neighbours look alike, so probabilities are relative, not absolute."""
        m, n = self._match(sig, w)
        cos = m / (np.linalg.norm(sig * w) + 1e-12)
        pr = np.exp(60 * (cos - cos.max()))
        pr /= pr.sum()
        size = self.pipe.size * m / n * self.p["size_factor"]
        return [{"node": self.pipe.nodes[i], "score": round(float(pr[i]), 3), "match": round(float(cos[i]), 3),
                 "est_size_m3h": round(float(max(size[i], 0)), 1),
                 "x": float(self.pipe.coords[i][0]), "y": float(self.pipe.coords[i][1])} for i in np.argsort(-cos)[:top]]

    def _relate(self, ev, sig, w, sign, k, reach: float = 1.0) -> None:
        """Is this a known leak that grew, or one that was repaired?"""
        node = self.pipe.nodes[k]
        best, best_c = None, 0.0
        for leak in self.known:
            a, b = sig * w, leak["sig"] * w
            c = sign * float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12))
            if (c > self.p["same_shape"] or (c > 0.6 and self.pipe.distance(node, leak["node"]) <= reach * self.p["same_place_m"])) and c > best_c:
                best, best_c = leak, c
        if best is None:
            return
        ev["leak_id"] = best["id"]
        if sign > 0:
            ev["kind"] = "growth"
            ev.update(cls=best["cls"], priority=PRIORITY[best["cls"]], candidates=self._candidates(sig + best["sig"], w))
        else:
            gone = np.linalg.norm(sig * w) > 0.5 * np.linalg.norm(best["sig"] * w)
            ev["kind"] = "repair" if gone else "shrink"
            ev.update(cls=best["cls"], priority="low")

    # ------------------------------------------------------------------ end of an event that stays
    def _settle(self, ev, slow, ws) -> None:
        """The change is permanent: remember it, make it the new normal, and keep watching."""
        ev["settled_step"], ev["reason"] = self.t, "settled"
        if ev["cls"] == "sensor_fault" and ev["kind"] == "new":
            self.faulty[ev["faulty_sensor"]] = self.t    # ignore this sensor until it is repaired
        else:
            self._remember(ev, slow)
            first = self.t - len(self.H) + 1
            new = max(self.t - SLOW + 1 - first, 0)      # rows that already show the change
            long = self._long()
            if long is None:
                self.H[:new] += slow
            else:
                R, w, _ = long
                keep = self.H[new:].copy()
                self._rewrite(slow, w, R, _nan(np.nanmean, R[new:]))
                self.H[new:] = keep
            self.drift_days = 0
            self.off = self.off + slow
            self.base_from = self.t - SLOW + 1
            self._exclude(ev["start_step"] - SLOW // 2, self.base_from)
            self.seg_id += 1
            self.seg[-SLOW:] = self.seg_id
        self.event, self.hot = None, 0

    def _remember(self, ev, sig) -> None:
        """Keep the list of running leaks up to date."""
        if ev["kind"] in ("growth", "repair", "shrink"):
            leak = next(l for l in self.known if l["id"] == ev["leak_id"])
            leak["sig"] = leak["sig"] + sig
            if ev["kind"] == "repair":
                self.known.remove(leak)
        elif ev["cls"] in LEAK_CLASSES:
            self._ids += 1
            ev["leak_id"] = self._ids
            self.known.append({"id": self._ids, "node": ev["candidates"][0]["node"], "cls": ev["cls"], "sig": sig.copy()})

    # ------------------------------------------------------------------ survive a restart
    _ARRAYS = ("P", "H", "F", "seg", "off", "C", "w_slow", "w_fast", "q_tod")
    _VALUES = ("start", "t", "base_from", "seg_id", "known", "faulty", "event", "hot", "quiet", "drift_days", "q_ref", "_ids", "last_score")

    def to_bytes(self) -> bytes:
        """Complete state, without pickle, so it can be stored in the database."""
        plain = lambda o: o.tolist() if isinstance(o, (np.ndarray, np.generic)) else str(o)
        head = json.dumps({k: getattr(self, k) for k in self._VALUES if hasattr(self, k)}, default=plain)
        buf = io.BytesIO()
        np.savez(buf, head=np.frombuffer(head.encode(), np.uint8),
                 **{k: getattr(self, k) for k in self._ARRAYS if getattr(self, k, None) is not None})
        return buf.getvalue()

    @classmethod
    def from_bytes(cls, pipe: LTownPipeline, data: bytes, **params) -> "LTownMonitor":
        z = np.load(io.BytesIO(data), allow_pickle=False)
        mon = cls(pipe, **params)
        for k in z.files:
            if k != "head":
                setattr(mon, k, z[k])
        for k, v in json.loads(z["head"].tobytes()).items():
            setattr(mon, k, v)
        for leak in mon.known:
            leak["sig"] = np.asarray(leak["sig"], float)
        return mon

    def sensor_repaired(self, sensor: str) -> None:
        self.faulty.pop(sensor, None)

    def _features(self, ev, R, sig, slow, fast, m, n, y, k, ae, age) -> np.ndarray:
        """19 numbers that describe the event for the classifier (order: FEATURE_NAMES)."""
        ws, wf = self._weights(self.w_slow), self._weights(self.w_fast)
        z = np.abs(sig * wf)
        srt = np.sort(z)[::-1]
        hot = int(z.argmax())
        n_ev = min(age + self.p["hold"], SLOW)
        raw, _ = self._rows(self.t - n_ev + 1, self.t + 1)
        d = np.abs(np.diff(raw[:, hot])) if len(raw) > 1 else np.ones(1)
        E = np.nan_to_num(R[-n_ev:]) @ (np.sign(sig[hot]) * np.eye(self.K)[hot])      # most affected sensor over time
        third = max(len(E) // 3, 1)
        x = np.arange(len(E)) - (len(E) - 1) / 2
        prev = np.nan_to_num(R[max(len(R) - n_ev - 1, 0):])[:, hot]
        step = np.abs(np.diff(prev)).max() if len(prev) > 1 else 0.0
        mf, _ = self._match(fast, wf)
        big = z > 0.4 * srt[0]
        return np.array([
            self.pipe.size * m[k] / n[k] * self.p["size_factor"], abs(m[k]) / y, np.abs(mf).max() / (np.linalg.norm(fast * wf) + 1e-12), np.log1p(y),
            np.std(sig), srt[0] / (srt[1:6].mean() + 0.1), float((d < 1e-4).mean()), float((raw[:, hot] < 1.0).mean()),
            float(np.abs(np.diff(np.nan_to_num(R[-n_ev:]), axis=0)).max()) if len(R) > 1 else 0.0,
            sig.mean(), sig.min(), sig.max(), np.linalg.norm(fast) / (np.linalg.norm(sig) + 1e-6),
            float((x * E).sum() / max((x * x).sum(), 1e-9)), float(E[-third:].mean() / (np.abs(E).max() + 1e-6)),
            float(step / (np.ptp(prev) + 1e-6)), age / 2,
            float(np.std(sig[big]) / (np.abs(sig[big]).mean() + 1e-6)), np.log1p(ae),
        ], np.float32)

