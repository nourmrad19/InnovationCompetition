"""Sensor placement as a maximum-coverage problem (report section 4).

Given the sensitivity matrix S[leak_node, sensor_node] (pressure change in metres for a
100 m3/h leak), a leak is "seen" by a sensor when |dP| >= min_dp. A greedy algorithm picks
the sensor that covers the most still-unseen leaks; once everything is covered it keeps
adding sensors that see leaks only one sensor sees, because two sensors are needed to
tell *where* a leak is. Greedy max coverage is within 63 % of optimal and is what Chama
uses as a baseline, so we do not need a solver dependency.
"""
from __future__ import annotations

import numpy as np


def place(S: np.ndarray, k: int, min_dp: float = 0.3) -> tuple[list[int], list[float]]:
    seen = np.abs(S) >= min_dp                      # [leaks, candidate sensors]
    chosen: list[int] = []
    curve: list[float] = []
    count = np.zeros(S.shape[0])                   # how many chosen sensors see each leak
    for _ in range(k):
        best, best_gain = None, -1.0
        for j in range(S.shape[1]):
            if j in chosen:
                continue
            new = seen[:, j] & (count == 0)
            second = seen[:, j] & (count == 1)
            gain = new.sum() * 10 + second.sum() + np.abs(S[:, j]).sum() * 1e-3
            if gain > best_gain:
                best, best_gain = j, gain
        chosen.append(best)
        count += seen[:, best]
        curve.append(float((count > 0).mean()))
    return chosen, curve
